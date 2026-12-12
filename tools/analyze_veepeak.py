"""Reproduce the local Veepeak evidence report from the received OBD frames."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mini_diag.trace_analysis import analyze


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    args = parser.parse_args()
    try:
        with args.trace.open("rb") as stream:
            data = stream.read(17 * 1024 * 1024 + 1)
        if len(data) > 17 * 1024 * 1024:
            raise ValueError("Registrazione superiore al limite supportato.")
        if not data.endswith(b"\n"):
            data = data[:data.rfind(b"\n")+1]
        print(json.dumps(analyze(data), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
