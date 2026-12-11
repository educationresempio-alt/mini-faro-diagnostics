"""Importazione telemetria CSV locale, senza connessione al veicolo.

Python 3.10+; sola libreria standard. L'importazione conserva i campioni e non
attribuisce significati proprietari BMW ai nomi di segnale sconosciuti.
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import statistics
from bisect import bisect_left
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
from pathlib import PurePath
from typing import Any

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 50_000
MAX_SAMPLES = 200_000
MAX_COLUMNS = 128
MAX_SIGNALS = 256
MAX_FIELD_LENGTH = 16_384
MAX_ABS_NUMBER = 1e100  # Computational bound, not an engineering/diagnostic threshold.
PRESSURE_BASES = {"absolute", "relative", "unknown", "not_applicable"}
_TIME_NAMES = {"time", "timestamp", "time (s)", "time [s]", "time(s)", "time, s", "tempo", "tempo (s)", "tempo [s]", "elapsed", "elapsed_s", "time_s", "seconds", "secondi"}
_SIGNAL_NAMES = {"pid", "signal", "segnale", "sensor", "parametro", "parameter"}
_VALUE_NAMES = {"value", "valore"}
_UNIT_NAMES = {"unit", "units", "unità", "unita", "unit of measure", "unità di misura"}
_MISSING = {"", "n/a", "na", "null", "none", "--", "-", "not available", "non disponibile"}
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


class TelemetryError(ValueError):
    """File o mappatura non importabile senza interpretazioni ambigue."""


def _mapping(mapping: dict[str, Any] | None) -> dict[str, Any]:
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise TelemetryError("La mappatura deve essere un oggetto JSON.")
    permitted = {"format", "time_column", "time_kind", "time_unit", "delimiter", "decimal", "signals", "signal_column", "value_column", "unit_column", "signal_map"}
    unknown = set(mapping) - permitted
    if unknown:
        raise TelemetryError("Campi di mappatura sconosciuti: " + ", ".join(sorted(unknown)))
    for key in ("signals", "signal_map"):
        if key in mapping:
            if not isinstance(mapping[key], dict):
                raise TelemetryError(f"{key} deve essere un oggetto JSON.")
            for name, spec in mapping[key].items():
                if not isinstance(name, str) or not isinstance(spec, dict):
                    raise TelemetryError(f"Definizione non valida in {key}.")
                if set(spec) - {"key", "label", "unit", "pressure_basis", "ignore"}:
                    raise TelemetryError(f"Opzioni sconosciute per il segnale {name!r}.")
                for field in ("key", "label", "unit", "pressure_basis"):
                    if field in spec and not isinstance(spec[field], str):
                        raise TelemetryError(f"{field} deve essere una stringa per {name!r}.")
                if "ignore" in spec and not isinstance(spec["ignore"], bool):
                    raise TelemetryError("ignore deve essere true o false.")
                if spec.get("pressure_basis", "unknown") not in PRESSURE_BASES:
                    raise TelemetryError(f"Riferimento pressione non valido per {name!r}.")
    if mapping.get("decimal", ".") not in {".", ","}:
        raise TelemetryError("Il separatore decimale deve essere '.' oppure ','.")
    if mapping.get("delimiter") not in {None, ",", ";", "\t", "|"}:
        raise TelemetryError("Separatore CSV supportato: virgola, punto e virgola, tabulazione o pipe.")
    if mapping.get("time_kind", "auto") not in {"auto", "elapsed", "iso"}:
        raise TelemetryError("time_kind deve essere auto, elapsed o iso.")
    if mapping.get("time_unit", "s") not in {"s", "ms"}:
        raise TelemetryError("time_unit deve essere s oppure ms.")
    if mapping.get("format") not in {None, "wide", "long"}:
        raise TelemetryError("format deve essere wide oppure long.")
    return mapping


def _decode(data: bytes, max_bytes=None) -> tuple[str, str]:
    if max_bytes is None:
        max_bytes = MAX_BYTES
    if not isinstance(data, bytes):
        raise TelemetryError("Il contenuto CSV deve essere bytes.")
    if not data or len(data) > max_bytes:
        raise TelemetryError(f"CSV vuoto oppure oltre il limite di {max_bytes} byte.")
    if b"\x00" in data:
        raise TelemetryError("Il file contiene byte NUL: non è un CSV UTF-8/CP1252 supportato.")
    try:
        return data.decode("utf-8-sig"), "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252"), "cp1252"
        except UnicodeDecodeError as exc:
            raise TelemetryError("Codifica non supportata: utilizzare UTF-8 o CP1252.") from exc


def _number(text: str, decimal: str) -> float | None:
    s = text.strip()
    if s.casefold() in _MISSING:
        return None
    if decimal == ",":
        # Never interpret a point as a thousands separator.
        if "." in s and "," in s:
            raise ValueError("Separatore decimale ambiguo")
        s = s.replace(",", ".")
    elif "," in s:
        raise ValueError("Virgola decimale non configurata")
    if not _NUMBER.fullmatch(s):
        raise ValueError("Valore non numerico")
    value = float(s)
    if not math.isfinite(value) or abs(value) > MAX_ABS_NUMBER:
        raise ValueError("Valore non finito o oltre il limite numerico")
    return value


def _time_value(text: str, decimal: str, required_kind: str) -> tuple[str, float, str | None]:
    s = text.strip()
    if required_kind in {"auto", "elapsed"}:
        try:
            v = _number(s, decimal)
            if v is not None:
                return "elapsed", v, None
        except ValueError:
            pass
        if required_kind == "elapsed":
            raise ValueError("Tempo trascorso non numerico")
    # ISO datetime only. Calendar-only and ambiguous d/m/y are rejected.
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", s):
        raise ValueError("Timestamp non ISO con ora")
    dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    if dt.tzinfo is None:
        # Arithmetic with a naive fixed origin avoids machine timezone assumptions.
        stamp = (dt - datetime(1970, 1, 1)).total_seconds()
        awareness = "naive"
    else:
        stamp = dt.timestamp()
        awareness = "aware"
    return "iso", stamp, awareness


def _label_unit(header: str) -> tuple[str, str]:
    match = re.match(r"^(.*?)\s*\[([^\[\]]+)\]\s*$", header)
    if match:
        return match.group(1).strip() or header, match.group(2).strip()
    return header, ""


def _normalization(unit: str, basis: str) -> tuple[str, str, float, float]:
    """Return canonical unit, pressure basis, multiplication and additive offset."""
    unit = unit.strip()
    compact = unit.casefold().replace(" ", "").replace("°", "deg")
    explicit = {
        "kpa(a)": ("kpa", "absolute"), "kpaabs": ("kpa", "absolute"),
        "kpa(g)": ("kpa", "relative"), "kpagauge": ("kpa", "relative"),
        "bar(a)": ("bar", "absolute"), "bara": ("bar", "absolute"),
        "bar(g)": ("bar", "relative"), "barg": ("bar", "relative"),
        "psi(a)": ("psi", "absolute"), "psia": ("psi", "absolute"),
        "psi(g)": ("psi", "relative"), "psig": ("psi", "relative"),
    }
    if compact in explicit:
        compact, labelled_basis = explicit[compact]
        if basis not in {"unknown", labelled_basis}:
            raise TelemetryError("La mappatura contraddice il riferimento assoluto/relativo indicato nell'unità.")
        basis = labelled_basis
    pressures = {"pa": 0.001, "kpa": 1.0, "hpa": 0.1, "mbar": 0.1, "bar": 100.0, "psi": 6.894757293168}
    if compact in pressures:
        if basis == "not_applicable":
            raise TelemetryError("Un segnale di pressione non può avere pressure_basis=not_applicable.")
        return "kPa", basis, pressures[compact], 0.0
    if compact in {"c", "degc", "celsius"}:
        return "°C", "not_applicable", 1.0, 0.0
    if compact in {"f", "degf", "fahrenheit"}:
        return "°C", "not_applicable", 5.0 / 9.0, -160.0 / 9.0
    if compact in {"rpm", "giri/min", "min-1", "1/min"}:
        return "rpm", "not_applicable", 1.0, 0.0
    if compact in {"%", "percent", "percento"}:
        return "%", "not_applicable", 1.0, 0.0
    if compact in {"v", "volt"}:
        return "V", "not_applicable", 1.0, 0.0
    if compact == "mv":
        return "V", "not_applicable", 0.001, 0.0
    if compact in {"g/s", "g/sec"}:
        return "g/s", "not_applicable", 1.0, 0.0
    if compact in {"kg/h", "kg/hr"}:
        return "g/s", "not_applicable", 1.0 / 3.6, 0.0
    if compact == "km/h":
        return "km/h", "not_applicable", 1.0, 0.0
    if compact in {"mph", "mi/h"}:
        return "km/h", "not_applicable", 1.609344, 0.0
    return unit, basis if basis != "not_applicable" else "not_applicable", 1.0, 0.0


def _first_column(headers: list[str], names: set[str]) -> str | None:
    choices = [h for h in headers if h.strip().casefold() in names]
    return choices[0] if len(choices) == 1 else None


def parse_csv(data: bytes, filename: str = "session.csv", mapping: dict[str, Any] | None = None,
              source_kind: str = "imported", *, max_bytes=None) -> dict[str, Any]:
    """Parse wide or explicit long CSV without modifying its source.

    ``mapping`` may provide ``time_column``, ``time_kind``, ``time_unit``,
    ``delimiter``, ``decimal`` and format-specific column/signal descriptions.
    Only ``source_kind='demo'`` marks synthetic data. Imported data are never
    described as acquired from a vehicle by this application.
    """
    if source_kind not in {"imported", "demo"}:
        raise TelemetryError("source_kind deve essere imported oppure demo.")
    mapping_was_supplied = mapping is not None
    # Own a snapshot: later caller edits cannot change import interpretation.
    mapping = deepcopy(_mapping(mapping))
    text, encoding = _decode(data, max_bytes)
    delimiter = mapping.get("delimiter")
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:65_536], delimiters=",;\t|").delimiter
        except csv.Error as exc:
            raise TelemetryError("Separatore CSV non determinabile: specificare delimiter nella mappatura.") from exc
    decimal = mapping.get("decimal", ".")
    try:
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        headers = [x.strip() for x in next(rows)]
    except (csv.Error, StopIteration) as exc:
        raise TelemetryError("Intestazione CSV assente o non valida.") from exc
    if not 2 <= len(headers) <= MAX_COLUMNS or not all(headers):
        raise TelemetryError("Sono richieste da 2 a 128 colonne con intestazioni non vuote.")
    if len(set(headers)) != len(headers):
        raise TelemetryError("Intestazioni duplicate: rinominare le colonne o correggere l'esportazione.")
    if any(len(x) > MAX_FIELD_LENGTH for x in headers):
        raise TelemetryError("Intestazione oltre il limite consentito.")
    time_column = mapping.get("time_column") or _first_column(headers, _TIME_NAMES)
    if time_column not in headers:
        raise TelemetryError("Colonna tempo non identificata: impostare time_column.")
    signal_col = mapping.get("signal_column") or _first_column(headers, _SIGNAL_NAMES)
    value_col = mapping.get("value_column") or _first_column(headers, _VALUE_NAMES)
    unit_col = mapping.get("unit_column") or _first_column(headers, _UNIT_NAMES)
    format_name = mapping.get("format") or ("long" if signal_col and value_col else "wide")
    if format_name == "long" and (signal_col not in headers or value_col not in headers):
        raise TelemetryError("Il formato long richiede signal_column e value_column validi.")
    if "unit_column" in mapping and unit_col not in headers:
        raise TelemetryError("unit_column non presente nel CSV.")
    if format_name == "wide" and (set(mapping.get("signals", {})) - set(headers)):
        raise TelemetryError("La mappatura contiene colonne assenti nel CSV.")
    signal_specs = mapping.get("signals", {}) if format_name == "wide" else mapping.get("signal_map", {})
    quality = {
        "rows_total": 0, "rows_bad_width": 0, "rows_invalid_time": 0,
        "missing_values": 0, "invalid_values": 0, "blank_rows": 0,
        "duplicate_samples": 0, "duplicate_signal_times": 0,
        "out_of_order_rows": 0, "ignored_values": 0,
    }
    samples: list[dict[str, Any]] = []
    declared: dict[str, dict[str, Any]] = {}
    variant_keys: dict[tuple[str, str, str], str] = {}
    split_names: set[str] = set()
    expected_kind = mapping.get("time_kind", "auto")
    time_kind: str | None = None
    awareness: str | None = None
    time_origin: float | None = None
    origin_label: str | None = None
    last_time: float | None = None
    seen_samples: set[tuple[Any, ...]] = set()
    seen_signal_times: set[tuple[Any, ...]] = set()

    def descriptor(raw_name: str, csv_unit: str = "") -> tuple[dict[str, Any], float, float] | None:
        spec = signal_specs.get(raw_name, {})
        if spec.get("ignore"):
            return None
        default_label, header_unit = _label_unit(raw_name)
        key = spec.get("key", raw_name).strip()
        if not key:
            raise TelemetryError("La chiave del segnale non può essere vuota.")
        raw_unit = csv_unit or header_unit
        interpreted_unit = spec.get("unit", raw_unit)
        unit, basis, factor, offset = _normalization(interpreted_unit, spec.get("pressure_basis", "unknown"))
        identity = (key, unit, basis)
        resolved_key = variant_keys.get(identity)
        if resolved_key is None:
            resolved_key = key
            if resolved_key in declared:
                split_names.add(key)
                resolved_key = f"{key} [{unit or 'unit unknown'}|{basis}]"
                number = 2
                while resolved_key in declared:
                    resolved_key = f"{key} [{unit or 'unit unknown'}|{basis}] #{number}"
                    number += 1
            variant_keys[identity] = resolved_key
        rec = {"key": resolved_key, "label": spec.get("label", default_label), "unit": unit,
               "pressure_basis": basis, "raw_unit": raw_unit,
               "interpreted_unit": interpreted_unit, "original_signal": raw_name}
        if resolved_key not in declared:
            if len(declared) >= MAX_SIGNALS:
                raise TelemetryError(f"CSV oltre il limite di {MAX_SIGNALS} segnali distinti, incluse varianti di unità/riferimento. Ridurre i segnali o suddividere l'esportazione.")
            declared[resolved_key] = rec.copy()
        return rec, factor, offset

    if format_name == "wide":
        for h in headers:
            if h != time_column:
                descriptor(h)
    else:
        for h, spec in signal_specs.items():
            if "unit" in spec:
                descriptor(h)
    try:
        for row in rows:
            if not row or all(not cell.strip() for cell in row):
                quality["blank_rows"] += 1
                continue
            quality["rows_total"] += 1
            if quality["rows_total"] > MAX_ROWS:
                raise TelemetryError(f"CSV oltre il limite di {MAX_ROWS} righe.")
            if len(row) != len(headers):
                quality["rows_bad_width"] += 1
                continue
            if any(len(cell) > MAX_FIELD_LENGTH for cell in row):
                raise TelemetryError("Campo CSV oltre il limite di 16 KiB.")
            cells = dict(zip(headers, row))
            raw_time = cells[time_column]
            try:
                kind, timestamp, aware = _time_value(raw_time, decimal, expected_kind)
                if time_kind is not None and kind != time_kind:
                    raise ValueError("Tempo misto")
                if time_kind == "iso" and aware != awareness:
                    raise ValueError("Timestamp con e senza fuso mescolati")
                if kind == "elapsed" and mapping.get("time_unit", "s") == "ms":
                    timestamp /= 1000.0
                if time_kind is None:
                    time_kind, awareness = kind, aware
                    time_origin, origin_label = timestamp, raw_time.strip()
                t = timestamp - float(time_origin) if kind == "iso" else timestamp
                if not math.isfinite(t):
                    raise ValueError("Tempo non finito")
            except (ValueError, OverflowError):
                quality["rows_invalid_time"] += 1
                continue
            if last_time is not None and t < last_time:
                quality["out_of_order_rows"] += 1
            last_time = t
            if format_name == "wide":
                values = [(h, cells[h], "") for h in headers if h != time_column]
            else:
                raw_signal = cells[str(signal_col)].strip()
                if not raw_signal:
                    quality["invalid_values"] += 1
                    continue
                values = [(raw_signal, cells[str(value_col)], cells[str(unit_col)] if unit_col else "")]
            for name, raw_value, csv_unit in values:
                item = descriptor(name, csv_unit)
                if item is None:
                    quality["ignored_values"] += 1
                    continue
                rec, factor, offset = item
                try:
                    value = _number(raw_value, decimal)
                except ValueError:
                    quality["invalid_values"] += 1
                    continue
                if value is None:
                    quality["missing_values"] += 1
                    continue
                normalized = value * factor + offset
                if not math.isfinite(normalized) or abs(normalized) > MAX_ABS_NUMBER:
                    quality["invalid_values"] += 1
                    continue
                sample = {
                    "time_s": t, "signal": rec["key"], "value": normalized,
                    "unit": rec["unit"], "pressure_basis": rec["pressure_basis"],
                    "row": rows.line_num, "raw_time": raw_time,
                    "raw_value": raw_value, "raw_unit": rec["raw_unit"],
                    "interpreted_unit": rec["interpreted_unit"],
                    "original_signal": name,
                }
                identity = (sample["signal"], t, sample["unit"], sample["pressure_basis"])
                if identity in seen_signal_times:
                    quality["duplicate_signal_times"] += 1
                seen_signal_times.add(identity)
                exact = identity + (normalized,)
                if exact in seen_samples:
                    quality["duplicate_samples"] += 1
                seen_samples.add(exact)
                samples.append(sample)
                if len(samples) > MAX_SAMPLES:
                    raise TelemetryError(f"CSV oltre il limite di {MAX_SAMPLES} campioni.")
    except csv.Error as exc:
        raise TelemetryError(f"CSV malformato alla riga {rows.line_num}: {exc}") from exc
    if not samples:
        raise TelemetryError("Nessun campione numerico valido. Verificare separatori, tempi e mappatura.")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sample in samples:
        grouped[sample["signal"]].append(sample)
    signals: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    for key, desc in declared.items():
        series = grouped.get(key, [])
        variants = {(s["unit"], s["pressure_basis"]) for s in series}
        mixed = len(variants) > 1
        unit, basis = next(iter(variants)) if len(variants) == 1 else (desc["unit"], desc["pressure_basis"])
        meta = {"key": key, "label": desc["label"], "unit": "mixed" if mixed else unit,
                "pressure_basis": "mixed" if mixed else basis, "sample_count": len(series),
                "status": "ambiguous" if mixed else "available" if series else "missing",
                "unit_variants": [{"unit": u, "pressure_basis": b} for u, b in sorted(variants)]}
        signals.append(meta)
        values = [s["value"] for s in series]
        times = sorted({s["time_s"] for s in series})
        intervals = [b - a for a, b in zip(times, times[1:])]
        median_interval = statistics.median(intervals) if intervals else None
        irregular = bool(intervals and max(intervals) - min(intervals) > max(1e-9, abs(float(median_interval)) * 0.01))
        summary[key] = {
            "count": len(values), "unit": meta["unit"], "pressure_basis": meta["pressure_basis"],
            "status": meta["status"],
            "min": min(values) if values and not mixed else None,
            "max": max(values) if values and not mixed else None,
            "mean": statistics.fmean(values) if values and not mixed else None,
            "median": statistics.median(values) if values and not mixed else None,
            "first_time_s": times[0] if times else None, "last_time_s": times[-1] if times else None,
            "duration_s": times[-1] - times[0] if len(times) > 1 else 0.0 if times else None,
            "interval_median_s": median_interval, "irregular_sampling": irregular,
        }
    warnings: list[str] = []
    messages = {
        "rows_bad_width": "righe ignorate perché il numero di celle non corrisponde all'intestazione",
        "rows_invalid_time": "righe ignorate per tempi non validi, misti o con fuso incoerente",
        "missing_values": "valori mancanti: non sostituiti con zero",
        "invalid_values": "valori non numerici/non finiti ignorati",
        "duplicate_samples": "campioni identici duplicati conservati",
        "duplicate_signal_times": "timestamp ripetuti per lo stesso segnale conservati",
        "out_of_order_rows": "righe fuori ordine temporale conservate",
    }
    for key, explanation in messages.items():
        if quality[key]:
            warnings.append(f"{quality[key]} {explanation}.")
    no_units = [s["key"] for s in signals if not s["unit"]]
    unknown_pressure = [s["key"] for s in signals if s["unit"] == "kPa" and s["pressure_basis"] == "unknown"]
    if no_units:
        warnings.append("Unità non specificata per: " + ", ".join(no_units) + ".")
    if unknown_pressure:
        warnings.append("Riferimento pressione assoluta/relativa da specificare per: " + ", ".join(unknown_pressure) + ".")
    if split_names:
        warnings.append("Stesso nome con unità o riferimenti incompatibili: segnali separati per " + ", ".join(sorted(split_names)) + ".")
    if any(s["status"] == "ambiguous" for s in signals):
        warnings.append("Segnali con unità o riferimenti incompatibili: statistiche aggregate disabilitate.")
    if any(s["irregular_sampling"] for s in summary.values()):
        warnings.append("Campionamento non uniforme: nessuna interpolazione applicata.")
    if any(s["status"] == "missing" for s in signals):
        warnings.append("Uno o più segnali dichiarati non contengono campioni validi.")
    if source_kind == "demo":
        warnings.insert(0, "DATI SINTETICI DEMO: non provengono dalla MINI e non dimostrano un guasto.")
    quality.update({"samples_total": len(samples), "signals_total": len(signals),
                    "signals_missing": sum(s["status"] == "missing" for s in signals),
                    "signals_ambiguous": sum(s["status"] == "ambiguous" for s in signals)})
    return {
        "schema_version": 1,
        "source": {"filename": PurePath(str(filename).replace("\\", "/")).name,
                   "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                   "kind": source_kind, "encoding": encoding, "delimiter": delimiter,
                   "decimal": decimal, "format": format_name, "time_kind": time_kind,
                   "time_origin": origin_label if time_kind == "iso" else None,
                   "timezone_awareness": awareness, "time_unit_original": mapping.get("time_unit", "s")},
        "import_config": {
            "schema_version": 1,
            "mapping_was_supplied": mapping_was_supplied,
            "explicit_mapping": deepcopy(mapping),
            "columns": {
                "headers": list(headers), "time": time_column,
                "signal": signal_col if format_name == "long" else None,
                "value": value_col if format_name == "long" else None,
                "unit": unit_col if format_name == "long" else None,
            },
            "resolved": {
                "format": format_name, "delimiter": delimiter, "decimal": decimal,
                "time_kind_requested": expected_kind, "time_kind_detected": time_kind,
                "time_unit": mapping.get("time_unit", "s"),
            },
        },
        "samples": samples, "signals": signals, "quality": quality,
        "warnings": warnings, "summary": summary,
        "interpretation": "Statistiche descrittive. Nessun esito diagnostico automatico.",
    }


def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def normalized_csv(session: dict[str, Any]) -> str:
    """Export long-format canonical samples with explicit provenance and safe text."""
    target = io.StringIO(newline="")
    writer = csv.writer(target, lineterminator="\n")
    fields = ["time_s", "signal", "value", "unit", "pressure_basis", "row", "raw_time", "raw_value", "raw_unit", "interpreted_unit", "original_signal"]
    writer.writerow(["source_kind", "source_sha256"] + fields)
    source = session.get("source", {})
    for sample in session.get("samples", []):
        row = [source.get("kind", "unknown"), source.get("sha256", "")] + [sample.get(f, "") for f in fields]
        writer.writerow([_safe_cell(cell) for cell in row])
    return target.getvalue()


def _eligible(meta: dict[str, Any]) -> bool:
    if meta.get("status") != "available" or not meta.get("unit") or meta.get("unit") == "mixed":
        return False
    if meta.get("unit") == "kPa" and meta.get("pressure_basis") not in {"absolute", "relative"}:
        return False
    return True


def pair_signals(session: dict[str, Any], requested: str, actual: str,
                 tolerance_s: float = 0.25) -> dict[str, Any]:
    """Nearest one-to-one chronological pairing; descriptive, never diagnosis.

    Pairing uses actual sample timestamps within the chosen tolerance, and never
    interpolation/forward filling. Caller selects signal semantics explicitly.
    """
    if not isinstance(tolerance_s, (int, float)) or not math.isfinite(tolerance_s) or tolerance_s < 0:
        raise TelemetryError("tolerance_s deve essere un numero finito non negativo.")
    metadata = {s["key"]: s for s in session["signals"]}
    if requested == actual:
        raise TelemetryError("Selezionare due segnali distinti.")
    if requested not in metadata or actual not in metadata:
        raise TelemetryError("Uno dei segnali richiesti non è disponibile.")
    r_meta, a_meta = metadata[requested], metadata[actual]
    if not _eligible(r_meta) or not _eligible(a_meta):
        raise TelemetryError("Confronto non possibile: segnale mancante, unità o riferimento pressione non verificati.")
    if (r_meta["unit"], r_meta["pressure_basis"]) != (a_meta["unit"], a_meta["pressure_basis"]):
        raise TelemetryError("Unità o riferimento pressione incompatibili: assoluta e relativa non sono confrontabili direttamente.")
    req = sorted((s for s in session["samples"] if s["signal"] == requested), key=lambda x: x["time_s"])
    act = sorted((s for s in session["samples"] if s["signal"] == actual), key=lambda x: x["time_s"])
    act_times = [s["time_s"] for s in act]
    # Two deletion-only successor sets: ordinary indices and reversed indices.
    # This avoids scanning every sample in large windows/duplicate timestamps.
    n = len(act)
    successor = list(range(n + 1))
    predecessor_reversed = list(range(n + 1))

    def find(parent: list[int], i: int) -> int:
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != i:
            following = parent[i]
            parent[i] = root
            i = following
        return root

    pairs = []
    for r in req:
        t = r["time_s"]
        split = bisect_left(act_times, t)
        right = find(successor, split)
        reverse_left = find(predecessor_reversed, n - split)
        candidates = []
        if right < n:
            candidates.append(right)
        if reverse_left < n:
            left_index = n - 1 - reverse_left
            # If several samples share the closest earlier time, retain stable
            # source-order tie breaking: the first still-unused one wins.
            same_time_start = bisect_left(act_times, act_times[left_index])
            candidates.append(find(successor, same_time_start))
        candidates = [i for i in candidates if abs(act_times[i] - t) <= tolerance_s]
        if not candidates:
            continue
        index = min(candidates, key=lambda i: (abs(act_times[i] - t), act_times[i], i))
        successor[index] = find(successor, index + 1)
        reverse_index = n - 1 - index
        predecessor_reversed[reverse_index] = find(predecessor_reversed, reverse_index + 1)
        a = act[index]
        pairs.append({"time_requested_s": t, "time_actual_s": a["time_s"],
                      "delta_time_s": a["time_s"] - t, "requested_value": r["value"],
                      "actual_value": a["value"], "delta_value": a["value"] - r["value"]})
    differences = [p["delta_value"] for p in pairs]
    # hypot avoids intermediate overflow when squaring a large but finite difference.
    rmse = math.hypot(*differences) / math.sqrt(len(differences)) if differences else None
    return {"requested": requested, "actual": actual, "unit": r_meta["unit"],
            "pressure_basis": r_meta["pressure_basis"], "tolerance_s": tolerance_s,
            "method": "nearest_one_to_one_greedy", "pairs": pairs,
            "matched_count": len(pairs), "unmatched_requested": len(req) - len(pairs),
            "unmatched_actual": len(act) - len(pairs),
            "mean_delta": statistics.fmean(differences) if differences else None,
            "rmse_delta": rmse, "diagnostic_conclusion": None,
            "note": "Scostamento descrittivo; condizioni operative e semantica dei segnali da verificare."}


def compare_sessions(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Summaries only; no assertion that sessions have equivalent operating loads."""
    meta_a = {s["key"]: s for s in a["signals"]}
    meta_b = {s["key"]: s for s in b["signals"]}
    common = sorted(meta_a.keys() & meta_b.keys())
    records = []
    for key in common:
        x, y = meta_a[key], meta_b[key]
        comparable = _eligible(x) and _eligible(y) and (x["unit"], x["pressure_basis"]) == (y["unit"], y["pressure_basis"])
        sa, sb = a["summary"][key], b["summary"][key]
        records.append({"signal": key, "comparable_units": comparable,
                        "unit": x["unit"] if comparable else None,
                        "mean_a": sa["mean"] if comparable else None,
                        "mean_b": sb["mean"] if comparable else None,
                        "mean_delta": sb["mean"] - sa["mean"] if comparable else None,
                        "count_a": sa["count"], "count_b": sb["count"]})
    kind_a = a["source"].get("kind", "unknown")
    kind_b = b["source"].get("kind", "unknown")
    mixed_demo_imported = {kind_a, kind_b} == {"demo", "imported"}
    warnings = []
    if mixed_demo_imported:
        warnings.append("CONFRONTO DEMO/IMPORTATO: i dati DEMO sono sintetici; questo confronto non rappresenta una verifica prima/dopo della MINI.")
    elif "demo" in {kind_a, kind_b}:
        warnings.append("DATI DEMO: il confronto include dati sintetici e non dimostra lo stato o la riparazione della MINI.")
    note = "Statistiche di sessione: nessuna equivalenza di regime/carico o conclusione di riparazione verificata."
    if warnings:
        note = " ".join(warnings) + " " + note
    return {"source_a": a["source"]["filename"], "source_b": b["source"]["filename"],
            "source_kind_a": kind_a, "source_kind_b": kind_b,
            "mixed_demo_imported": mixed_demo_imported, "warnings": warnings,
            "signals": records, "only_a": sorted(meta_a.keys() - meta_b.keys()),
            "only_b": sorted(meta_b.keys() - meta_a.keys()), "note": note}
