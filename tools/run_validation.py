"""Run the offline unittest suite and retain an honest, reproducible result."""
from __future__ import annotations

import io
import json
import platform
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    started = time.monotonic()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": "python tools/run_validation.py",
        "python": platform.python_version(), "platform": platform.platform(),
        "tests_run": result.testsRun,
        "passed": result.testsRun-len(result.failures)-len(result.errors)-len(result.skipped),
        "failures": [{"test": str(t), "traceback": e} for t, e in result.failures],
        "errors": [{"test": str(t), "traceback": e} for t, e in result.errors],
        "skipped": [{"test": str(t), "reason": why} for t, why in result.skipped],
        "successful": result.wasSuccessful(), "elapsed_seconds": round(time.monotonic()-started, 3),
        "scope": ["six supplied firmware images", "synthetic CSV/OBD cases", "local SQLite and HTTP API",
                  "scripted ELM, CAN reassembly, cancellation, responder identity and live dashboard API",
                  "J1850, ISO 9141, KWP, periodic fault checks, live graphs, reports and scan comparisons",
                  "intake capture schedules, raw trace replay, temporal alignment and separated readiness states"],
        "native_windows": sys.platform == "win32",
        "not_executed": ["physical Veepeak communication", "vehicle acquisition", "ECU map semantics/checksums"],
        "vehicle_transport": "Windows RFCOMM / SDP; simulated ELM and ECU in this suite",
        "ecu_writes": "absent",
    }
    (out / "validation.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    (out / "validation.txt").write_text(stream.getvalue(), encoding="utf-8")
    print(stream.getvalue())
    print("Rapporto:", out / "validation.json")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
