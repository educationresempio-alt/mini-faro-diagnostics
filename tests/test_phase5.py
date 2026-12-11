import csv
import hashlib
import io
import math
import tempfile
import unittest
from unittest.mock import patch

from mini_diag.diagnosis import compare_external, compare_trial
from mini_diag.external_csv import parse_external
from mini_diag.intake import GUIDED, maf_variability
from mini_diag.server import AppState, ROOT
from mini_diag.telemetry import TelemetryError
from mini_diag.trace_analysis import analyze
from test_veepeak import frames, simulated, until


class Phase5Tests(unittest.TestCase):
    def test_maf_period_spikes_and_missing_cadence(self):
        samples = [(i/2, 15 + 3*math.sin(2*math.pi*i/20)) for i in range(160)]
        result = maf_variability(samples)
        self.assertAlmostEqual(result["candidate_period"]["seconds"], 10)
        disrupted = [(i*(i+1)/2, v) for i, (_, v) in enumerate(samples)]
        self.assertIsNone(maf_variability(disrupted)["candidate_period"])
        spikes = [(i, 25 if i == 4 else 12) for i in range(10)]
        self.assertEqual(maf_variability(spikes)["spikes"], [{"t": 4, "g_s": 25}])

    def test_bimmerlink_projects_large_wide_and_preserves_binary_source(self):
        body = io.StringIO(newline="")
        writer = csv.writer(body)
        writer.writerow(["Time", "Air mass flow (kg/h)", "Engine speed (rpm)",
                         "Throttle valve angle\n(deg)", *[f"extra {i}" for i in range(130)]])
        writer.writerow([0, 36, 820, 42, *([0]*130)])
        writer.writerow([1, 72, 824, 42, *([0]*130)])
        raw = ("\ufeff" + body.getvalue()).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            app = AppState(ROOT, directory)
            session = app.import_csv(raw, "log.csv", exporter="bimmerlink")
            self.assertEqual(len(session["signals"]), 3)
            self.assertEqual(app.store.raw(session["session_id"]), raw)
            self.assertEqual(session["source"]["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(session["summary"]["Air mass flow (kg/h)"]["max"], 20)
            self.assertEqual(session["source"]["original_columns_count"], 134)

    def test_car_scanner_basis_and_comparison(self):
        raw = b"SECONDS;PID;VALUE;UNITS;LATITUDE;LONGITUDE\n0;MAP;1,02;bar;;\n1;MAP;1,04;bar;;\n"
        lookup = {"ecus": {"7E8": {"series_stats": {"0B": {"min": 103, "max": 104, "count": 2}}}}}
        unknown = parse_external(raw, "car.csv", "car-scanner", {"decimal": ","})
        with self.assertRaises(ValueError):
            compare_external(lookup, "7E8", "0B", unknown, "MAP")
        mapped = parse_external(raw, "car.csv", "car-scanner",
                                {"decimal": ",", "signal_map": {"MAP": {"pressure_basis": "absolute"}}})
        result = compare_external(lookup, "7E8", "0B", mapped, "MAP")
        self.assertEqual(result["external"]["max"], 104)
        self.assertEqual(mapped["source"]["sha256"], hashlib.sha256(raw).hexdigest())
        with self.assertRaises(TelemetryError):
            parse_external(raw, "bad.csv", "bimmerlink")

    def test_guided_confirmation_and_voltage_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory)
            self.addCleanup(live.close)
            live.start()
            until(lambda: live.status()["ecu_connected"])
            with self.assertRaises(ValueError):
                live.capture("7E8", "keyon")
            with self.assertRaises(ValueError):
                live.capture("7E8", "maf", False)
            with self.assertRaises(ValueError):
                live.capture("7E8", "maf", True, float("nan"))
            with patch.dict("mini_diag.live.PROFILES", {"maf": .15}):
                accepted = live.capture("7E8", "maf", True, 12.35)
                until(lambda: not live.status()["running"])
            report = analyze(live.trace_bytes(accepted["trace"]))
            self.assertTrue(report["profiles"][0]["complete"])
            self.assertTrue(report["profiles"][0]["guided"])
            self.assertEqual(report["supply_checks"][0]["multimeter_v"], 12.35)
            self.assertEqual(report["supply_checks"][0]["adapter_v"], 12.4)
            self.assertIsNone(report["supply_checks"][0]["ecu_v"])
            self.assertGreater(report["ecus"]["7E8"]["capture"]["series_stats"]["10"]["hz"], 0)
            with self.assertRaises(ValueError):
                compare_trial(live, [accepted["trace"]] * 5, "7E8")

    def test_compare_completed_phases_and_reject_wrong_order(self):
        with tempfile.TemporaryDirectory() as directory:
            live, adapter = simulated(directory)
            self.addCleanup(live.close)
            traces = []
            raw_obd = adapter.obd
            for stage in GUIDED:
                def obd(command):
                    if command == "010C" and stage in {"keyon", "cold"}:
                        return frames("7E8", bytes.fromhex("41 0C 00 00"))
                    return raw_obd(command)
                adapter.obd = obd
                live.start()
                until(lambda: live.status()["ecu_connected"])
                with patch.dict("mini_diag.live.PROFILES", {stage: .08}):
                    traces.append(live.capture("7E8", stage, True)["trace"])
                    until(lambda: not live.status()["running"])
            result = compare_trial(live, traces, "7E8")
            self.assertEqual([item["phase"] for item in result["stages"]], list(GUIDED))
            self.assertFalse(result["comparable_idle_warm"])
            with self.assertRaises(ValueError):
                compare_trial(live, traces[::-1], "7E8")
