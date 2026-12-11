"""Integration checks of raw evidence preservation and HTTP/UI boundaries."""
import copy
import hashlib
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mini_diag.reporting import render_session_html
from mini_diag.server import AppState, ROOT, create_server
from mini_diag.storage import SessionStore
from mini_diag.telemetry import parse_csv


class StorageReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name))
        self.raw = b"time,RPM [rpm]\n0,800\n0.5,900\n"
        self.parsed = parse_csv(self.raw)

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        return self.store.save(self.parsed, self.raw, "../../unsafe.csv", "imported")

    def test_exact_raw_preservation_and_safe_display_name(self):
        record = self.save()
        self.assertEqual(self.store.raw(record["session_id"]), self.raw)
        self.assertEqual(record["source_filename"], "unsafe.csv")
        self.assertEqual(record["raw_sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertNotIn("session_id", self.parsed)

    def test_notes_do_not_modify_source_and_survive_reopen(self):
        record = self.save()
        note = "Errore riferito: 483D; descrizione da confermare. '<script>'"
        self.store.add_note(record["session_id"], note)
        reopened = SessionStore(Path(self.tmp.name))
        self.assertEqual(reopened.get(record["session_id"])["notes"][0]["content"], note)
        self.assertEqual(reopened.raw(record["session_id"]), self.raw)

    def test_tampered_stored_raw_is_detected(self):
        record = self.save()
        (self.store.raw_dir / f"{record['raw_sha256']}.csv").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.store.raw(record["session_id"])

    def test_no_path_traversal_or_sql_identifier(self):
        for value in ("../firmware", "' OR 1=1 --", "A"*32, "x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.get(value)

    def test_invalid_notes_and_nonfinite_data_rejected(self):
        record = self.save()
        for note in ("", "x"*5001, 123):
            with self.subTest(note=str(note)[:10]), self.assertRaises(ValueError):
                self.store.add_note(record["session_id"], note)
        malformed = copy.deepcopy(self.parsed)
        malformed["samples"][0]["value"] = float("nan")
        with self.assertRaises(ValueError):
            self.store.save(malformed, self.raw, "x.csv", "imported")

    def test_report_escapes_all_user_text(self):
        record = self.save()
        record["source_filename"] = '<script>alert("X")</script>'
        record["notes"] = [{"created_at":"2026", "content":"<img src=x onerror=alert(1)>"}]
        record["warnings"] = ["<iframe src='https://invalid'></iframe>"]
        result = render_session_html(record)
        self.assertNotIn("<script", result)
        self.assertNotIn("<iframe", result)
        self.assertNotIn("<img src=x", result)
        self.assertIn("&lt;script&gt;", result)

    def test_demo_label_survives_cli_style_record(self):
        demo = parse_csv(self.raw, source_kind="demo")
        self.assertIn("DEMO — DATI SINTETICI", render_session_html(demo))
        self.assertNotIn("DEMO — DATI SINTETICI", render_session_html(self.parsed))


class HTTPIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.state = AppState(ROOT, Path(cls.tmp.name))
        cls.server = create_server(cls.state, 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        status, response_headers, blob = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return status, response_headers, blob

    def post_json(self, path, data):
        return self.request("POST", path, json.dumps(data),
                            {"X-Mini-Token":self.state.token, "Content-Type":"application/json"})

    def test_bootstrap_discloses_offline_mode_not_connection(self):
        status, headers, body = self.request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertFalse(data["ecu_connected"])
        self.assertFalse(data["live_transport"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_foreign_host_and_origin_are_blocked(self):
        self.assertEqual(self.request("GET", "/api/bootstrap", headers={"Host":"attacker.invalid"})[0],403)
        self.assertEqual(self.request("GET", "/api/bootstrap", headers={"Origin":"https://attacker.invalid"})[0],403)
        self.assertEqual(self.request("GET", "/api/bootstrap", headers={"Sec-Fetch-Site":"cross-site"})[0],403)

    def test_writes_require_token_even_demo_and_notes(self):
        self.assertEqual(self.request("POST", "/api/demo", "{}")[0],403)
        self.assertEqual(self.request("POST", "/api/demo", "{}", {"X-Mini-Token":"é"})[0],403)

    def test_live_actions_require_token_and_reject_command_input(self):
        for action in ("connect", "stop", "snapshot", "watch", "capture", "faults"):
            path = "/api/live/" + action
            self.assertEqual(self.request("POST", path, "{}")[0], 403)
            self.assertEqual(self.post_json(path, {"command": "04"})[0], 400)
            self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.post_json("/api/live/connect", {"device": "010C"})[0], 400)
        self.assertEqual(self.post_json("/api/live/watch", {"source": "7E8", "pid": 12})[0], 400)
        self.assertEqual(self.post_json("/api/live/snapshot", {})[0], 400)
        self.assertFalse(json.loads(self.request("GET", "/api/live")[2])["running"])
        self.assertEqual(self.request("GET", "/api/live/trace?id=../firmware/manifest.json")[0], 400)

    def test_no_read_through_paths_and_no_vehicle_endpoints(self):
        for path in ("/../firmware/manifest.json", "/firmware/manifest.json", "/api/raw-command", "/api/flash"):
            self.assertEqual(self.request("GET", path)[0],404)
        for path in ("/api/flash", "/api/clear-dtc", "/api/adaptation", "/api/raw-command"):
            self.assertEqual(self.post_json(path,{"command":"04"})[0],404)

    def test_demo_import_export_note_workflow(self):
        status, _, blob = self.post_json("/api/demo", {})
        self.assertEqual(status,201,blob)
        session = json.loads(blob)
        self.assertEqual(session["source_kind"],"demo")
        self.assertEqual(len(session["signals"]),9)
        ident = session["session_id"]
        self.assertEqual(self.post_json("/api/note", {"id":ident,"content":"Prova offline"})[0],201)
        status, _, body = self.request("GET", f"/api/export?id={ident}&format=html")
        self.assertEqual(status,200)
        self.assertIn("DEMO".encode(),body)
        self.assertIn(b"Prova offline",body)
        status, _, body = self.request("GET", f"/api/export?id={ident}&format=source")
        self.assertEqual(status,200)
        self.assertEqual(body,(ROOT/"examples"/"DEMO_sintetica.csv").read_bytes())

    def test_custom_unicode_mapping_roundtrip(self):
        raw = "Tempo;Pressione α\n0;1,1\n1;1,2\n".encode("utf-8")
        mapping = {"format":"wide","time_column":"Tempo","time_kind":"elapsed","delimiter":";","decimal":",",
                   "signals":{"Pressione α":{"key":"map","label":"Pressione α","unit":"bar","pressure_basis":"absolute"}}}
        status, _, body = self.request("POST", "/api/import?filename=prova.csv",raw,
                                      {"X-Mini-Token":self.state.token,"X-Mini-Mapping":json.dumps(mapping,ensure_ascii=True)})
        self.assertEqual(status,201,body)
        result = json.loads(body)
        self.assertEqual(result["source_kind"],"imported")
        self.assertAlmostEqual(result["samples"][0]["value"],110)

    def test_bad_csv_and_pressure_mismatch_report_errors(self):
        status,_,_=self.request("POST","/api/import?filename=bad.csv",b"not a CSV",
                                {"X-Mini-Token":self.state.token})
        self.assertEqual(status,400)
        _,_,blob=self.post_json("/api/demo",{})
        ident=json.loads(blob)["session_id"]
        status,_,_=self.post_json("/api/pair",{"id":ident,"requested":"engine_rpm","actual":"boost_actual"})
        self.assertEqual(status,400)

    def test_data_directory_cannot_be_firmware(self):
        with self.assertRaises(ValueError):
            AppState(ROOT,ROOT/"firmware"/"data")


if __name__ == "__main__":
    unittest.main()
