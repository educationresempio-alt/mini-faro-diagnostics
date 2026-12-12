"""Synthetic responder fixtures and an independent published ELM327 example."""
import json
import tempfile
import unittest
from unittest.mock import patch

from mini_diag.casework import assess, observations
from mini_diag.fault_monitor import EVENT_LIMIT, new_history, observe
from mini_diag.faults import compare_scans, from_trace, monitor_report
from mini_diag.live import TREND_LENGTH, add_trend
from mini_diag.intake import stationary_air
from mini_diag.live_pids import measured
from mini_diag.obd_readonly import ProtocolError
from mini_diag.protocols import decode_packets, elm_protocol, j1850_crc, response_packets
from mini_diag.reporting import render_fault_html
from mini_diag.trace_analysis import analyze
from mini_diag.vehicle import offline_only, vehicle_profile
from test_veepeak import ScriptedAdapter, frames, mask, simulated, until


PROFILE = {"id": "b" * 32, "make": "Marca prova", "model": "Modello prova", "model_year": 2001,
           "series_or_engine": "", "powertrain": "Ibrida", "vehicle_class": "Commerciale leggero"}


class LegacyAdapter(ScriptedAdapter):
    def __init__(self, protocol):
        super().__init__()
        self.protocol = "A" + protocol

    def packet(self, source, payload):
        proto = self.protocol[-1]
        if proto in "45":
            header = bytes((0x80 + len(payload), 0xf1, source))
        else:
            header = bytes((0x41 if proto == "1" else 0x48, 0x6b, source))
        frame = header + payload
        crc = j1850_crc(frame) if proto in "12" else sum(frame) % 256
        return (frame + bytes([crc])).hex(" ").upper()

    def obd(self, command):
        if command == "0100":
            return [self.packet(0x10, b"\x41\x00" + mask(0, {1, 3, 6, 12})),
                    self.packet(0x18, b"\x41\x00" + mask(0, {12}))]
        if command == "010C":
            return [self.packet(0x10, b"\x41\x0c\x10\x00"), self.packet(0x18, b"\x41\x0c\x20\x00")]
        data = {"0101":"41 01 81 07 00 00", "0103":"41 03 02 00", "0106":"41 06 88",
                "03":"43 01 71 00 00 00 00", "07":"47 00 00 00 00 00 00",
                "020000":"42 00 00 40 10 00 00", "020200":"42 02 00 01 71", "020C00":"42 0C 00 12 00"}
        return [self.packet(0x10, bytes.fromhex(data[command]))] if command in data else ["NO DATA"]


class ChangingAdapter(ScriptedAdapter):
    pending_reply = "47 00"

    def obd(self, command):
        if command == "07":
            return frames("7E8", bytes.fromhex(self.pending_reply)) if self.pending_reply else ["NO DATA"]
        return super().obd(command)


class MultibrandTests(unittest.TestCase):
    def test_documented_frames_and_known_crc(self):
        self.assertEqual(j1850_crc(b"123456789"), 0x4b)
        # ELM327DSJ, p.42: the two published VPW bitmap replies.
        a = "48 6B 10 41 00 BE 3E B8 11 FA"
        b = "48 6B 18 41 00 80 10 80 00 C0"
        self.assertEqual(response_packets([a,b], "2"), ({"OBD-10":[bytes.fromhex("41 00 BE 3E B8 11")],
                                                         "OBD-18":[bytes.fromhex("41 00 80 10 80 00")]}, {}))
        for protocol, line in (("1","41 6B 10 41 00 80 10 80 00 78"), ("3","48 6B 10 41 00 80 10 80 00 14"),
                               ("4","86 F1 7A 41 00 BE 1F B8 11 D8"), ("5","86 F1 7A 41 00 BE 1F B8 11 D8")):
            packets, bad = response_packets(["BUS INIT: ...OK", line], protocol)
            self.assertFalse(bad)
            self.assertEqual(next(iter(packets.values()))[0][:2], b"\x41\x00")
            self.assertFalse(response_packets([line[:-2]+"FF"], protocol)[0])
        self.assertEqual(elm_protocol(["AA"]), None)
        self.assertFalse(response_packets([a, a[:-2]+"00", b], "2")[0].get("OBD-10"))
        self.assertFalse(response_packets(["85 F1 7A 41 00 BE 1F B8 11 D7"], "5")[0])
        self.assertFalse(response_packets(["86 EE 7A 41 00 BE 1F B8 11 D5"], "5")[0])

    def test_legacy_dtc_layout_multiple_frames_and_padding(self):
        records = [bytes.fromhex("43 01 71 01 72 03 00"), bytes.fromhex("43 04 20 00 00 00 00")]
        self.assertEqual(decode_packets(3, None, records, "3")["codes"], ["P0171","P0172","P0300","P0420"])
        for bad in ([records[0], records[0]], [b"\x43"], [b"\x43\x01\x71"], [bytes.fromhex("43 00 00 01 71 00 00")]):
            with self.assertRaises(ProtocolError):
                decode_packets(3, None, bad, "1")
        with self.assertRaises(ProtocolError):
            decode_packets(3, None, records, "6")

    def test_all_legacy_transports_connection_to_archive(self):
        for protocol in "12345":
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as directory:
                live, adapter = simulated(directory, LegacyAdapter(protocol))
                try:
                    live.start(vehicle=PROFILE)
                    until(lambda: live.status()["ecu_connected"])
                    live.snapshot()
                    until(lambda: live.status()["snapshot"] == "completata")
                finally:
                    live.close()
                state = live.status()
                raw = live.trace_bytes(state["trace"])
                self.assertEqual(analyze(raw)["protocol"], protocol)
                a = from_trace(raw, "OBD-10")
                self.assertEqual([x["codes"] for x in a["statuses"]], [["P0171"], [], None])
                self.assertEqual(a["assessment"][0]["freeze_codes"], ["P0171"])
                self.assertEqual(a["statuses"][2]["quality"], "non previsto")
                self.assertEqual(a["vehicle"]["make"], PROFILE["make"])
                self.assertEqual(from_trace(raw, "OBD-18")["statuses"][0]["codes"], None)
                self.assertIn(b"OBD-18", live.trace_csv(state["trace"], "OBD-18"))
                self.assertFalse(any(c.startswith(("09","06","04","08","0A")) for c in adapter.commands))

    def test_can_variants_responder_identity(self):
        for protocol in "6789":
            header = "18 DA F1 10" if protocol in "79" else "7E8"
            payload = bytes.fromhex("47 01 03 00")
            packets, _ = response_packets(frames(header, payload), protocol)
            self.assertEqual(decode_packets(7,None,packets[header.replace(" ","")],protocol)["codes"], ["P0300"])

    def test_makes_old_profiles_and_incompatible_classes(self):
        self.assertEqual(vehicle_profile(PROFILE), PROFILE)
        for field in ("make", "vehicle_class"):
            invalid = {**PROFILE, field:"x\r04"}
            with self.assertRaises(ValueError):
                vehicle_profile(invalid)
        for kind in ("Motociclo","Pesante","Storico senza OBD-II"):
            self.assertTrue(offline_only(vehicle_profile({**PROFILE, "vehicle_class": kind})))
        self.assertFalse(offline_only({**PROFILE, "model": "Aceman"}))
        self.assertTrue(offline_only({**PROFILE, "make": "mini", "model": "Aceman"}))

    def test_drive_monitor_without_maf_and_invalid_poll_values(self):
        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory)
            try:
                live.start(vehicle=PROFILE)
                until(lambda: live.status()["ecu_connected"])
                for bad in (True, 1, 5.0, -1, "03", None):
                    with self.assertRaises(ValueError):
                        live.set_poll(bad)
                with patch.dict("mini_diag.live.PROFILES", {"drive": 0.6}):
                    trace = live.capture("7E9", "drive")["trace"]
                    until(lambda: not live.status()["running"])
            finally:
                live.close()
            self.assertGreaterEqual(live.status()["poll"]["cycles"], 1)
            rows = [json.loads(line) for line in live.trace_bytes(trace).splitlines()]
            start = next(i for i, row in enumerate(rows) if row.get("event") == "capture")
            commands = {row["tx"] for row in rows[start:] if "tx" in row}
            self.assertEqual(commands, {"0101", "010C", "03", "07", "0A"})
            self.assertEqual(rows[-1]["event"], "end")

    def test_compare_scans_and_printable_report_do_not_confuse_gaps_with_resolution(self):
        def capture(day, pending="47 00", profile=PROFILE, vin=b"WMW12345678912345"):
            utc = f"2026-02-{day:02d}T12:00:00+00:00"
            rows = [{"event":"start", "vehicle":profile}]
            def tx(command, values):
                rows.append({"tx":command, "rx_hex": ("\r".join(values)+"\r>").encode().hex(), "quality":"completa"})
            tx("ATDPN", ["A6"])
            tx("0100", frames("7E8", bytes.fromhex("41 00 80 10 00 00")))
            tx("0902", frames("7E8", b"\x49\x02\x01" + vin))
            rows.append({"event":"scan_start", "scope":"faults"})
            tx("03", frames("7E8", bytes.fromhex("43 01 02 99")))
            tx("07", frames("7E8", bytes.fromhex(pending)))
            tx("0A", ["NO DATA"])
            rows.extend([{"event":"scan_complete"}, {"event":"end"}])
            return b"\n".join(json.dumps({"utc":utc, **row}).encode() for row in rows) + b"\n"
        baseline = capture(1)
        current = capture(2,"47 01 03 01")
        scan = compare_scans(baseline, current, "7E8")
        rows = scan["comparison"]["changes"]
        self.assertEqual(rows[0]["repeated"], ["P0299"])
        self.assertEqual(rows[1]["added"], ["P0301"])
        self.assertNotIn("missing", rows[2])
        self.assertNotIn("WMW12345678912345", json.dumps(scan))
        scan["vehicle"]["model"] = "Prova <script>1</script>"
        page = render_fault_html(scan)
        self.assertIn("P0301", page)
        self.assertIn("cilindro 1", page)
        self.assertNotIn("<script>", page)
        self.assertIn("Confronto indisponibile", page)
        for bad in (capture(1), capture(3, profile=None), capture(3, profile={**PROFILE, "id":"a"*32}),
                    capture(3, vin=b"WMW12345678912346"), capture(3, profile={**PROFILE, "make":"Altra marca"})):
            with self.assertRaises(ValueError):
                compare_scans(baseline, bad, "7E8")

    def test_signal_and_monitor_findings_do_not_depend_on_dtc(self):
        utc = "2026-12-01T10:00:00+00:00"
        readings = {"0103":{"quality":"valido", "utc":utc, "signals":measured(3,b"\x08\x00")},
                    "0601":{"quality":"valido", "utc":utc, "test":[
                        {"MID":"01","TID":"02","esito":"fuori dai limiti ECU","valore":2,"minimo":0,"massimo":1,"unita":"s"},
                        {"MID":"01","TID":"03","esito":"scala non interpretata"}]}}
        self.assertEqual(len(observations({}, readings)), 2)
        recent = {"0101":{"utc":utc, "value":{"stored_count":2}}, "03":{"utc":utc, "value":[]}}
        self.assertEqual(len(observations(recent, {})), 1)
        recent["03"]["utc"] = "2026-12-01T09:00:00+00:00"
        self.assertFalse(observations(recent, {}))

    def test_trend_window_preserves_missing_readings(self):
        page = {}
        for n in range(TREND_LENGTH + 3):
            add_trend(page, "010C", {"quality":"valido", "utc":str(n),
                     "signals":[{"value":n, "label":"Regime", "unit":"rpm"}]})
        add_trend(page, "010C", {"utc":"fine", "quality":"indisponibile"})
        samples = page["trends"]["010C"]["samples"]
        self.assertEqual(len(samples), TREND_LENGTH)
        self.assertEqual(samples[0], ("4", 4))
        self.assertIsNone(samples[-1][1])

    def test_scattered_maf_requires_matching_speed_rpm_and_map(self):
        data = {"10":[(t, 5+t*2) for t in range(6)], "0C":[(t, 800) for t in range(6)],
                "0D":[(t, 0) for t in range(6)], "0B":[(t, 101) for t in range(6)]}
        self.assertIn("6 campioni", stationary_air(data)["evidence"])
        self.assertIsNone(stationary_air({**data, "0D":[(t+50,0) for t in range(6)]}))
        self.assertIsNone(stationary_air({**data, "0C":[(t,0) for t in range(6)]}))
        self.assertIsNone(stationary_air({**data, "0D":[(t,45) for t in range(6)]}))

    def test_monitor_timing_quality_and_replay_match(self):
        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory, ChangingAdapter())
            try:
                live.start(vehicle=PROFILE)
                until(lambda: live.status()["ecus"].get("7E8", {}).get("fault_history", {}).get("latest", {}).get("0101"))
                live.snapshot("faults")
                until(lambda: live.status()["snapshot"] == "completata")
                adapter.pending_reply = "47 01 03 00"
                live.set_poll(5)
                until(lambda: live.status()["poll"]["cycles"] >= 1)
                adapter.pending_reply = None
                until(lambda: live.status()["poll"]["cycles"] >= 2, seconds=9)
                self.assertGreaterEqual(live.status()["poll"]["period_s"], 5)
                adapter.pending_reply = "47 00"
                live.set_poll(30)
                until(lambda: live.status()["poll"]["cycles"] >= 3)
                live.set_poll(0)
            finally:
                live.close()
            state = live.status()
            page = state["ecus"]["7E8"]
            hist = page["fault_history"]
            events = [e for e in hist["events"] if e["service"] == "07"]
            self.assertEqual([e["kind"] for e in events], ["baseline","change","unavailable","recovered"])
            self.assertEqual(events[1]["added"], ["P0300"])
            self.assertIsNone(events[2]["value"])
            self.assertNotIn("removed", events[2])
            self.assertEqual(events[3]["removed"], ["P0300"])
            self.assertTrue(events[1]["context"])
            raw = live.trace_bytes(state["trace"])
            archive = from_trace(raw, "7E8")
            self.assertEqual(archive["history"], hist)
            self.assertEqual(archive["freeze_frame_00"]["dtcs"], ["P0299"])
            self.assertEqual(from_trace(raw, "7E8", monitoring=True)["statuses"],
                             monitor_report(hist, "7E8", PROFILE)["statuses"])
            self.assertFalse(any(e.get("added") for e in state["ecus"]["7E9"]["fault_history"]["events"]))
            self.assertFalse(state["running"])

    def test_limit_no_false_changes_and_fresh_context(self):
        history = new_history()
        context = {"010C":{"utc":"2026-01-01T00:00:00+00:00","quality":"valido","signals":[{"value":1000}]}}
        for n in range(EVENT_LIMIT + 2):
            sample = {"utc":"2026-01-01T00:00:06+00:00","quality":"valido","codes":["P0300"] if n%2 else []}
            observe(history, "03", sample, context)
        self.assertEqual(len(history["events"]), EVENT_LIMIT)
        self.assertEqual(history["total_events"], EVENT_LIMIT+2)
        self.assertFalse(history["events"][-1]["context"])
        observe(history, "03", sample)
        self.assertEqual(history["total_events"], EVENT_LIMIT+2)

    def test_interrupted_transaction_marks_selected_memory_unknown(self):
        class CutLink(ChangingAdapter):
            cutting = False

            def recv(self, size):
                if self.cutting and self.commands[-1] == "07":
                    return b""
                return super().recv(size)

        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory, CutLink())
            try:
                live.start(vehicle=PROFILE)
                until(lambda: live.status()["ecus"].get("7E8", {}).get("fault_history", {}).get("latest", {}).get("0101"))
                adapter.cutting = True
                live.set_poll(5)
                until(lambda: live.status()["phase"] == "error")
            finally:
                live.close()
            state = live.status()
            history = state["ecus"]["7E8"]["fault_history"]
            last = history["latest"]["07"]
            self.assertIsNone(last["value"])
            self.assertEqual(last["last_valid"], [])
            self.assertEqual(from_trace(live.trace_bytes(state["trace"]),"7E8")["history"], history)

    def test_assessment_is_tied_to_observation_and_freeze_code(self):
        statuses = [{"service":"03","codes":["P0420","P0301","P1234"],"quality":"valido","utc":"t"},
                    {"service":"07","codes":["P0301"],"quality":"valido","utc":"t"},
                    {"service":"0A","codes":["P0171"],"quality":"indisponibile","utc":"t"}]
        cases = assess(statuses, {"dtcs":["P0301"], "fields":[{"pid":"0C","quality":"valido"},{"pid":"05","quality":"indisponibile"}]})
        self.assertEqual(len(cases), 3)
        self.assertEqual(len(cases[0]["evidence"]["P0301"]), 2)
        self.assertEqual(cases[0]["freeze_fields"], [{"pid":"0C", "quality":"valido"}])
        self.assertFalse(cases[1]["freeze_fields"])
        self.assertFalse(cases[2]["hypotheses"])

    def test_fuel_system_feedback_and_unknown_combinations(self):
        self.assertEqual(measured(3, b"\x02\x00")[0]["value"], "Anello chiuso")
        self.assertEqual(len(measured(3, b"\x02\x00")), 1)
        self.assertIn("quality", measured(3, b"\x03\x00")[0])
        self.assertEqual(measured(6, b"\x88")[0]["value"], 6.25)
        self.assertEqual(measured(3, b"\x00\x00"), [])
        with self.assertRaises(ProtocolError):
            measured(3, b"\x00")
