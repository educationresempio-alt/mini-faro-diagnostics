import json
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from mini_diag.diagnosis import compare_trial
from mini_diag.faults import from_trace, report
from mini_diag.vehicle import offline_only, vehicle_profile
from test_veepeak import frames, simulated, until


VEHICLE = {"id": "a" * 32, "model": "Hatch", "model_year": 2018,
           "powertrain": "Benzina", "series_or_engine": "F56"}


class GarageAndFaultTests(unittest.TestCase):
    def test_profile_is_context_and_electric_has_no_hardware_io(self):
        self.assertEqual(vehicle_profile(VEHICLE), VEHICLE)
        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory)
            for vehicle in ({**VEHICLE, "model": "MINI classica"}, {**VEHICLE, "powertrain": "Elettrica"}):
                self.assertTrue(offline_only(vehicle))
                with self.assertRaises(ValueError):
                    live.start(vehicle=vehicle)
            self.assertFalse(live.status()["running"])
            self.assertEqual(adapter.commands, [])
        for change in ({"id": "../x"}, {"model_year": True}, {"powertrain": "x"}, {"model": "x\r04"}, {"vin": ""}):
            with self.assertRaises(ValueError):
                vehicle_profile({**VEHICLE, **change})

    def test_targeted_scan_raw_replay_and_second_ecu(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            live, adapter = simulated(directory)
            cleanup.callback(live.close)
            live.start(vehicle=VEHICLE)
            until(lambda: live.status()["ecu_connected"])
            live.snapshot("faults")
            until(lambda: live.status()["snapshot"] == "completata")
            current = live.status()
            raw = live.trace_bytes(current["trace"])
            live_report = report(current["ecus"]["7E8"]["readings"], "7E8", current["vehicle"])
            replay = from_trace(raw, "7E8")
            self.assertEqual(replay["statuses"][0]["codes"], ["P0299"])
            self.assertEqual(replay["statuses"][1]["codes"], [])
            self.assertEqual(replay["vehicle"]["model"], "Hatch")
            self.assertEqual(replay["freeze_frame_00"]["dtcs"], ["P0299"])
            self.assertTrue(replay["freeze_frame_00"]["fields"])
            self.assertNotIn("WMW12345678912345", json.dumps(replay))
            self.assertEqual([x["codes"] for x in live_report["statuses"]], [x["codes"] for x in replay["statuses"]])
            self.assertIsNone(from_trace(raw, "7E9")["statuses"][0]["codes"])
            scoped = False
            commands = []
            for line in raw.splitlines():
                row = json.loads(line)
                if row.get("event") == "scan_start":
                    scoped = True
                elif row.get("event") == "scan_complete":
                    break
                elif scoped and "tx" in row:
                    commands.append(row["tx"])
            self.assertTrue({"03", "07", "0A", "020200"} <= set(commands))
            self.assertFalse(any(c.startswith(("09","06")) for c in commands))

    def test_legacy_replay_missing_status_replaces_old_codes(self):
        utc = "2026-01-01T10:00:00+00:00"
        def tx(cmd, lines):
            return {"utc": utc, "tx": cmd, "quality": "completa", "rx_hex": ("\r".join(lines)+"\r>").encode().hex()}
        events = [{"event":"start", "utc":utc}, tx("ATDPN", ["A6"]),
                  tx("0100", frames("7E8", bytes.fromhex("41 00 FF FF FF 00"))),
                  tx("03", frames("7E8", bytes.fromhex("43 01 02 99"))),
                  tx("07", frames("7E8", bytes.fromhex("47 00"))),
                  tx("03", ["NO DATA"]), tx("07", frames("7E8", bytes.fromhex("47 00"))),
                  tx("0A", frames("7E8", bytes.fromhex("7F 0A 11"))), {"event":"end", "utc":utc}]
        raw = b"\n".join(json.dumps(e).encode() for e in events)
        result = from_trace(raw, "7E8")
        self.assertEqual([x["codes"] for x in result["statuses"]], [None, [], None])
        self.assertIsNone(result["vehicle"])
        self.assertIsNone(result["mil"]["on"])
        with self.assertRaises(ValueError):
            from_trace(raw, "7E9")
        with self.assertRaises(ValueError):
            from_trace(raw, "../../x")

    def test_trial_rejects_mixed_vehicle_context_at_same_address(self):
        class Logs:
            def trace_bytes(self, ident):
                return ident
        first = {"closed":True, "profiles":[{"complete":True, "guided":True, "profile":"keyon",
                 "source":"7E8", "utc":"01"}], "ecus":{"7E8":{"capture":{"series_stats":{}, "maf_variability":{}}}},
                 "supply_checks":[], "vehicle":VEHICLE}
        second = {**first, "vehicle":{**VEHICLE, "id":"b"*32}}
        with patch("mini_diag.diagnosis.analyze", side_effect=[first, second]):
            with self.assertRaisesRegex(ValueError, "profili vettura diversi"):
                compare_trial(Logs(), ["1","2","3","4","5"], "7E8")
