"""Replay local ELM transactions from their original CAN frames."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import re
from statistics import median

from .elm import ADAPTER, can_payloads, read_command
from .intake import ALIGN_SECONDS, align, maf_variability, overview, voltage_disagreement
from .live_pids import decode, monitor_status
from .obd_readonly import ProtocolError

# Independent byte formulas for the measurements cited in the intake report.
# Each entry is (data bytes, multiplier, divisor, offset).
INTAKE_FORMULAS = {
    "04": (1, 100, 255, 0), "05": (1, 1, 1, -40), "0B": (1, 1, 1, 0),
    "0C": (2, 1, 4, 0), "0D": (1, 1, 1, 0), "0F": (1, 1, 1, -40),
    "10": (2, 1, 100, 0), "11": (1, 100, 255, 0), "23": (2, 10, 1, 0),
    "2C": (1, 100, 255, 0), "2D": (1, 100, 128, -100), "33": (1, 1, 1, 0),
    "3C": (2, 1, 10, -40),
    "42": (2, 1, 1000, 0), "45": (1, 100, 255, 0), "4C": (1, 100, 255, 0),
}
SOURCE = re.compile(r"7E[89A-F]|18DAF1[0-9A-F]{2}")


def elm_lines(row):
    raw = bytes.fromhex(row["rx_hex"])
    body, separator, after = raw.partition(b">")
    if not separator or after.strip() or row.get("quality") != "completa":
        raise ProtocolError("Transazione ELM incompleta.")
    lines = (line.strip().upper() for line in body.decode("ascii").splitlines())
    return [line for line in lines if line and line != row["tx"]]


def diagnose(source, measurements, statuses, voltage, voltage_time):
    findings = []
    supply = measurements.get("42", ())
    # ATRV was captured at connection. Compare only the nearest ECU sample within 60 s.
    near = min(supply, key=lambda p: abs(p[0]-voltage_time), default=None) if voltage_time is not None else None
    if near and abs(near[0]-voltage_time) <= 60 and voltage_disagreement(voltage, near[1]):
        findings.append({"title": "Tensione adattatore discordante",
                         "evidence": f"ATRV {voltage:g} V, ECU {near[1]:.2f} V, distanza {abs(near[0]-voltage_time):.1f} s.",
                         "hypothesis": "Misura o scala dell’adattatore da verificare.",
                         "verify": "Ripetere le due letture a tensione stabile e confrontare con una misura indipendente già disponibile."})
    maf = overview(measurements.get("10", ()))
    rpm = overview(measurements.get("0C", ()))
    map_stats = overview(measurements.get("0B", ()))
    speed = overview(measurements.get("0D", ()))
    if maf and rpm and map_stats and speed and speed["max"] == 0 and rpm["max"]-rpm["min"] <= 50 and map_stats["max"]-map_stats["min"] <= 2 and maf["max"]-maf["min"] >= 5:
        findings.append({"title": "MAF variabile con regime e MAP stabili a veicolo fermo",
                         "evidence": f"MAF {maf['min']:.2f}–{maf['max']:.2f} g/s, RPM {rpm['min']:g}–{rpm['max']:g}, MAP {map_stats['min']:g}–{map_stats['max']:g} kPa.",
                         "hypothesis": "Variazione del ricambio aria, del comando EGR, del sensore o del segnale elettrico.",
                         "verify": "Ripetere con i profili MAF e Minimo. Allineare EGR e massa aria richiesta se disponibili per questa ECU."})
    if maf and maf["hz"] is not None and maf["hz"] < 1:
        findings.append({"title": "Campionamento MAF diradato",
                         "evidence": f"{maf['hz']:.2f} campioni/s medi sulla finestra MAF.",
                         "hypothesis": "La rotazione dei PID può perdere transitori tra due letture.",
                         "verify": "Ripetere con il profilo dedicato e confrontare frequenza e distribuzione dei campioni."})
    if measurements.get("11") and measurements.get("45") and measurements.get("4C"):
        findings.append({"title": "Tre PID farfalla con riferimenti diversi",
                         "evidence": "Il PID 11 è la posizione assoluta generica, il 45 quella relativa e il 4C il comando generico.",
                         "hypothesis": "I tre segnali hanno riferimenti e significati diversi.",
                         "verify": "Confrontare posizione richiesta ed effettiva dello stesso attuatore con parametri validati per questa ECU."})
    missing = [m["monitor"] for m in statuses if m["dalla_cancellazione"] == "non supportato" and
               m["monitor"] in {"Sovralimentazione", "Filtro particolato", "EGR/VVT"}]
    if missing:
        findings.append({"title": "Monitor non supportati nella dichiarazione standard",
                         "evidence": f"ECU {source}, PID 01: " + ", ".join(missing) + ".",
                         "hypothesis": "La dichiarazione OBD dipende da versione, configurazione e software della centralina.",
                         "verify": "Verificare il dataset OEM della stessa variante e lo stato dei sistemi nella memoria BMW."})
    return findings


def analyze(raw, tolerance=ALIGN_SECONDS):
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not rows or rows[0].get("event") != "start":
        raise ValueError("Inizio della traccia Veepeak assente.")
    start = datetime.fromisoformat(rows[0]["utc"])
    protocol = None
    for row in rows:
        if row.get("tx") == "ATDPN":
            lines = elm_lines(row)
            if len(lines) == 1 and re.fullmatch(r"A?[6789]", lines[0]):
                protocol = lines[0][-1]
                break
    if protocol is None:
        raise ValueError("Protocollo CAN non verificabile nella traccia.")

    transactions, rejected, archived_checks = Counter(), Counter(), Counter()
    per_source = defaultdict(Counter)
    series = defaultdict(lambda: defaultdict(list))
    readings = defaultdict(dict)
    frames_seen, durations, profiles, supply_checks = {}, defaultdict(list), [], []
    voltage, voltage_time = None, None
    for row in rows:
        if row.get("event") == "capture":
            profiles.append({k: row.get(k) for k in ("utc", "profile", "source", "seconds", "guided", "operator_utc")})
        if row.get("event") == "capture_complete" and profiles and all(
                row[key] == profiles[-1][key] for key in ("profile", "source")):
            profiles[-1]["complete"] = True
        if row.get("event") == "supply_check":
            check = {k: row.get(k) for k in ("utc", "source", "operator_utc", "multimeter_v", "adapter_v", "ecu_v")}
            for key in ("adapter_v", "ecu_v"):
                check[key + "_discordant"] = voltage_disagreement(check["multimeter_v"], check[key])
            supply_checks.append(check)
        command = row.get("tx")
        if not command:
            if row.get("quality") == "valido" and row.get("source"):
                key, source = row["request"], row["source"]
                actual = frames_seen.get((source, key))
                same = actual is not None and actual == row.get("payloads")
                archived_checks["payloads_coincidenti" if same else "payloads_discordanti"] += 1
            continue
        transactions[command] += 1
        when = (datetime.fromisoformat(row["utc"]) - start).total_seconds()
        try:
            lines = elm_lines(row)
            if command in ADAPTER:
                if command == "ATRV" and len(lines) == 1 and re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?V", lines[0]):
                    voltage, voltage_time = float(lines[0][:-1]), when
                continue
            mode = int(command[:2], 16)
            pid = int(command[2:4], 16) if len(command) > 2 else None
            if command != read_command(mode, pid):
                raise ProtocolError("Richiesta fuori dal catalogo.")
            key = command[:4]
            frames, issues = can_payloads(lines, protocol)
        except (ValueError, KeyError) as exc:
            rejected[str(exc)] += 1
            continue
        rejected.update(issues.values())
        if type(row.get("duration_ms")) is int:
            durations[key].append(row["duration_ms"])
        for source, payloads in frames.items():
            while len(payloads) > 1 and payloads[0] == bytes((0x7F, mode, 0x78)):
                payloads = payloads[1:]
            try:
                if len(payloads) != 1 and (mode != 6 or pid % 32 == 0):
                    raise ProtocolError("Più risposte inattese dalla stessa ECU.")
                decoded = [decode(mode, pid, payload) for payload in payloads]
            except ProtocolError as exc:
                rejected[str(exc)] += 1
                continue
            frames_seen[source, key] = [payload.hex(" ").upper() for payload in payloads]
            per_source[source][key] += 1
            if key != "0902":  # do not propagate VIN into derived reports
                readings[source][key] = decoded[0] if len(decoded) == 1 else {"test": [t for d in decoded for t in d["test"]]}
            code = key[2:]
            if mode == 1 and code in INTAKE_FORMULAS:
                width, mul, div, shift = INTAKE_FORMULAS[code]
                data = payloads[0][2:]
                if len(data) != width:
                    raise ProtocolError("Lunghezza inattesa nel confronto delle formule.")
                value = int.from_bytes(data, "big") * mul / div + shift
                if abs(value - decoded[0]["signals"][0]["value"]) > 1e-8:
                    rejected["Discordanza tra formule indipendenti e decoder"] += 1
                series[source][code].append((when, value))
    ecus = {}
    for source, counts in sorted(per_source.items()):
        measurements = {key: sorted(samples) for key, samples in sorted(series[source].items())}
        timing = align(measurements, tolerance)
        items = readings[source]
        statuses = monitor_status(items.get("0101", {}).get("readiness"), items.get("0141", {}).get("readiness"))
        ecus[source] = {
            "counts": dict(counts), "readings": items, "monitor_status": statuses,
            "series_stats": {key: overview(samples) for key, samples in measurements.items()},
            "alignment": timing, "maf_variability": maf_variability(measurements.get("10", ())),
            "findings": diagnose(source, measurements, statuses, voltage, voltage_time),
        }
        capture = next((profile for profile in reversed(profiles) if profile["source"] == source), None)
        if capture:
            threshold = (datetime.fromisoformat(capture["utc"]) - start).total_seconds()
            segment = {key: [p for p in samples if p[0] >= threshold] for key, samples in measurements.items()}
            ecus[source]["capture"] = {"profile": capture["profile"],
                                       "series_stats": {key: overview(samples) for key, samples in segment.items()},
                                       "alignment": align(segment, tolerance),
                                       "maf_variability": maf_variability(segment.get("10", ()))}
    return {"start_utc": rows[0]["utc"], "last_utc": rows[-1]["utc"], "closed": rows[-1].get("event") == "end",
            "vehicle": rows[0].get("vehicle"),
            "sha256": sha256(raw).hexdigest(), "records": len(rows), "transactions": dict(transactions),
            "protocol": protocol, "profiles": profiles, "archived_checks": dict(archived_checks),
            "rejected": dict(rejected), "adapter_voltage": voltage, "supply_checks": supply_checks, "ecus": ecus,
            "median_response_ms": {key: median(ms) for key, ms in durations.items()}}
