"""Interfaccia su loopback. Il collegamento diagnostico richiede un avvio esplicito."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .external_csv import EXPORTERS, MAX_EXTERNAL, parse_external
from .live import LiveDiagnostics
from .reporting import render_session_html
from .storage import SessionStore

ROOT = Path(__file__).resolve().parents[1]
MAX_BODY = 11 * 1024 * 1024
MAX_JSON = 64 * 1024


class AppState:
    def __init__(self, root: Path = ROOT, data_dir: Path | None = None):
        self.root = Path(root).resolve()
        directory = (Path(data_dir) if data_dir else self.root / "user_data").resolve()
        if directory == self.root or directory.is_relative_to(self.root / "firmware"):
            raise ValueError("La cartella dati deve essere separata dai firmware.")
        self.store = SessionStore(directory)
        self.live = LiveDiagnostics(self.store.directory)
        self.token = secrets.token_urlsafe(32)
        self.audit_cache = None
        self.audit_lock = threading.Lock()

    def audit(self, refresh=False):
        from .firmware import audit
        with self.audit_lock:
            if self.audit_cache is None or refresh:
                self.audit_cache = audit(self.root)
            return self.audit_cache

    def import_csv(self, raw, filename, mapping=None, kind="imported", exporter=None):
        from .telemetry import parse_csv
        session = (parse_external(raw, filename, exporter, mapping) if exporter else
                   parse_csv(raw, filename=filename, mapping=mapping, source_kind=kind))
        return self.store.save(session, raw, filename, kind)

    def demo(self):
        demo_file = self.root / "examples" / "DEMO_sintetica.csv"
        mapping_file = self.root / "examples" / "DEMO_mapping.json"
        mapping = json.loads(mapping_file.read_text(encoding="utf-8")) if mapping_file.exists() else None
        return self.import_csv(demo_file.read_bytes(), demo_file.name, mapping, "demo")


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MINIDiagnosticsLocal/" + __version__

        def log_message(self, fmt, *args):
            # Local logs omit filenames, query strings, tokens and diagnostics.
            return

        def _allowed(self):
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            host = self.headers.get("Host", "")
            if host not in hosts:
                self._json({"error": "Host non autorizzato: usare l'indirizzo locale stampato dal programma."}, 403)
                return False
            origin = self.headers.get("Origin")
            if origin and origin not in {f"http://{h}" for h in hosts}:
                self._json({"error": "Origine della richiesta non autorizzata."}, 403)
                return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                self._json({"error": "Richiesta da un altro sito bloccata."}, 403)
                return False
            return True

        def _send(self, body: bytes, mime: str, status=200, download=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, value, status=200):
            self._send(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                       "application/json; charset=utf-8", status)

        def _read(self, max_size=MAX_BODY):
            self._unread_body = False
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Trasferimento a blocchi non supportato.")
            length = self.headers.get("Content-Length")
            if length is None or not length.isdecimal():
                raise ValueError("Lunghezza della richiesta mancante o non valida.")
            count = int(length)
            if count > max_size:
                raise ValueError("File o richiesta troppo grande.")
            self.connection.settimeout(15)
            raw = self.rfile.read(count)
            if len(raw) != count:
                raise ValueError("Richiesta incompleta.")
            return raw

        def _body_json(self):
            raw = self._read(MAX_JSON)
            result = json.loads(raw.decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("Il corpo JSON deve essere un oggetto.")
            return result

        def do_GET(self):
            if not self._allowed():
                return
            parsed = urlsplit(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
            try:
                if path in {"/", "/index.html", "/app.js", "/live.js", "/trial.js", "/vehicle-profile.js", "/faults.js", "/style.css"}:
                    name = path[1:] or "index.html"
                    mime = {"index.html": "text/html", "app.js": "text/javascript", "live.js": "text/javascript",
                            "trial.js": "text/javascript", "vehicle-profile.js": "text/javascript",
                            "faults.js": "text/javascript", "style.css": "text/css"}[name]
                    self._send((state.root / "web" / name).read_bytes(), mime + "; charset=utf-8")
                elif path == "/api/bootstrap":
                    live = state.live.status()
                    self._json({"version": __version__, "token": state.token,
                                "mode": "live_readonly" if live["running"] else "offline_readonly",
                                "live_available": True, "live_transport": live["running"],
                                "ecu_connected": live["ecu_connected"], "sessions": state.store.list(),
                                "pilot_dossier": (state.root / "firmware" / "manifest.json").is_file()})
                elif path == "/api/live":
                    self._json(state.live.status())
                elif path == "/api/live/traces":
                    self._json(state.live.traces())
                elif path == "/api/live/fault-report":
                    from .faults import compare_scans, from_trace, monitor_report, report
                    source = query.get("ecu", [""])[0]
                    ident = query.get("id", [""])[0]
                    monitoring = query.get("view") == ["monitor"]
                    before = query.get("before", [""])[0]
                    if before:
                        if monitoring or not ident or before == ident:
                            raise ValueError("Selezionare due scansioni manuali distinte.")
                        result = compare_scans(state.live.trace_bytes(before), state.live.trace_bytes(ident), source)
                    elif ident:
                        result = from_trace(state.live.trace_bytes(ident), source, monitoring)
                    else:
                        current = state.live.status()
                        if source not in current["ecus"] or (not monitoring and current["snapshot"] != "completata"):
                            raise ValueError("Completare una lettura dei guasti per la ECU selezionata.")
                        page = current["ecus"][source]
                        if monitoring:
                            result = monitor_report(page.get("fault_history", {"latest": {}}), source,
                                                    current["vehicle"], current.get("protocol_id"))
                            result["observations"] = page["observations"]
                        else:
                            result = report(page["readings"], source, current["vehicle"], current["snapshot"],
                                            page.get("fault_history"), current.get("protocol_id"))
                    if query.get("format") == ["html"]:
                        from .reporting import render_fault_html
                        self._send(render_fault_html(result).encode("utf-8"), "text/html; charset=utf-8",
                                   download=f"Faro_Diagnostica_{source}.html")
                    elif query.get("format") == ["json"]:
                        self._send(json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8"),
                                   "application/json; charset=utf-8", download=f"MINI_Faro_DTC_{source}.json")
                    else:
                        self._json(result)
                elif path == "/api/live/trial-comparison":
                    from .diagnosis import compare_trial
                    result = compare_trial(state.live, query.get("trace", []), query.get("ecu", [""])[0])
                    self._send(json.dumps(result, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                               download="MINI_Collaudo_guidato.json" if query.get("format") == ["json"] else None)
                elif path == "/api/session/signals":
                    session = state.store.get(query.get("id", [""])[0])
                    self._json({"signals": session["signals"], "exporter": session["source"].get("exporter")})
                elif path == "/api/live/external-comparison":
                    from .diagnosis import compare_external
                    from .trace_analysis import analyze
                    trace = analyze(state.live.trace_bytes(query.get("trace", [""])[0]))
                    session = state.store.get(query.get("session", [""])[0])
                    self._json(compare_external(trace, query.get("ecu", [""])[0], query.get("pid", [""])[0],
                                                session, query.get("signal", [""])[0]))
                elif path == "/api/live/analysis":
                    from .trace_analysis import SOURCE, analyze
                    ident = query.get("id", [""])[0]
                    source = query.get("ecu", [""])[0]
                    if source and not SOURCE.fullmatch(source):
                        raise ValueError("Identificativo ECU non valido.")
                    report = analyze(state.live.trace_bytes(ident))
                    if source:
                        if source not in report["ecus"]:
                            raise ValueError("La centralina selezionata non compare nella registrazione.")
                        report["ecus"] = {source: report["ecus"][source]}
                    if query.get("format") == ["json"]:
                        self._send(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"),
                                   "application/json; charset=utf-8", download=f"MINI_Analisi_{ident}.json")
                    else:
                        for item in report["ecus"].values():
                            for section in (item, item.get("capture", {})):
                                if "alignment" in section:
                                    section["alignment"]["rows"] = section["alignment"]["rows"][-150:]
                        self._json(report)
                elif path == "/api/live/trace":
                    ident = query.get("id", [""])[0]
                    self._send(state.live.trace_bytes(ident), "application/x-ndjson", download=ident + ".jsonl")
                elif path == "/api/live/csv":
                    ident = query.get("id", [""])[0]
                    source = query.get("ecu", [""])[0]
                    self._send(state.live.trace_csv(ident, source), "text/csv; charset=utf-8",
                               download=f"MINI_{source}_{ident}.csv")
                elif path == "/api/sessions":
                    self._json(state.store.list())
                elif path == "/api/firmware":
                    self._json(state.audit())
                elif path == "/api/session":
                    self._json(state.store.get(query.get("id", [""])[0]))
                elif path == "/api/export":
                    ident = query.get("id", [""])[0]
                    session = state.store.get(ident)
                    fmt = query.get("format", ["html"])[0]
                    if fmt == "html":
                        self._send(render_session_html(session).encode("utf-8"), "text/html; charset=utf-8", download="MINI_Rapporto_sessione.html")
                    elif fmt == "json":
                        self._send(json.dumps(session, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"), "application/json; charset=utf-8", download="MINI_Sessione.json")
                    elif fmt == "csv":
                        from .telemetry import normalized_csv
                        self._send(normalized_csv(session).encode("utf-8-sig"), "text/csv; charset=utf-8", download="MINI_Sessione_normalizzata.csv")
                    elif fmt == "source":
                        self._send(state.store.raw(ident), "application/octet-stream", download="MINI_Sorgente_importata.csv")
                    else:
                        raise ValueError("Formato di esportazione non previsto.")
                else:
                    self._json({"error": "Risorsa non disponibile."}, 404)
            except KeyError:
                self._json({"error": "Sessione non trovata."}, 404)
            except (ValueError, UnicodeError, OSError) as exc:
                self._json({"error": str(exc)}, 400)
            except Exception as exc:
                self._json({"error": "Operazione non completata. Consultare i test e la documentazione.", "type": type(exc).__name__}, 500)

        def do_POST(self):
            self._unread_body = True
            try:
                self._handle_post()
            finally:
                # Windows can reset a connection closed with unread request bytes.
                # When a route ignores the body, deliver its reply first, then drain
                # only a bounded, length-delimited body before closing the socket.
                if self._unread_body:
                    try:
                        self._read(MAX_JSON)
                    except (ValueError, OSError):
                        pass

        def _handle_post(self):
            if not self._allowed():
                return
            token = self.headers.get("X-Mini-Token", "")
            if not token.isascii() or not hmac.compare_digest(token, state.token):
                self._json({"error": "Token locale assente o non valido. Ricaricare la pagina."}, 403)
                return
            parsed = urlsplit(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
            try:
                if path == "/api/import":
                    exporter = query.get("exporter", [None])[0]
                    if exporter is not None and exporter not in EXPORTERS:
                        raise ValueError("Origine CSV esterna non riconosciuta.")
                    raw = self._read(MAX_EXTERNAL if exporter else MAX_BODY)
                    mapping_text = self.headers.get("X-Mini-Mapping", "")
                    if len(mapping_text) > 16000:
                        raise ValueError("Mapping troppo grande.")
                    mapping = json.loads(mapping_text) if mapping_text else None
                    filename = query.get("filename", ["sessione.csv"])[0]
                    self._json(state.import_csv(raw, filename, mapping, exporter=exporter), 201)
                elif path in {"/api/live/connect", "/api/live/stop", "/api/live/snapshot", "/api/live/faults",
                              "/api/live/watch", "/api/live/capture", "/api/live/poll"}:
                    data = self._body_json()
                    allowed = {"connect": {"device", "vehicle"}, "watch": {"source", "pid"}, "poll": {"seconds"},
                               "capture": {"source", "profile", "confirmed", "multimeter"}}.get(path.rsplit("/", 1)[-1], set())
                    if set(data) - allowed:
                        raise ValueError("Parametro di acquisizione non previsto.")
                    if path.endswith("/connect"):
                        self._json(state.live.start(data.get("device"), data.get("vehicle")), 202)
                    elif path.endswith("/stop"):
                        self._json(state.live.stop())
                    elif path.endswith("/watch"):
                        self._json(state.live.watch(data.get("source"), data.get("pid")))
                    elif path.endswith("/poll"):
                        self._json(state.live.set_poll(data.get("seconds")))
                    elif path.endswith("/capture"):
                        self._json(state.live.capture(data.get("source"), data.get("profile"),
                                                       data.get("confirmed"), data.get("multimeter")), 202)
                    elif path.endswith("/faults"):
                        self._json(state.live.snapshot("faults"), 202)
                    else:
                        self._json(state.live.snapshot(), 202)
                elif path == "/api/demo":
                    self._json(state.demo(), 201)
                elif path == "/api/firmware/verify":
                    self._json(state.audit(refresh=True))
                elif path == "/api/note":
                    data = self._body_json()
                    self._json(state.store.add_note(data.get("id", ""), data.get("content", "")), 201)
                elif path == "/api/pair":
                    from .telemetry import pair_signals
                    data = self._body_json()
                    tolerance = float(data.get("tolerance_s", 0.25))
                    if not 0 <= tolerance <= 5:
                        raise ValueError("La tolleranza deve essere compresa tra 0 e 5 secondi.")
                    self._json(pair_signals(state.store.get(data.get("id", "")),
                                            data.get("requested", ""), data.get("actual", ""), tolerance_s=tolerance))
                elif path == "/api/compare":
                    from .telemetry import compare_sessions
                    data = self._body_json()
                    self._json(compare_sessions(state.store.get(data.get("first", "")),
                                                state.store.get(data.get("second", ""))))
                else:
                    self._json({"error": "Operazione non disponibile."}, 404)
            except KeyError:
                self._json({"error": "Sessione o segnale non trovato."}, 404)
            except (ValueError, UnicodeError, TypeError, OSError) as exc:
                self._json({"error": str(exc)}, 400)
            except Exception as exc:
                self._json({"error": "Operazione non completata.", "type": type(exc).__name__}, 500)
    return Handler


def create_server(state: AppState, port: int = 8765):
    class LocalServer(ThreadingHTTPServer):
        def server_close(self):
            state.live.close()
            super().server_close()
    return LocalServer(("127.0.0.1", port), make_handler(state))


def serve(root=ROOT, port=8765, data_dir=None, open_browser=True):
    state = AppState(root, data_dir)
    server = create_server(state, port)
    address = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Faro Diagnostics {__version__} · modalità locale in sola lettura", flush=True)
    print(f"Apri {address}", flush=True)
    print("Il Veepeak si collega dal pulsante nell'app. Arresta con CTRL+C.", flush=True)
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
