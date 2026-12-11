"""Adapt known external CSV layouts while preserving the original in SessionStore."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from .telemetry import MAX_ROWS, MAX_SAMPLES, TelemetryError, _decode, _mapping, parse_csv

MAX_EXTERNAL = 32 * 1024 * 1024
EXPORTERS = {"bimmerlink", "car-scanner"}
FOCUS = ("engine speed", "air mass flow", "target air mass", "mass air", "intake manifold pressure",
         "boost pressure", "charge pressure", "ambient pressure", "coolant temperature",
         "throttle valve", "exhaust gas recirculation", "egr", "rail pressure")
UNITS = re.compile(r"\s*\((rpm|1/min|g/s|kg/h|kPa|hPa|mbar|bar(?: abs)?|psi|°C|°F|%|V|km/h|mg/stroke)\)$", re.I)


def parse_external(raw, filename, vendor, mapping=None):
    if vendor not in EXPORTERS:
        raise TelemetryError("Formato CSV esterno sconosciuto.")
    if not raw or len(raw) > MAX_EXTERNAL:
        raise TelemetryError("Il limite per esportazioni esterne è 32 MiB.")
    mapping = _mapping(mapping)
    text, encoding = _decode(raw, max_bytes=MAX_EXTERNAL)
    if vendor == "car-scanner":
        return car_scanner(raw, text, filename, encoding, mapping)
    return bimmerlink(raw, text, filename, encoding, mapping)


def car_scanner(raw, text, filename, encoding, mapping):
    for delimiter in (",", ";", "\t"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        try:
            for _ in range(12):
                position = reader.line_num
                header = {name.strip().casefold(): name.strip() for name in next(reader)}
                if {"seconds", "pid", "value", "units"} <= header.keys():
                    config = {"delimiter": delimiter, "format": "long", "time_column": header["seconds"],
                              "time_kind": "elapsed", "signal_column": header["pid"],
                              "value_column": header["value"], "unit_column": header["units"], **(mapping or {})}
                    content = "".join(text.splitlines(keepends=True)[position:]) if position else text
                    return original_source(parse_csv(content.encode(), filename, config, max_bytes=MAX_EXTERNAL), raw, encoding, "car-scanner")
        except (StopIteration, csv.Error):
            continue
    if mapping:
        return original_source(parse_csv(raw, filename, mapping, max_bytes=MAX_EXTERNAL), raw, encoding, "car-scanner")
    raise TelemetryError("Intestazione Car Scanner non riconosciuta. Indicare il mapping delle colonne.")


def bimmerlink(raw, text, filename, encoding, mapping):
    config = dict(mapping or {})
    time_header = config.get("time_column", "Time")
    for delimiter in (config["delimiter"],) if "delimiter" in config else (",", ";", "\t"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        try:
            headers = [re.sub(r"\s+", " ", h).strip() for h in next(reader)]
        except (csv.Error, StopIteration):
            continue
        if headers and headers[0].casefold() == time_header.casefold() and len(headers) > 1:
            break
    else:
        raise TelemetryError("Tempo BimmerLink non riconosciuto. Indicare time_column nel mapping.")
    if len(headers) > 2048:
        raise TelemetryError("Esportazione BimmerLink oltre 2.048 colonne.")
    seen = set()
    for i, label in enumerate(headers):
        while label in seen:
            label += f" [colonna {i+1}]"
        headers[i] = label
        seen.add(label)
    custom = config.get("signals", {})
    unknown = set(custom) - set(headers[1:])
    if unknown:
        raise TelemetryError("Il mapping BimmerLink cita colonne non presenti.")
    if custom:
        indices = [i for i, name in enumerate(headers) if i and name in custom and not custom[name].get("ignore")]
    else:
        matches = [(next((priority for priority, term in enumerate(FOCUS) if term in label.casefold()), len(FOCUS)), i)
                   for i, label in enumerate(headers) if i and label]
        focused = sorted((priority, len(headers[i]), i) for priority, i in matches if priority < len(FOCUS))
        preferred = dict()
        for priority, _, i in focused:
            preferred.setdefault(priority, i)
        indices = list(preferred.values()) + [i for _, _, i in focused if i not in preferred.values()]
        indices = indices[:12] or [i for _, i in matches[:12]]
    if not indices or len(indices) > 32:
        raise TelemetryError("Selezionare da 1 a 32 colonne BimmerLink con il mapping.")
    specs = {}
    for i in indices:
        unit = UNITS.search(headers[i])
        specs[headers[i]] = ({"unit": unit[1], "label": headers[i][:unit.start()].strip()} if unit else {})
        specs[headers[i]].update(custom.get(headers[i], {}))
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter)
    writer.writerow([headers[i] for i in [0, *indices]])
    for row_number, row in enumerate(reader, 1):
        if row_number > min(MAX_ROWS, MAX_SAMPLES // len(indices)):
            raise TelemetryError("Troppi campioni BimmerLink. Selezionare meno colonne o una registrazione più breve.")
        if not row:
            writer.writerow([])
        elif len(row) != len(headers):
            raise TelemetryError(f"Riga BimmerLink {row_number+1} con numero di colonne errato.")
        else:
            writer.writerow([row[i] for i in [0, *indices]])
    config.update(format="wide", delimiter=delimiter, time_column=headers[0], signals=specs)
    result = parse_csv(out.getvalue().encode(), filename, config, max_bytes=MAX_EXTERNAL)
    result["source"]["projected_columns"] = [headers[i] for i in indices]
    result["source"]["original_columns_count"] = len(headers)
    if len(indices) != len(headers)-1:
        result["warnings"].append("Grafici su una selezione di colonne. Il CSV originale resta esportabile integralmente.")
    return original_source(result, raw, encoding, "bimmerlink")


def original_source(result, raw, encoding, vendor):
    result["source"].update(size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                            encoding=encoding, exporter=vendor)
    return result
