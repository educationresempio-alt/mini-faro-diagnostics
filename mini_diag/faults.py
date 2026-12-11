"""Read-only J1979 fault report from one responder, live or replayed from CAN."""
from datetime import datetime, timezone
from io import BytesIO
import json
import re

from .elm import can_payloads, read_command
from .live_pids import decode, monitor_status
from .obd_readonly import ProtocolError
from .trace_analysis import SOURCE, elm_lines


SERVICES = {"03": "Memorizzati", "07": "Pendenti", "0A": "Permanenti"}
VIN_SHAPE = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.I)


def report(readings, ecu, vehicle=None, scan="registrata"):
    def evidence(key):
        sample = readings.get(key, {})
        return {"utc": sample.get("utc"), "quality": sample.get("quality", "non letto"),
                "reason": sample.get("reason"), "raw_response_hex": sample.get("payloads")}

    statuses = []
    for key, label in SERVICES.items():
        item = evidence(key)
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
        for key in ("model", "series_or_engine"):
            label[key] = VIN_SHAPE.sub("[omesso]", label[key] or "")
    return {"schema": "mini-faro.dtc.v1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "OBD-II/EOBD J1979", "ecu": ecu, "vehicle": label, "scan": scan,
            "statuses": statuses, "freeze_frame_00": {**freeze, "dtcs": freeze_codes, "fields": fields},
            "mil": {"on": ready.get("MIL"), "stored_count": ready.get("DTC_memorizzati"), **evidence("0101")},
            "monitors": monitor_status(ready or None, cycle),
            "scope": "Memorie emissioni standard della sola ECU indicata. I monitor hanno stati distinti dai guasti.",
            "read_only": {"cleared": False, "ecu_written": False, "adaptations_changed": False, "actuators_activated": False}}


def from_trace(raw, ecu):
    """Replay only the most recent DTC scan, including missing and invalid replies."""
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
            if len(lines) == 1 and re.fullmatch("A?[6789]", lines[0]):
                protocol = lines[0][-1]
                break
    if protocol is None:
        raise ValueError("Protocollo CAN non verificabile nella registrazione.")
    stream.seek(offset)
    identified = False
    scope = "registrazione precedente"
    readings = {}
    frozen_found = False
    for line in stream:
        if not line.strip():
            continue
        row = json.loads(line)
        event = row.get("event")
        if event == "scan_start":
            scope = "lettura parziale"
            readings.clear()
            frozen_found = False
        elif event == "scan_complete":
            scope = "lettura completata"
        command = row.get("tx", "")
        if command == "03":
            # Versions prior to scan markers also start each scan with service 03.
            readings.clear()
            frozen_found = False
        if not (command in SERVICES or command in {"0100", "0101", "0141"} or
                re.fullmatch("02[0-9A-F]{2}00", command)):
            continue
        mode = int(command[:2], 16)
        pid = int(command[2:4], 16) if len(command) > 2 else None
        if command != read_command(mode, pid):
            continue
        record = {"utc": row["utc"], "quality": "indisponibile"}
        try:
            frames, issues = can_payloads(elm_lines(row), protocol)
            packets = frames.get(ecu, [])
            while len(packets) > 1 and packets[0] == bytes((0x7F, mode, 0x78)):
                packets = packets[1:]
            if not packets:
                raise ProtocolError(issues.get(ecu, issues.get("ELM", "Nessuna risposta da questa ECU.")))
            if len(packets) != 1:
                raise ProtocolError("Risposta duplicata o ambigua.")
            record["payloads"] = [packets[0].hex(" ").upper()]
            record.update(decode(mode, pid, packets[0]))
            record["quality"] = "valido"
            identified = True
        except (ValueError, KeyError) as exc:
            record["reason"] = str(exc)
        key = command[:4]
        if key == "0202":
            for old in [old for old in readings if old.startswith("02")]:
                del readings[old]
            frozen_found = bool(record.get("freeze_dtc"))
        if key != "0100" and (mode != 2 or key == "0202" or frozen_found):
            readings[key] = record
    if not identified:
        raise ValueError("Nessuna risposta CAN valida per la ECU indicata nella registrazione.")
    return report(readings, ecu, header.get("vehicle"), scope)
