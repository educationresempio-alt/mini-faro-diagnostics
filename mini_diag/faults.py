"""Read-only J1979 fault report from one responder, live or replayed from the wire."""
from datetime import datetime, timezone
from io import BytesIO
import json
import re

from .casework import assess, descriptions, observations
from .elm import read_command
from .fault_monitor import CONTEXT_KEYS, SERVICES, WATCH_KEYS, new_history, observe
from .live_pids import monitor_status
from .obd_readonly import ProtocolError
from .protocols import LEGACY, PROTOCOLS, SOURCE, decode_packets, elm_protocol, response_packets
from .trace_analysis import diagnose, elm_lines
from .vehicle import vehicle_profile


VIN_SHAPE = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.I)


def report(readings, ecu, vehicle=None, scan="registrata", history=None, protocol=None):
    def evidence(key):
        sample = readings.get(key, {})
        return {"utc": sample.get("utc"), "quality": sample.get("quality", "non letto"),
                "reason": sample.get("reason"), "raw_response_hex": sample.get("payloads")}

    statuses = []
    for key, label in SERVICES.items():
        item = evidence(key)
        if key == "0A" and protocol in LEGACY:
            item.update(quality="non previsto", reason="Servizio 0A riservato al profilo CAN.")
        codes = readings[key]["codes"] if item["quality"] == "valido" else None
        statuses.append({**item, "service": key, "label": label, "codes": codes})

    freeze = evidence("0202")
    freeze_codes = readings.get("0202", {}).get("freeze_dtc") if freeze["quality"] == "valido" else None
    fields = []
    if freeze_codes:
        for key in sorted(readings):
            if key.startswith("02") and readings[key].get("signals"):
                fields.append({"pid": key[2:], **evidence(key), "signals": readings[key]["signals"]})
    ready = readings.get("0101", {}).get("readiness") or {}
    cycle = readings.get("0141", {}).get("readiness")
    label = None
    if vehicle:
        label = {key: vehicle.get(key) for key in ("model", "model_year", "powertrain", "series_or_engine")}
        if "make" in vehicle:
            label["make"] = vehicle["make"]
        for key in {"model", "series_or_engine", "make"} & label.keys():
            label[key] = VIN_SHAPE.sub("[omesso]", label[key] or "")
    freeze_frame = {**freeze, "dtcs": freeze_codes, "fields": fields}
    summary = {item["service"]: {"value": item["codes"], "utc": item["utc"]} for item in statuses}
    if "DTC_memorizzati" in ready:
        summary["0101"] = {"value": {"stored_count": ready["DTC_memorizzati"]}, "utc": readings["0101"]["utc"]}
    return {"schema": "mini-faro.dtc.v1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "protocol": PROTOCOLS.get(protocol), "descriptions": descriptions(statuses),
            "observations": observations(summary, readings),
            "source": "OBD-II/EOBD J1979", "ecu": ecu, "vehicle": label, "scan": scan,
            "statuses": statuses, "freeze_frame_00": freeze_frame, "assessment": assess(statuses, freeze_frame),
            "history": history or new_history(),
            "mil": {"on": ready.get("MIL"), "stored_count": ready.get("DTC_memorizzati"), **evidence("0101")},
            "monitors": monitor_status(ready or None, cycle),
            "scope": "Memorie emissioni standard della sola ECU indicata. I monitor hanno stati distinti dai guasti.",
            "read_only": {"cleared": False, "ecu_written": False, "adaptations_changed": False, "actuators_activated": False}}


def monitor_report(history, ecu, vehicle, protocol=None):
    readings = {}
    for key, sample in history["latest"].items():
        row = {field: sample[field] for field in ("utc", "quality", "reason", "payloads")}
        if sample["quality"] == "valido":
            value = sample["value"]
            if key == "0101":
                row["readiness"] = sample.get("readiness") or {"MIL": value["mil"], "DTC_memorizzati": value["stored_count"]}
            else:
                row["codes"] = value
        readings[key] = row
    return report(readings, ecu, vehicle, "ultime osservazioni della sessione", history, protocol)


def from_trace(raw, ecu, monitoring=False, *, identities=None):
    """Rebuild the last scan and the independent sequence of live observations."""
    if not isinstance(ecu, str) or not SOURCE.fullmatch(ecu):
        raise ValueError("Selezionare una ECU valida.")
    stream = BytesIO(raw)
    header = json.loads(stream.readline() or b"{}")
    if header.get("event") != "start":
        raise ValueError("Inizio della registrazione assente.")
    # The first 0100 reply precedes ATDPN in normal ELM initialization.
    # Decode it too: some responders support no DTC services at all.
    offset = stream.tell()
    protocol = None
    for line in stream:
        row = json.loads(line)
        if row.get("tx") == "ATDPN":
            lines = elm_lines(row)
            protocol = elm_protocol(lines)
            if protocol:
                break
    if protocol is None:
        raise ValueError("Protocollo OBD non verificabile nella registrazione.")
    stream.seek(offset)
    identified = False
    scope = "registrazione precedente"
    readings = {}
    context = {}
    series = {}
    voltage, voltage_time = None, None
    history = new_history()
    automatic = False
    supports_mil = None
    frozen_found = False
    for line in stream:
        if not line.strip():
            continue
        row = json.loads(line)
        event = row.get("event")
        if event == "poll_start":
            automatic = True
        elif event in ("poll_end", "end"):
            automatic = False
        elif event == "scan_start":
            automatic = False
            scope = "lettura parziale"
            readings = {k: v for k, v in readings.items() if k.startswith("06") and row.get("scope") == "faults"}
            frozen_found = False
        elif event == "scan_complete":
            scope = "lettura completata"
        command = row.get("tx", "")
        if command == "ATRV":
            try:
                lines = elm_lines(row)
                if len(lines) == 1 and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?V", lines[0]):
                    voltage = float(lines[0][:-1])
                    voltage_time = datetime.fromisoformat(row["utc"]).timestamp()
            except (ValueError, KeyError):
                pass
            continue
        if command == "0902" and identities is not None and protocol not in LEGACY:
            try:
                frames, _ = response_packets(elm_lines(row), protocol)
                for packets in frames.values():
                    decoded = decode_packets(9, 2, packets, protocol)
                    identities.update(decoded["records"])
            except (ValueError, KeyError):
                pass
            continue
        if command == "03" and not automatic and scope == "registrazione precedente":
            # Versions prior to scan markers also start each scan with service 03.
            readings.clear()
            frozen_found = False
        if not (command in WATCH_KEYS or command in CONTEXT_KEYS or command in {
                "0100", "0141", "0103", "0170", "0171", "0142", "0111", "0145", "014C"} or
                re.fullmatch("06[0-9A-F]{2}", command) or
                re.fullmatch("02[0-9A-F]{2}00", command)):
            continue
        mode = int(command[:2], 16)
        pid = int(command[2:4], 16) if len(command) > 2 else None
        record = {"utc": row["utc"], "quality": "indisponibile"}
        try:
            if command != read_command(mode, pid):
                continue
            frames, issues = response_packets(elm_lines(row), protocol)
            packets = frames.get(ecu, [])
            if not packets:
                raise ProtocolError(issues.get(ecu, issues.get("ELM", "Nessuna risposta da questa ECU.")))
            record["payloads"] = [packet.hex(" ").upper() for packet in packets]
            record.update(decode_packets(mode, pid, packets, protocol))
            record["quality"] = "valido"
            identified = True
        except (ValueError, KeyError) as exc:
            record["reason"] = str(exc)
        key = command[:4]
        if key == "0100" and record["quality"] == "valido":
            supports_mil = 1 in record["supports"]
        if key in CONTEXT_KEYS or key in {"0142", "0111", "0145", "014C"}:
            context[key] = record
            if record.get("signals"):
                signal = record["signals"][0]
                if not signal.get("quality") and type(signal["value"]) in (int,float):
                    series.setdefault(key[2:], []).append((datetime.fromisoformat(row["utc"]).timestamp(), signal["value"]))
            continue
        if key in ("0103", "0170", "0171"):
            context[key] = record
            continue
        if key in WATCH_KEYS and identified and (key != "0101" or supports_mil is not False):
            observe(history, key, record, context, limit=None)
        if automatic:
            continue
        if key == "0202":
            for old in [old for old in readings if old.startswith("02")]:
                del readings[old]
            frozen_found = bool(record.get("freeze_dtc"))
        if key != "0100" and (mode != 2 or key == "0202" or frozen_found):
            readings[key] = record
    if not identified:
        raise ValueError("Nessuna risposta OBD valida per la ECU indicata nella registrazione.")
    if monitoring:
        data = monitor_report(history, ecu, header.get("vehicle"), protocol)
        data["observations"] = observations(history["latest"], {**context, **readings})
    else:
        data = report(readings, ecu, header.get("vehicle"), scope, history, protocol)
    data["signal_findings"] = diagnose(ecu, series, data["monitors"], voltage, voltage_time)
    return data


def compare_scans(before, after, ecu):
    """Compare two complete, explicitly requested scans of the same declared vehicle."""
    reports = []
    profiles = []
    dates = []
    identities = set()
    for raw in (before, after):
        header = json.loads(BytesIO(raw).readline() or b"{}")
        profile = vehicle_profile(header.get("vehicle"))
        if not profile:
            raise ValueError("Il confronto richiede due registrazioni con un profilo veicolo salvato.")
        profiles.append({"make": "", "vehicle_class": "Autovettura", **profile})
        if json.loads(raw.rstrip().rsplit(b"\n", 1)[-1]).get("event") != "end":
            raise ValueError("Scegli due registrazioni concluse.")
        data = from_trace(raw, ecu, identities=identities)
        if data["scan"] != "lettura completata":
            raise ValueError("Occorre una scansione manuale completata in entrambe le registrazioni.")
        reports.append(data)
        dates.append(datetime.fromisoformat(header["utc"]))
    first, last = reports
    if len(identities) > 1:
        raise ValueError("Identificativi veicolo discordanti nelle risposte OBD.")
    if profiles[0] != profiles[1] or first["protocol"] != last["protocol"]:
        raise ValueError("Selezionare lo stesso profilo veicolo, protocollo e rispondente.")
    if dates[0] >= dates[1]:
        raise ValueError("Scegli una registrazione di riferimento precedente alla scansione aperta.")
    changes = []
    for old, new in zip(first["statuses"], last["statuses"]):
        entry = {"label": old["label"], "service": old["service"], "before": old["codes"], "after": new["codes"],
                 "before_utc": old["utc"], "after_utc": new["utc"], "comparable": False}
        if old["codes"] is not None and new["codes"] is not None:
            a, b = set(old["codes"]), set(new["codes"])
            entry.update(comparable=True, added=sorted(b-a), repeated=sorted(a & b), missing=sorted(a-b))
        changes.append(entry)
    last["comparison"] = {"before": dates[0].isoformat(), "after": dates[1].isoformat(), "ecu": ecu,
                          "mil_before": first["mil"]["on"], "mil_after": last["mil"]["on"], "changes": changes}
    return last
