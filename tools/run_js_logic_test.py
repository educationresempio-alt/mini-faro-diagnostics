#!/usr/bin/env python3
"""Esegue logica JS con DOM simulato + backend vero; nessun browser/download.

Python 3.10+ e Node.js >=18 con fetch integrato. Il server e l'archivio sessioni
sono temporanei; il rapporto distingue espressamente questo test da un collaudo
visuale in un browser reale. Avvio: python tools/run_js_logic_test.py
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / "js_logic_validation.json")
    args = parser.parse_args()
    output = args.output.resolve()
    if output == ROOT or output.is_relative_to(ROOT / "firmware"):
        parser.error("Il rapporto deve essere esterno alla cartella firmware.")
    node = shutil.which("node") or os.environ.get("CODEX_PRIMARY_RUNTIME_NODE")
    if not node:
        print("Node.js non disponibile: test JS non eseguito. Nessun download tentato.", file=sys.stderr)
        return 2
    from mini_diag.server import AppState, create_server
    with tempfile.TemporaryDirectory(prefix="mini_js_logic_") as temporary:
        state = AppState(ROOT, Path(temporary) / "user_data")
        server = create_server(state, port=0)
        address = f"http://127.0.0.1:{server.server_address[1]}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            completed = subprocess.run(
                [node, str(ROOT / "tools" / "js_logic_test.cjs"), address, str(ROOT)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120,
            )
            try:
                report = json.loads(completed.stdout)
            except json.JSONDecodeError:
                print("Test JS interrotto senza rapporto JSON valido.", file=sys.stderr)
                print(completed.stderr[-4000:], file=sys.stderr)
                return 1
            report["server_storage"] = "temporary_directory_removed_after_test"
            report["server_binding"] = "127.0.0.1:ephemeral_port"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Logica JS con DOM simulato: {report['status']}; {report['passed']} controlli superati, {report['failed']} falliti.")
            print("Browser reale, rendering e hardware NON verificati da questo test.")
            print(f"Rapporto: {output}")
            if completed.returncode:
                print(json.dumps(report.get("error"), ensure_ascii=False), file=sys.stderr)
            return completed.returncode
        except subprocess.TimeoutExpired:
            print("Timeout test JS; nessun esito positivo viene dichiarato.", file=sys.stderr)
            return 1
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    raise SystemExit(main())
