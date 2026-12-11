"""A single cancellable local acquisition. No device I/O at process or page startup."""
from __future__ import annotations

import copy
import csv
import io
import itertools
import json
import math
import re
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import veepeak_windows as windows
from .elm import ELM, can_payloads
from .intake import GUIDED, PROFILES, schedule, voltage_disagreement
from .live_pids import BASES, DATA_PIDS, FOCUS, decode, monitor_status
from .obd_readonly import DTC_MODES, ProtocolError
from .storage import validate_id
from .vehicle import offline_only, vehicle_profile

LIMIT_BYTES = 16 * 1024 * 1024
LIMIT_SECONDS = 45 * 60


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def initial():
    return {"phase": "idle", "message": "Pronto per la connessione.", "ecu_connected": False,
            "adapter": None, "protocol": None, "voltage": None, "devices": [], "ecus": {},
            "trace": None, "watch": None, "capture": None,
            "snapshot": "disponibile dopo la connessione", "snapshot_scope": None,
            "vehicle": None, "running": False}


class LiveDiagnostics:
    def __init__(self, directory, discover=None, opener=None, interval=0.25):
        self.directory = Path(directory).resolve()
        self.discover = discover or windows.paired_devices
        self.opener = opener or windows.open_rfcomm
        self.interval = interval
        self.lock = threading.RLock()
        self.state = initial()
        self.worker = None
        self.cancel = threading.Event()
        self.full = threading.Event()

    def status(self):
        with self.lock:
            result = copy.deepcopy(self.state)
        for page in result["ecus"].values():
            reads = page["readings"]
            page["monitor_status"] = monitor_status(reads.get("0101", {}).get("readiness"),
                                                    reads.get("0141", {}).get("readiness"))
        return result

    def update(self, **fields):
        with self.lock:
            self.state.update(fields)

    def start(self, selected=None, vehicle=None):
        if selected is not None and (type(selected) is not str or not re.fullmatch("[0-9A-F]{12}", selected)):
            raise ValueError("Selezione Veepeak non valida.")
        vehicle = vehicle_profile(vehicle)
        if offline_only(vehicle):
            raise ValueError("Per questo profilo sono disponibili le registrazioni e le importazioni offline.")
        with self.lock:
            if self.worker and self.worker.is_alive():
                if vehicle != self.state["vehicle"]:
                    raise ValueError("È già aperta una lettura con un altro profilo vettura.")
                return self.status()
            self.state = initial()
            self.state.update(phase="discovery", message="Ricerca tra i dispositivi associati a Windows.",
                              vehicle=vehicle, running=True)
            self.cancel.clear()
            self.full.clear()
            self.worker = threading.Thread(target=self._run, args=(selected,), name="MINI-Veepeak", daemon=True)
            self.worker.start()
            return self.status()

    def stop(self):
        with self.lock:
            if self.worker and self.worker.is_alive() and self.state["running"]:
                self.cancel.set()
                self.update(phase="stopping", message="Arresto delle letture in corso.", ecu_connected=False)
            return self.status()

    def snapshot(self, scope="complete"):
        if scope not in ("complete", "faults"):
            raise ValueError("Tipo di lettura non disponibile.")
        with self.lock:
            if self.state["phase"] != "active":
                raise ValueError("Collegare prima il Veepeak alla centralina.")
            if self.state["capture"]:
                raise ValueError("La diagnostica completa è sospesa durante il profilo di acquisizione.")
            if self.state["snapshot"] not in {"in corso", "in coda"}:
                self.update(snapshot="in coda", snapshot_scope=scope)
                self.full.set()
            return self.status()

    def watch(self, source, pid):
        with self.lock:
            page = self.state["ecus"].get(source) if type(source) is str else None
            if self.state["phase"] != "active" or not page:
                raise ValueError("Selezionare una centralina collegata.")
            if (type(pid) is not int or pid not in DATA_PIDS or
                    f"{pid:02X}" not in page["supported"].get("01", [])):
                raise ValueError("Parametro assente dal catalogo o dalla bitmap del rispondente.")
            self.update(watch={"source": source, "pid": pid})
            return self.status()

    def capture(self, source, profile, confirmed=None, multimeter=None):
        if type(profile) is not str or profile not in PROFILES:
            raise ValueError("Profilo di acquisizione non valido.")
        guided = confirmed is not None
        if guided and (confirmed is not True or profile not in GUIDED):
            raise ValueError("Confermare le condizioni del collaudo prima di acquisire.")
        if profile in {"keyon", "warm"} and not guided:
            raise ValueError("Questa fase richiede la conferma dell’operatore.")
        if multimeter is not None and (not guided or type(multimeter) not in {int,float} or
                                       not 0 < multimeter <= 35 or not math.isfinite(multimeter)):
            raise ValueError("Inserire una tensione misurata in volt, maggiore di zero e fino a 35 V.")
        with self.lock:
            page = self.state["ecus"].get(source) if type(source) is str else None
            if self.state["phase"] != "active" or not page:
                raise ValueError("Selezionare una centralina collegata.")
            if self.state["capture"] or self.state["snapshot"] in {"in corso", "in coda"}:
                raise ValueError("Attendere la fine dell’acquisizione o della diagnostica in corso.")
            if "10" not in page["supported"].get("01", []):
                raise ValueError("Il rispondente non dichiara il PID MAF 10.")
            if guided and "0C" not in page["supported"].get("01", []):
                raise ValueError("Il rispondente deve dichiarare il regime motore per il collaudo guidato.")
            self.update(capture={"source": source, "profile": profile, "seconds": PROFILES[profile],
                                 "remaining": PROFILES[profile], "status": "in coda",
                                 "guided": guided, "multimeter_v": multimeter,
                                 "operator_utc": stamp() if guided else None})
            return self.status()

    def close(self):
        self.stop()
        if self.worker:
            self.worker.join(timeout=12)

    def trace_path(self, ident):
        path = self.directory / "veepeak" / (validate_id(ident) + ".jsonl")
        if path.resolve() != path:
            raise ValueError("Percorso della registrazione non valido.")
        return path

    def trace_bytes(self, ident):
        with self.trace_path(ident).open("rb") as stream:
            data = stream.read(LIMIT_BYTES + 512 * 1024)
        end = data.rfind(b"\n")
        return data[:end+1]

    def traces(self):
        directory = self.directory / "veepeak"
        if directory.resolve() != directory:
            raise ValueError("Cartella registrazioni non valida.")
        result = []
        for path in directory.glob("*.jsonl"):
            if not re.fullmatch(r"[a-f0-9]{32}", path.stem) or path.resolve() != path or not path.is_file():
                continue
            info = path.stat()
            result.append({"id": path.stem, "modified": info.st_mtime})
        return sorted(result, key=lambda row: row["modified"], reverse=True)

    def trace_csv(self, ident, source):
        if not re.fullmatch(r"7E[89A-F]|18DAF1[0-9A-F]{2}", source):
            raise ValueError("Identificativo ECU non valido.")
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["timestamp", "signal", "value", "unit", "ecu", "obd_pid", "quality"])
        count = 0
        for line in self.trace_bytes(ident).splitlines():
            row = json.loads(line)
            if row.get("source") != source or not row.get("request", "").startswith("01"):
                continue
            for signal in row.get("signals", []):
                if type(signal["value"]) not in {int, float} or signal.get("quality"):
                    continue
                pid = row["request"][2:]
                label = f"{source} PID {pid} {signal['label']}"
                unit = signal["unit"]
                if unit == "kPa" and pid in {"0B", "33", "53", "59", "6F"}:
                    unit = "kPa(a)"
                writer.writerow([row["utc"], label, signal["value"], unit, source, pid, row["quality"]])
                count += 1
        if not count:
            raise ValueError("Nessun campione numerico valido per questa ECU.")
        return output.getvalue().encode("utf-8-sig")

    def _run(self, selected):
        phase, message = "stopped", "Acquisizione interrotta. Registrazione conservata sul PC."
        try:
            devices = self.discover()
            if self.cancel.is_set():
                raise InterruptedError()
            if not devices:
                phase, message = "missing", "VEEPEAK assente. Associalo nelle impostazioni Bluetooth di Windows e riprova."
                return
            if selected is None and len(devices) != 1:
                self.update(devices=devices)
                phase, message = "choose", "Sono presenti più Veepeak. Seleziona quello della tua vettura."
                return
            device = next((d for d in devices if selected is None or d["id"] == selected), None)
            if device is None:
                raise ValueError("Il Veepeak scelto non figura più tra i dispositivi associati.")
            self.update(phase="connecting", message="Apertura del servizio seriale Bluetooth del Veepeak.")
            with closing(self.opener(device, self.cancel)) as stream:
                ident = uuid.uuid4().hex
                path = self.trace_path(ident)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8", newline="\n") as log:
                    self.update(trace=ident, phase="adapter", message="Identificazione dell’adattatore e ricerca della centralina.")
                    def write(event):
                        log.write(json.dumps({"utc": stamp(), **event}, ensure_ascii=False, allow_nan=False) + "\n")
                        log.flush()
                    write({"event": "start", "device": device["name"], "transport": "Bluetooth Classic RFCOMM",
                           "vehicle": self.state["vehicle"]})
                    def record(command, raw, quality, elapsed):
                        write({"tx": command, "rx_hex": raw.hex(), "quality": quality, "duration_ms": elapsed})
                        if log.tell() >= LIMIT_BYTES:
                            raise ValueError("Limite registrazione di 16 MiB raggiunto. Acquisizione terminata.")
                    elm = ELM(stream, self.cancel, record, self.interval)
                    try:
                        Acquisition(self, elm, write).run()
                    finally:
                        write({"event": "end"})
        except InterruptedError:
            pass
        except (ValueError, OSError, RuntimeError) as exc:
            phase, message = "error", str(exc)
        except Exception as exc:
            phase, message = "error", f"Acquisizione terminata per errore {type(exc).__name__}."
        finally:
            with self.lock:
                if self.cancel.is_set():
                    phase, message = "stopped", "Letture interrotte."
                if self.state["snapshot"] in {"in coda", "in corso"}:
                    self.state["snapshot"] = "interrotta"
                capture = self.state["capture"]
                if capture and capture["status"] in {"in coda", "in corso"}:
                    capture["status"] = "interrotta"
                if capture and capture["status"] == "completata":
                    message = "Profilo completato. Registrazione salvata e collegamento chiuso."
                self.update(phase=phase, message=message, running=False, ecu_connected=False)


class Acquisition:
    def __init__(self, owner, elm, write):
        self.owner, self.elm, self.write = owner, elm, write
        self.support = {}  # mode -> responder -> set of advertised identifiers
        self.protocol = ""
        self.deadline = time.monotonic() + LIMIT_SECONDS
        self.adapter_voltage = None
        self.voltage_at = None

    def check(self):
        if self.owner.cancel.is_set():
            raise InterruptedError()
        if time.monotonic() >= self.deadline:
            raise ValueError("Durata massima di 45 minuti raggiunta. Registrazione terminata.")

    def query(self, mode, pid=None, lines=None, only=None):
        self.check()
        if lines is None:
            lines = self.elm.read(mode, pid)
        frames, errors = can_payloads(lines, self.protocol)
        key = f"{mode:02X}" + ("" if pid is None else f"{pid:02X}")
        result = {}
        sources = set(frames) | (set(errors) - {"ELM"})
        if only is not None:
            sources = set(only)
        elif mode in DTC_MODES or (mode != 1 and pid == 0):
            sources.update(self.support.get(1, {}))
        for ecu in sorted(sources):
            entry = {"utc": stamp(), "quality": "indisponibile"}
            try:
                payloads = frames.get(ecu, [])
                if not payloads:
                    raise ProtocolError(errors.get(ecu, errors.get("ELM", "Nessuna risposta da questa ECU.")))
                while len(payloads) > 1 and payloads[0] == bytes((0x7F, mode, 0x78)):
                    payloads = payloads[1:]  # response pending, followed by the final reply
                if len(payloads) != 1 and mode != 6:
                    raise ProtocolError("Risposta duplicata o ambigua.")
                parts = [decode(mode, pid, payload) for payload in payloads]
                if len(parts) == 1:
                    decoded = parts[0]
                elif pid not in BASES:
                    decoded = {"test": [t for part in parts for t in part["test"]]}
                else:
                    raise ProtocolError("Bitmap duplicata.")
                entry.update(quality="valido", payloads=[p.hex(" ").upper() for p in payloads], **decoded)
                result[ecu] = decoded
            except ProtocolError as exc:
                entry["reason"] = str(exc)
            # Ignore unsolicited/malformed responders until a valid reply identifies them.
            with self.owner.lock:
                ecus = self.owner.state["ecus"]
                if ecu not in result and ecu not in ecus:
                    continue
                page = ecus.setdefault(ecu, {"supported": {}, "readings": {}})
                if "supports" in entry:
                    values = self.support.setdefault(mode, {}).setdefault(ecu, set())
                    values.update(entry["supports"])
                    page["supported"][f"{mode:02X}"] = [f"{i:02X}" for i in sorted(values)]
                    if mode == 1:
                        page["watchable"] = sorted(values & DATA_PIDS)
                page["readings"][key] = entry
                if key == "0142" and ecu in result and self.voltage_at is not None and time.monotonic() - self.voltage_at <= 60:
                    ecu_voltage = entry["signals"][0]["value"]
                    if voltage_disagreement(self.adapter_voltage, ecu_voltage):
                        page["voltage_warning"] = {"adapter": self.adapter_voltage, "ecu": ecu_voltage,
                                                   "utc": entry["utc"]}
            self.write({"source": ecu, "request": key, **entry})
        return result

    def interested(self, mode, pid):
        return {ecu for ecu, ids in self.support.get(mode, {}).items() if pid in ids}

    def discover_mode(self, mode):
        for base in sorted(BASES):
            interested = self.interested(mode, base) if base else None
            if base and not interested:
                break
            self.query(mode, base, only=interested)
            yield

    def declared(self, mode):
        return set().union(*self.support.get(mode, {}).values()) - BASES

    def advertised_read(self, mode, pid, only=None):
        sources = self.interested(mode, pid)
        if only is not None:
            sources &= only
        if sources:
            return self.query(mode, pid, only=sources)
        return {}

    def diagnostics(self, full, faults_only=False):
        if full:
            refresh_modes = (2,) if faults_only else (2, 6, 9)
            clear = {f"{mode:02X}" for mode in refresh_modes}
            for mode in refresh_modes:
                self.support.pop(mode, None)
            with self.owner.lock:
                for page in self.owner.state["ecus"].values():
                    for mode in clear:
                        page["supported"].pop(mode, None)
                    for key in list(page["readings"]):
                        if key[:2] in clear or key in {"03", "07", "0A", "0101", "0141"}:
                            del page["readings"][key]
        for mode in (3, 7, 10):
            self.query(mode)
            yield
        if not faults_only:
            yield from self.discover_mode(9)
            for pid in (sorted(self.declared(9)) if full else (2, 4, 6, 10)):
                self.advertised_read(9, pid)
                yield
        for pid in (1, 0x41):
            self.advertised_read(1, pid)
            yield
        if not full:
            return
        yield from self.discover_mode(2)
        frames = self.advertised_read(2, 2)
        yield
        frozen = {ecu for ecu, data in frames.items() if data["freeze_dtc"]}
        for pid in sorted((self.declared(2) & DATA_PIDS) - {2}):
            self.advertised_read(2, pid, frozen)
            yield
        if faults_only:
            return
        yield from self.discover_mode(6)
        for mid in sorted(self.declared(6)):
            self.advertised_read(6, mid)
            yield
        for pid in sorted(self.declared(1) & DATA_PIDS - set(FOCUS) - {1, 0x41}):
            self.advertised_read(1, pid)
            yield

    def run(self):
        self.elm.adapter("ATZ", 8)
        banner = self.elm.adapter("ATI")
        if len(banner) != 1 or not re.search(r"\bELM327\b", banner[0]):
            raise ProtocolError("Identità ELM327 non confermata dal Veepeak.")
        self.owner.update(adapter=banner[0][:80])
        for command in ("ATE0", "ATL0", "ATS1", "ATH1", "ATD0", "ATCAF1", "ATCFC1", "ATAL", "ATM0", "ATTP0"):
            if self.elm.adapter(command) != ["OK"]:
                raise ProtocolError(f"Configurazione Veepeak non confermata ({command}).")
        voltage = self.elm.adapter("ATRV")
        if len(voltage) == 1 and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?V", voltage[0]):
            self.owner.update(voltage=voltage[0])
            self.adapter_voltage = float(voltage[0][:-1])
            self.voltage_at = time.monotonic()
        first = self.elm.read(1, 0, timeout=16)
        protocol = self.elm.adapter("ATDPN")
        if len(protocol) != 1 or not re.fullmatch("A?[6789]", protocol[0]):
            raise ProtocolError("Protocollo CAN ISO 15765-4 non confermato. Verificare quadro acceso e presa OBD.")
        self.protocol = protocol[0][-1]
        self.owner.update(protocol="ISO 15765-4 · " + {"6": "11 bit / 500 kbit/s", "7": "29 bit / 500 kbit/s",
                                                     "8": "11 bit / 250 kbit/s", "9": "29 bit / 250 kbit/s"}[self.protocol])
        if not self.query(1, 0, lines=first):
            raise ProtocolError("Adattatore raggiunto, nessuna bitmap 0100 valida dalla centralina.")
        for base in sorted(BASES - {0}):
            sources = self.interested(1, base)
            if not sources:
                break
            self.query(1, base, only=sources)
        self.owner.update(phase="active", message="Centralina rilevata. Letture OBD in corso.",
                          ecu_connected=True, snapshot="pronta")
        pids = [p for p in FOCUS if p in self.declared(1)]
        rotation = itertools.cycle(pids or [0])
        details = self.diagnostics(False)
        full = False
        misses = 0
        capture_end = None
        while True:
            self.check()
            with self.owner.lock:
                capture = self.owner.state["capture"]
            if capture:
                if capture_end is None:
                    if capture["guided"]:
                        self.preflight_capture(capture)
                    profile = schedule(capture["profile"], self.support[1][capture["source"]])
                    capture_rotation = itertools.cycle(profile)
                    if capture["profile"] == "maf":
                        self.elm.interval = min(self.elm.interval, .10)
                    capture_end = time.monotonic() + capture["seconds"]
                    self.write({"event": "capture", **{k: capture[k] for k in (
                        "source", "profile", "seconds", "guided", "multimeter_v", "operator_utc")}})
                    misses = 0
                remaining = max(0, capture_end - time.monotonic())
                with self.owner.lock:
                    capture.update(remaining=int(remaining + .999), status="in corso" if remaining else "completata")
                if not remaining:
                    self.write({"event": "capture_complete", "source": capture["source"], "profile": capture["profile"]})
                    return
                pid = next(capture_rotation)
                live = self.advertised_read(1, pid, {capture["source"]})
                misses = 0 if live else misses + 1
                if misses >= len(profile):
                    if not self.query(1, 0, only={capture["source"]}):
                        raise ConnectionError("Il rispondente del profilo non è più raggiungibile.")
                    misses = 0
                continue
            pid = next(rotation)
            live = self.advertised_read(1, pid) if pid else self.query(1, 0, only=set(self.support[1]))
            misses = 0 if live else misses + 1
            if misses >= max(4, len(pids)):
                if not self.query(1, 0, only=set(self.support[1])):
                    raise ConnectionError("La centralina non risponde più alla verifica di collegamento.")
                misses = 0
            with self.owner.lock:
                watch = self.owner.state["watch"]
            if watch and watch["pid"] != pid:
                self.advertised_read(1, watch["pid"])
            if self.owner.full.is_set():
                self.owner.full.clear()
                scope = self.owner.state["snapshot_scope"]
                self.write({"event": "scan_start", "scope": scope})
                details, full = self.diagnostics(True, faults_only=scope == "faults"), True
                self.owner.update(snapshot="in corso")
            if details is not None and next(details, False) is False:
                details = None
                if full:
                    self.write({"event": "scan_complete", "scope": scope})
                    self.owner.update(snapshot="completata")

    def preflight_capture(self, capture):
        source = capture["source"]
        response = self.advertised_read(1, 0x0C, {source}).get(source, {})
        signals = response.get("signals", [])
        if not signals:
            raise ValueError("Regime non disponibile alla conferma. Ripetere la fase.")
        must_be_off = capture["profile"] in {"keyon", "cold"}
        if (signals[0]["value"] == 0) != must_be_off:
            raise ValueError("Regime incompatibile con la fase confermata. Ripetere nelle condizioni indicate.")
        if capture["multimeter_v"] is not None:
            voltage = self.elm.adapter("ATRV")
            ecu = self.advertised_read(1, 0x42, {source}).get(source, {})
            measured = ecu.get("signals", [])
            adapter = float(voltage[0][:-1]) if len(voltage) == 1 and re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?V", voltage[0]) else None
            self.write({"event": "supply_check", "source": source, "multimeter_v": capture["multimeter_v"],
                        "operator_utc": capture["operator_utc"], "adapter_v": adapter,
                        "ecu_v": measured[0]["value"] if measured else None})
