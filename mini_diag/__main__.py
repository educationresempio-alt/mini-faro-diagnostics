"""Comandi locali riproducibili senza dipendenze esterne."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def output_path(path: str) -> Path:
    target = Path(path).resolve()
    for protected in (ROOT / "firmware", ROOT / "mini_diag", ROOT / "tests", ROOT / "web"):
        if target.is_relative_to(protected):
            raise ValueError("La destinazione interferisce con firmware o codice del progetto.")
    if target.exists():
        raise ValueError("La destinazione esiste già: scegliere un nuovo nome.")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description="MINI Faro Diagnostics — lettura OBD e file locali in sola lettura")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="Interfaccia locale con collegamento Veepeak su richiesta")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--data-dir", type=Path)
    s.add_argument("--no-browser", action="store_true")
    s = sub.add_parser("audit", help="Ricalcola l'audit dei sei firmware")
    s.add_argument("--output", type=Path, default=ROOT / "reports")
    s = sub.add_parser("import-csv", help="Normalizza un file CSV; conserva intatta la fonte")
    s.add_argument("file", type=Path)
    s.add_argument("--mapping", type=Path)
    s.add_argument("--output", required=True)
    s.add_argument("--demo", action="store_true")
    s = sub.add_parser("report", help="Crea un report HTML da una sessione JSON")
    s.add_argument("file", type=Path)
    s.add_argument("--output", required=True)
    s = sub.add_parser("compare", help="Confronta le statistiche di due sessioni JSON")
    s.add_argument("first", type=Path)
    s.add_argument("second", type=Path)
    s.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from .server import serve
            serve(port=args.port, data_dir=args.data_dir, open_browser=not args.no_browser)
        elif args.command == "audit":
            from .firmware import write_reports
            print(json.dumps(write_reports(ROOT, args.output), ensure_ascii=False, indent=2))
        elif args.command == "import-csv":
            from .telemetry import parse_csv
            mapping = json.loads(args.mapping.read_text(encoding="utf-8-sig")) if args.mapping else None
            session = parse_csv(args.file.read_bytes(), filename=args.file.name, mapping=mapping,
                                source_kind="demo" if args.demo else "imported")
            target = output_path(args.output)
            target.write_text(json.dumps(session, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            print(target)
        elif args.command == "report":
            from .reporting import render_session_html
            session = json.loads(args.file.read_text(encoding="utf-8-sig"))
            target = output_path(args.output)
            target.write_text(render_session_html(session), encoding="utf-8")
            print(target)
        elif args.command == "compare":
            from .telemetry import compare_sessions
            first = json.loads(args.first.read_text(encoding="utf-8-sig"))
            second = json.loads(args.second.read_text(encoding="utf-8-sig"))
            result = compare_sessions(first, second)
            target = output_path(args.output)
            target.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            print(target)
        return 0
    except (ValueError, OSError, KeyError) as exc:
        print(f"Operazione non completata: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    if sys.version_info < (3, 10):
        raise SystemExit("È richiesto Python 3.10 o successivo.")
    raise SystemExit(main())
