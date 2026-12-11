import json
import tempfile
import unittest
from unittest.mock import patch

from mini_diag.intake import align, schedule
from mini_diag.live_pids import decode, info, monitor_status
from mini_diag.obd_readonly import ProtocolError
from mini_diag.trace_analysis import analyze
from test_veepeak import simulated, until


class Phase3Test(unittest.TestCase):
    def test_exact_ecu_name_padding_and_malformed_record(self):
        record = b"\x01" + b"ECM\x00-EngineControl".ljust(20, b"\x00")
        self.assertEqual(info(10, record), ["ECM-EngineControl"])
        for bad in (record[:-1], record.replace(b"Control", b"C\x00ntrol"), record.replace(b"Engine", b"Engin\x01")):
            with self.assertRaises(ProtocolError):
                info(10, bad)

    def test_monitor_support_is_independent_of_enable_and_completion(self):
        def result(since, cycle):
            base = decode(1, 1, bytes.fromhex("41 01 " + since))["readiness"]
            now = decode(1, 0x41, bytes.fromhex("41 41 " + cycle))["readiness"]
            return {row["monitor"]: row for row in monitor_status(base, now)}
        actual = result("00 0E 08 08", "00 0E 00 00")
        self.assertEqual(actual["Sovralimentazione"]["dalla_cancellazione"], "incompleto")
        self.assertEqual(actual["Sovralimentazione"]["ciclo_corrente"], "non abilitato nel ciclo")
        self.assertEqual(actual["Filtro particolato"]["ciclo_corrente"], "non supportato")
        self.assertEqual(actual["Componenti generali"]["ciclo_corrente"], "completato")
        incoherent = result("00 0E 00 00", "00 0E 08 00")
        self.assertEqual(incoherent["Sovralimentazione"]["ciclo_corrente"], "discordanza PID 01/41")

    def test_alignment_retains_time_offsets_and_missing_samples(self):
        result = align({"10": [(1, 8), (9, 20)], "0B": [(0.8, 102), (9.1, 103)],
                        "11": [(1.2, 84.7)], "0C": [(4, 831)]})
        self.assertEqual(result["throttle_pid"], "11")
        self.assertEqual(result["rows"][0]["dt_s"], {"0B": -.2, "11": .2})
        self.assertNotIn("0C", result["rows"][0])
        self.assertNotIn("11", result["rows"][1])
        self.assertEqual(result["extrema"]["max"]["10"], 20)
        self.assertIsNone(result["pairs"]["0B"]["pearson"])

    def test_profile_schedules_keep_closed_pids_and_increase_maf_share(self):
        declared = {0x10, 0x0B, 0x0C, 0x11, 0x05, 0xFF}
        self.assertEqual(schedule("maf", declared), (0x10,))
        cold = schedule("cold", declared)
        self.assertEqual(set(cold), declared - {0xFF})
        self.assertGreater(cold.count(0x10), cold.count(0x0B))

    def test_expires_and_replays_original_frames_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            live, adapter = simulated(tmp)
            try:
                live.start()
                until(lambda: live.status()["ecu_connected"])
                with self.assertRaises(ValueError):
                    live.capture("7E9", "maf")
                with self.assertRaises(ValueError):
                    live.capture("7E8", "22F187")
                with patch.dict("mini_diag.live.PROFILES", {"maf": .15}):
                    result = live.capture("7E8", "maf")
                    with self.assertRaises(ValueError):
                        live.snapshot()
                    until(lambda: not live.status()["running"])
                raw = live.trace_bytes(result["trace"])
                rows = [json.loads(line) for line in raw.splitlines()]
                idx = next(i for i, row in enumerate(rows) if row.get("event") == "capture")
                commands = [row["tx"] for row in rows[idx:] if "tx" in row]
                self.assertGreater(len(commands), 1)
                self.assertEqual(set(commands), {"0110"})
                self.assertEqual(live.status()["capture"]["status"], "completata")
                self.assertTrue(adapter.closed)
                original = analyze(raw)
                self.assertTrue(original["closed"])
                data = original["ecus"]["7E8"]["capture"]["series_stats"]["10"]
                self.assertEqual((data["count"], data["min"], data["max"]), (len(commands), 15, 15))
                for row in rows[idx:]:
                    if row.get("request") == "0110":
                        row["signals"] = [{"value": 999}]
                        row["payloads"] = ["41 10 FF FF"]
                forged = analyze("\n".join(json.dumps(row) for row in rows).encode())
                self.assertEqual(forged["ecus"]["7E8"]["series_stats"], original["ecus"]["7E8"]["series_stats"])
                self.assertEqual(forged["archived_checks"]["payloads_discordanti"], len(commands))
            finally:
                live.close()
