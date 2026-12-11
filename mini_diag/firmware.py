"""Read-only forensic audit of the six supplied firmware images.

This module never connects to a vehicle and never writes a firmware image.
It checks file hashes, not ECU programming checksums. No calibration definition
or emission-system patch is inferred or generated from byte differences.

Public API:
    audit(root: Path) -> dict
    write_reports(root: Path, output_dir: Path | None = None) -> dict[str, str]
    compare_bytes(before: bytes, after: bytes, block_size: int = 65536) -> dict
Python 3.10+, standard library only.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import itertools
import json
import math
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

BLOCK_SIZE = 65_536
EXPECTED_IDS = (
    "OBD_VR", "OBD_STAGE1", "OBD_DPF_EGR",
    "BENCH_NR", "BENCH_STAGE1", "BENCH_DPF_EGR",
)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
LIMITATIONS = [
    "Il nome di un file descrive una provenienza dichiarata, non certificata.",
    "Le stringhe interne sono evidenze testuali; non identificano da sole l'hardware installato.",
    "La trasformazione binaria non identifica mappe, funzioni, unita o causa dei guasti.",
    "La corrispondenza SHA-256 verifica integrita delle copie rispetto al manifest, non originalita OEM.",
    "Checksum ECU, firma, completezza del backup e compatibilita di programmazione non verificati.",
    "Software realmente installato, DTC, freeze frame e dati live non disponibili in questi file.",
    "Nessuna direzione cronologica di modifica e dimostrata dal solo confronto.",
]


class FirmwareAuditError(ValueError):
    """Evidence cannot be verified or an output path is not permitted."""


def _identifiers(root: Path):
    source = root / "pilot" / "identifiers.json"
    if source.resolve() != source:
        raise FirmwareAuditError("Percorso dell’elenco identificativi non ammesso.")
    if not source.exists():
        return ()
    if not source.is_file() or source.stat().st_size > 8192:
        raise FirmwareAuditError("Elenco identificativi non valido.")
    values = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(values, list) or len(values) > 32 or any(
        not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_./ -]{1,80}", v) for v in values
    ):
        raise FirmwareAuditError("Stringhe di ricerca non valide.")
    return tuple(dict.fromkeys(values))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _entropy(data: bytes) -> float:
    if not data:
        return 0.0
    size = len(data)
    value = -sum((n / size) * math.log2(n / size) for n in Counter(data).values())
    return round(max(value, 0.0), 8)


def _delta(a: bytes, b: bytes) -> dict[int, tuple[int, int]]:
    """Internal comparison only. Never exported as a patch or write payload."""
    if len(a) != len(b):
        raise FirmwareAuditError("Dimensioni differenti: confronto allineato rifiutato.")
    return {i: (x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y}


def compare_bytes(before: bytes, after: bytes, block_size: int = BLOCK_SIZE) -> dict[str, Any]:
    """Aggregate differences; unequal lengths fail rather than truncating zip().

    Block coordinates are offsets within the supplied file, not ECU addresses.
    No individual replacement-byte values or patch offsets are returned.
    """
    if not isinstance(block_size, int) or isinstance(block_size, bool) or block_size < 4096:
        raise FirmwareAuditError("La dimensione di blocco deve essere un intero >= 4096.")
    delta = _delta(before, after)
    locations = list(delta)
    runs = 0
    max_run = 0
    current_run = 0
    previous = -2
    counts: Counter[int] = Counter()
    pages_4k: set[int] = set()
    for location in locations:
        if location != previous + 1:
            runs += 1
            current_run = 0
        current_run += 1
        max_run = max(max_run, current_run)
        previous = location
        counts[location // block_size] += 1
        pages_4k.add(location // 4096)
    return {
        "bytes_compared": len(before),
        "different_bytes": len(locations),
        "identical_bytes": len(before) - len(locations),
        "different_percent": round(100 * len(locations) / len(before), 8) if before else 0.0,
        "contiguous_runs_count": runs,
        "longest_run_bytes": max_run,
        "changed_4k_pages_count": len(pages_4k),
        "block_size": block_size,
        "coarse_changed_blocks": [
            {"file_offset_hex": f"0x{i * block_size:06X}",
             "block_index": i, "different_bytes": counts[i]}
            for i in sorted(counts)
        ],
        "offset_semantics": "Offset nel file, non indirizzi fisici ECU o definizioni di mappa.",
    }


def _manifest(root: Path) -> tuple[Path, dict[str, dict[str, Any]]]:
    root = Path(root).resolve()
    directory = root / "firmware"
    if directory.is_symlink() or not directory.is_dir():
        raise FirmwareAuditError("La directory firmware deve essere una directory locale reale.")
    location = directory / "manifest.json"
    if location.is_symlink() or not location.is_file():
        raise FirmwareAuditError("Manifest assente o collegamento simbolico non ammesso.")
    if location.stat().st_size > 64 * 1024:
        raise FirmwareAuditError("Manifest eccessivamente grande.")
    try:
        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result = {}
            for key, value in pairs:
                if key in result:
                    raise FirmwareAuditError(f"Chiave manifest duplicata: {key}")
                result[key] = value
            return result
        manifest = json.loads(location.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise FirmwareAuditError(f"Manifest non leggibile: {error}") from error
    if not isinstance(manifest, dict) or set(manifest) != set(EXPECTED_IDS):
        raise FirmwareAuditError("Il manifest deve contenere esattamente i sei identificativi previsti.")
    seen: set[Path] = set()
    for key in EXPECTED_IDS:
        item = manifest[key]
        if not isinstance(item, dict):
            raise FirmwareAuditError(f"Voce manifest non valida: {key}")
        path_text = item.get("file")
        digest = item.get("sha256")
        size = item.get("bytes")
        if (not isinstance(path_text, str) or "\\" in path_text or
                Path(path_text).is_absolute() or ".." in Path(path_text).parts):
            raise FirmwareAuditError(f"Percorso non autorizzato nel manifest: {key}")
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise FirmwareAuditError(f"SHA-256 manifest non valido: {key}")
        if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_IMAGE_BYTES:
            raise FirmwareAuditError(f"Dimensione manifest non valida: {key}")
        lexical = root / path_text
        if lexical.parent != directory or lexical.is_symlink():
            raise FirmwareAuditError(f"Il file deve essere direttamente nella directory firmware: {key}")
        resolved = lexical.resolve()
        if resolved.parent != directory or resolved in seen:
            raise FirmwareAuditError(f"Percorso duplicato o esterno: {key}")
        if not resolved.is_file():
            raise FirmwareAuditError(f"File mancante: {key}")
        seen.add(resolved)
    return root, manifest


def _load_verified(root: Path) -> tuple[Path, dict[str, dict[str, Any]], dict[str, bytes]]:
    root, manifest = _manifest(root)
    data = {}
    for key in EXPECTED_IDS:
        meta = manifest[key]
        path = root / meta["file"]
        if path.stat().st_size != meta["bytes"]:
            raise FirmwareAuditError(f"Dimensione diversa dal manifest: {key}")
        raw = path.read_bytes()
        if len(raw) != meta["bytes"] or _sha(raw) != meta["sha256"]:
            raise FirmwareAuditError(f"Integrita SHA-256 non verificata: {key}")
        data[key] = raw
    sizes = {len(raw) for raw in data.values()}
    if len(sizes) != 1:
        raise FirmwareAuditError("I sei file verificati hanno dimensioni differenti.")
    return root, manifest, data


def audit(root: Path) -> dict[str, Any]:
    """Verify evidence first, then calculate a deterministic JSON-ready audit."""
    root, manifest, data = _load_verified(root)
    identifiers = _identifiers(root)
    inventory = {}
    for key, raw in data.items():
        strings = {}
        for value in identifiers:
            encoded = value.encode("ascii")
            positions = [m.start() for m in re.finditer(re.escape(encoded), raw)]
            strings[value] = {
                "count": len(positions),
                "file_offsets_hex": [f"0x{position:06X}" for position in positions],
            }
        blocks = []
        for offset in range(0, len(raw), BLOCK_SIZE):
            block = raw[offset:offset + BLOCK_SIZE]
            blocks.append({
                "block_index": offset // BLOCK_SIZE,
                "file_offset_hex": f"0x{offset:06X}",
                "size_bytes": len(block),
                "zero_bytes": block.count(0),
                "ff_bytes": block.count(255),
                "distinct_byte_values": len(set(block)),
                "shannon_entropy_bits_per_byte": _entropy(block),
                "sha256": _sha(block),
            })
        prefix = raw[:min(1024 * 1024, len(raw))]
        inventory[key] = {
            **manifest[key],
            "hash_matches_manifest": True,
            "zero_bytes": raw.count(0),
            "ff_bytes": raw.count(255),
            "shannon_entropy_bits_per_byte": _entropy(raw),
            "first_mebibyte_bytes": len(prefix),
            "first_mebibyte_ff_bytes": prefix.count(255),
            "first_mebibyte_all_ff": len(prefix) == 1024 * 1024 and all(b == 255 for b in prefix),
            "identifiers": strings,
            "blocks_64k": blocks,
        }
    comparisons = {}
    matrix = {key: {} for key in EXPECTED_IDS}
    for first, second in itertools.combinations(EXPECTED_IDS, 2):
        comparison = compare_bytes(data[first], data[second])
        comparisons[f"{first}__{second}"] = {"first": first, "second": second, **comparison}
        matrix[first][second] = comparison["different_bytes"]
        matrix[second][first] = comparison["different_bytes"]
    for key in EXPECTED_IDS:
        matrix[key][key] = 0
    first_obd = _delta(data["OBD_VR"], data["OBD_STAGE1"])
    first_bench = _delta(data["BENCH_NR"], data["BENCH_STAGE1"])
    second_obd = _delta(data["OBD_STAGE1"], data["OBD_DPF_EGR"])
    second_bench = _delta(data["BENCH_STAGE1"], data["BENCH_DPF_EGR"])
    parallel = []
    header_deltas = []
    for first, second in (("OBD_VR", "BENCH_NR"),
                          ("OBD_STAGE1", "BENCH_STAGE1"),
                          ("OBD_DPF_EGR", "BENCH_DPF_EGR")):
        delta = _delta(data[first], data[second])
        header_deltas.append(delta)
        parallel.append({
            "first": first, "second": second,
            "different_bytes": len(delta),
            "all_different_bench_values_are_ff": bool(delta) and all(y == 255 for _, y in delta.values()),
            "differences_confined_to_first_64_bytes": all(i < 64 for i in delta),
            "identical_after_file_offset_0x40": data[first][64:] == data[second][64:],
            "sha256_after_first_64_bytes": _sha(data[first][64:]),
        })
    return {
        "schema_version": 1,
        "analysis_version": "1.0.0",
        "mode": "offline_read_only",
        "source_ids": list(EXPECTED_IDS),
        "evidence": {"files_verified": len(inventory), "manifest_matches": True,
                     "image_size_bytes": len(data["OBD_VR"]),
                     "ecu_checksum_verified": False, "oem_originality_verified": False,
                     "installed_vehicle_software_verified": False,
                     "physical_ecu_identified": False},
        "files": inventory,
        "difference_matrix_bytes": matrix,
        "comparisons": comparisons,
        "relationships": {
            "stage1_changes_same_positions_and_values": first_obd == first_bench,
            "second_step_changes_same_positions_and_values": second_obd == second_bench,
            "stage1_second_step_overlap_positions_obd": len(first_obd.keys() & second_obd.keys()),
            "stage1_second_step_overlap_positions_bench": len(first_bench.keys() & second_bench.keys()),
            "obd_bench_header_changes_identical_in_all_three_pairs": header_deltas[0] == header_deltas[1] == header_deltas[2],
            "header_changes_disjoint_from_both_transformations": not bool(
                header_deltas[0].keys() & (first_obd.keys() | second_obd.keys())),
            "obd_bench_pairs": parallel,
            "chronology_inferred_not_proven": True,
        },
        "limitations": LIMITATIONS,
    }


def _summary(report: dict[str, Any]) -> str:
    matrix = report["difference_matrix_bytes"]
    lines = [
        "# Audit riproducibile dei sei firmware",
        "",
        "## Esito verificato",
        "",
        f"File verificati: **{report['evidence']['files_verified']}**. "
        f"Dimensione di ogni immagine: **{report['evidence']['image_size_bytes']:,} byte**.",
        "Tutte le copie corrispondono agli SHA-256 conservati nel manifest.",
        "",
        "## Matrice delle differenze (byte)",
        "",
        "| File | " + " | ".join(EXPECTED_IDS) + " |",
        "|---|" + "---:|" * len(EXPECTED_IDS),
    ]
    for first in EXPECTED_IDS:
        lines.append("| " + first + " | " + " | ".join(str(matrix[first][second]) for second in EXPECTED_IDS) + " |")
    relations = report["relationships"]
    lines += [
        "",
        "## Relazioni tra le versioni",
        "",
        f"- Trasformazioni base / Stage 1 identiche nelle due famiglie: {relations['stage1_changes_same_positions_and_values']}.",
        f"- Trasformazioni Stage 1 / DPF_EGR identiche nelle due famiglie: {relations['second_step_changes_same_positions_and_values']}.",
        f"- Posizioni comuni ai due passaggi OBD: {relations['stage1_second_step_overlap_positions_obd']}.",
        f"- Posizioni comuni ai due passaggi Bench: {relations['stage1_second_step_overlap_positions_bench']}.",
        f"- Differenza OBD / Bench uguale nelle tre coppie: {relations['obd_bench_header_changes_identical_in_all_three_pairs']}.",
        "",
        "La cronologia non deriva matematicamente dai byte: la successione base → Stage 1 → "
        "DPF_EGR resta un'interpretazione coerente con i nomi, non un registro di lavorazione.",
        "",
        "## Struttura e identificazione",
        "",
        "| File | Byte FF nel primo MiB | Primo MiB interamente FF | Entropia globale |",
        "|---|---:|:---:|---:|",
    ]
    for key, item in report["files"].items():
        lines.append(f"| {key} | {item['first_mebibyte_ff_bytes']} | {item['first_mebibyte_all_ff']} | {item['shannon_entropy_bits_per_byte']} |")
    lines += [
        "",
        "La presenza di grandi regioni uniformi non consente di chiamare queste immagini "
        "backup completi. Il motivo del riempimento e il dominio di memoria rappresentato "
        "devono essere chiariti dal software/protocollo di acquisizione.",
        "",
        "Nessuna stringa identificativa certifica da sola il modello fisico della centralina "
        "o gli identificativi live. Occorrenze effettive:",
        "",
        "| Stringa | " + " | ".join(EXPECTED_IDS) + " |",
        "|---|" + "---:|" * len(EXPECTED_IDS),
    ]
    for identifier in report["files"]["OBD_VR"]["identifiers"]:
        lines.append("| " + identifier + " | " + " | ".join(str(report["files"][key]["identifiers"][identifier]["count"]) for key in EXPECTED_IDS) + " |")
    lines += [
        "",
        "Il JSON contiene la posizione delle sole stringhe identificative; i confronti "
        "di modifiche sono aggregati per blocchi da 64 KiB. Gli offset sono relativi "
        "al file e non sono indirizzi di mappe ECU.",
        "",
        "## Limiti dell'esito",
        "",
    ] + ["- " + item for item in report["limitations"]]
    return "\n".join(lines) + "\n"


def _atomic_text(destination: Path, text: str) -> None:
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise FirmwareAuditError(f"Destinazione non consentita: {destination.name}")
    fd, temporary = tempfile.mkstemp(prefix=".audit-", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def render_dossier(report: dict[str, Any]) -> str:
    """Standalone, printable HTML dossier; inline SVG only, no JS or network.

    All user-controlled text is HTML-escaped. The chart uses actual aggregate
    counts in 64-KiB file blocks, not guessed maps or executable-byte patches.
    """
    esc = lambda value: html.escape(str(value), quote=True)
    number = lambda value: f"{int(value):,}".replace(",", ".")
    matrix = report["difference_matrix_bytes"]
    comparisons = report["comparisons"]
    first = comparisons["OBD_VR__OBD_STAGE1"]
    second = comparisons["OBD_STAGE1__OBD_DPF_EGR"]
    count_blocks = math.ceil(report["evidence"]["image_size_bytes"] / BLOCK_SIZE)
    series_a = {block["block_index"]: block["different_bytes"] for block in first["coarse_changed_blocks"]}
    series_b = {block["block_index"]: block["different_bytes"] for block in second["coarse_changed_blocks"]}
    values_a = [series_a.get(i, 0) for i in range(count_blocks)]
    values_b = [series_b.get(i, 0) for i in range(count_blocks)]
    max_value = max([*values_a, *values_b, 1])
    ymax = max(400, math.ceil(max_value / 400) * 400)
    left, top, width, height = 68, 34, 920, 218
    baseline = top + height
    step = width / max(count_blocks, 1)
    bar_width = min(9, step * 0.30)
    svg_parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 314" role="img" aria-labelledby="chart-title chart-desc">',
        '<title id="chart-title">Distribuzione aggregata delle differenze nei blocchi da 64 KiB</title>',
        '<desc id="chart-desc">Due serie: base rispetto a Stage 1 e Stage 1 rispetto a DPF_EGR. '
        'Ogni barra misura il numero di byte differenti nel blocco del file. I valori esatti non nulli sono nella tabella successiva.</desc>',
        '<text x="68" y="18" class="axis-title">Byte differenti</text>',
    ]
    for tick in range(0, ymax + 1, 400):
        y = baseline - tick / ymax * height
        svg_parts.append(f'<line x1="{left}" y1="{y:.4f}" x2="{left + width}" y2="{y:.4f}" class="gridline"/>')
        svg_parts.append(f'<text x="{left - 10}" y="{y + 4:.4f}" text-anchor="end" class="tick">{number(tick)}</text>')
    for index in range(count_blocks):
        center = left + (index + 0.5) * step
        for series, values, shift, label in (
            ("base_stage1", values_a, -bar_width - 1, "Base / Stage 1"),
            ("stage1_dpf_egr", values_b, 1, "Stage 1 / DPF_EGR"),
        ):
            count = values[index]
            bar_height = count / ymax * height
            svg_parts.append(
                f'<rect class="{series}" data-series="{series}" data-block="{index}" data-count="{count}" '
                f'x="{center + shift:.4f}" y="{baseline - bar_height:.4f}" '
                f'width="{bar_width:.4f}" height="{bar_height:.4f}">'
                f'<title>Blocco {index}: {esc(label)}, {number(count)} byte</title></rect>'
            )
        svg_parts.append(f'<text x="{center:.4f}" y="{baseline + 17}" text-anchor="middle" class="tick">{index}</text>')
    svg_parts.append(f'<text x="{left + width / 2:.4f}" y="{baseline + 43}" text-anchor="middle" class="axis-title">Indice del blocco da 64 KiB nel file (0–{count_blocks - 1})</text></svg>')
    chart = "".join(svg_parts)

    alias_headers = "".join(f"<th scope=\"col\">{esc(key.replace('_', ' '))}</th>" for key in EXPECTED_IDS)
    matrix_rows = []
    for a in EXPECTED_IDS:
        cells = "".join(f'<td class="num {"diagonal" if a == b else ""}">{number(matrix[a][b])}</td>' for b in EXPECTED_IDS)
        matrix_rows.append(f'<tr><th scope="row">{esc(a)}</th>{cells}</tr>')
    pair_rows = []
    for key in ("OBD_VR__OBD_STAGE1", "OBD_STAGE1__OBD_DPF_EGR", "OBD_VR__OBD_DPF_EGR",
                "BENCH_NR__BENCH_STAGE1", "BENCH_STAGE1__BENCH_DPF_EGR", "BENCH_NR__BENCH_DPF_EGR"):
        item = comparisons[key]
        pair_rows.append(
            f'<tr><td>{esc(item["first"])} / {esc(item["second"])}</td>'
            f'<td class="num">{number(item["different_bytes"])}</td>'
            f'<td class="num">{item["different_percent"]:.8f}%</td>'
            f'<td class="num">{number(item["contiguous_runs_count"])}</td>'
            f'<td class="num">{number(item["changed_4k_pages_count"])}</td></tr>'
        )
    block_rows = []
    for i in range(count_blocks):
        if values_a[i] or values_b[i]:
            block_rows.append(
                f'<tr><td>{i}</td><td><code>0x{i * BLOCK_SIZE:06X}–0x{min((i + 1) * BLOCK_SIZE, report["evidence"]["image_size_bytes"]) - 1:06X}</code></td>'
                f'<td class="num">{number(values_a[i])}</td><td class="num">{number(values_b[i])}</td></tr>'
            )
    structure_rows = []
    hash_rows = []
    for key in EXPECTED_IDS:
        item = report["files"][key]
        structure_rows.append(
            f'<tr><th scope="row">{esc(key)}</th><td class="num">{number(item["first_mebibyte_ff_bytes"])}</td>'
            f'<td>{"Sì" if item["first_mebibyte_all_ff"] else "No"}</td><td class="num">{number(item["zero_bytes"])}</td>'
            f'<td class="num">{number(item["ff_bytes"])}</td><td class="num">{item["shannon_entropy_bits_per_byte"]:.8f}</td></tr>'
        )
        hash_rows.append(
            f'<tr><th scope="row">{esc(key)}</th><td><div class="filename">{esc(Path(item["file"]).name)}</div>'
            f'<code class="digest">{esc(item["sha256"])}</code><span class="micro">{number(item["bytes"])} byte</span></td></tr>'
        )
    identifier_rows = []
    for identifier in report["files"]["OBD_VR"]["identifiers"]:
        counts = "".join(f'<td class="num">{report["files"][key]["identifiers"][identifier]["count"]}</td>' for key in EXPECTED_IDS)
        identifier_rows.append(f'<tr><th scope="row"><code>{esc(identifier)}</code></th>{counts}</tr>')
    relationships = report["relationships"]
    yesno = lambda value: "Verificato" if value else "Non verificato"
    relation_rows = [
        ("Stesse posizioni e valori nel passaggio base / Stage 1", relationships["stage1_changes_same_positions_and_values"]),
        ("Stesse posizioni e valori nel passaggio Stage 1 / DPF_EGR", relationships["second_step_changes_same_positions_and_values"]),
        ("Differenza iniziale OBD/Bench identica nelle tre coppie", relationships["obd_bench_header_changes_identical_in_all_three_pairs"]),
        ("Differenze iniziali separate da quelle dei due passaggi", relationships["header_changes_disjoint_from_both_transformations"]),
    ]
    relation_html = "".join(f'<tr><td>{esc(label)}</td><td>{yesno(value)}</td></tr>' for label, value in relation_rows)
    limitations = "".join(f"<li>{esc(value)}</li>" for value in report["limitations"])
    first_mib_all_ff = [key for key, item in report["files"].items() if item["first_mebibyte_all_ff"]]
    all_ff_statement = ("Il primo MiB è interamente FF in: " + ", ".join(first_mib_all_ff) + ".") if first_mib_all_ff else "Nessuna immagine ha il primo MiB interamente FF."
    all_three_header = all(pair["different_bytes"] == 45 and pair["differences_confined_to_first_64_bytes"] and pair["identical_after_file_offset_0x40"] for pair in relationships["obd_bench_pairs"])
    header_statement = ("Nelle tre coppie corrispondenti OBD/Bench cambiano 45 byte, tutti nei primi 64 byte. Dopo l’offset 0x40 i contenuti di ciascuna coppia sono identici.") if all_three_header else "Il dettaglio delle differenze tra le coppie OBD/Bench è disponibile nel report JSON."

    return f'''<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; script-src 'none'; connect-src 'none'; base-uri 'none'">
<title>MINI AI Diagnostics — Dossier firmware</title>
<style>
:root{{--ink:#14213a;--muted:#58677c;--line:#dce4ef;--blue:#245ccb;--amber:#b77814;--bg:#f4f7fb;--paper:#fff}}
*{{box-sizing:border-box}}html{{font-family:Arial,Helvetica,sans-serif;color:var(--ink);background:var(--bg);line-height:1.55}}
body{{margin:0 auto;max-width:1180px;padding:38px 28px}}main{{background:var(--paper);padding:38px 46px;border:1px solid var(--line);border-radius:16px}}
header{{border-bottom:3px solid var(--blue);padding-bottom:24px;margin-bottom:25px}}.eyebrow{{font-size:12px;letter-spacing:1.8px;font-weight:700;color:var(--blue);text-transform:uppercase}}
h1{{font-size:34px;line-height:1.15;margin:10px 0 8px;letter-spacing:-.7px}}h2{{font-size:23px;margin:32px 0 12px;letter-spacing:-.3px}}h3{{font-size:17px;margin:22px 0 10px}}
p{{margin:10px 0}}.subtle{{color:var(--muted)}}.lead{{font-size:17px}}.tag{{display:inline-block;font-size:12px;font-weight:700;border-radius:20px;padding:6px 11px;background:#eaf1ff;color:#214c9c;margin-right:8px}}
.cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:23px 0}}.card{{border:1px solid var(--line);border-top:3px solid var(--blue);padding:15px 16px;border-radius:8px}}
.card strong{{display:block;font-size:27px;line-height:1.2}}.card span{{font-size:12px;color:var(--muted)}}.notice{{padding:16px 19px;border-left:4px solid var(--amber);background:#fff7e8;border-radius:0 6px 6px 0;margin:20px 0}}
table{{border-collapse:collapse;width:100%;margin:12px 0 20px;font-size:12px}}th,td{{border-bottom:1px solid var(--line);padding:9px 10px;text-align:left;vertical-align:top}}thead th{{background:#edf3fb;color:#213b63;font-size:11px;font-weight:700}}
tbody th{{font-weight:600}}tbody tr:nth-child(even){{background:#fafcfe}}.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}.diagonal{{color:#8f9aab;background:#f0f3f7}}.matrix{{font-size:11px}}.matrix th{{overflow-wrap:anywhere}}
code{{font-family:Consolas,"Courier New",monospace;font-size:.95em}}.digest{{display:block;font-size:11px;word-break:break-all;background:#f0f4f9;padding:5px 7px;margin:5px 0}}.filename{{font-size:11px;overflow-wrap:anywhere}}.micro{{font-size:11px;color:var(--muted)}}
figure{{margin:16px 0;padding:16px;border:1px solid var(--line);border-radius:9px}}figcaption{{font-size:12px;color:var(--muted)}}svg{{width:100%;height:auto;display:block}}.gridline{{stroke:#dbe3ee;stroke-width:1}}.tick{{font-size:10px;fill:#53627a}}.axis-title{{font-size:12px;fill:#35445d}}.base_stage1{{fill:#245ccb}}.stage1_dpf_egr{{fill:#c07d15}}
.legend{{display:flex;gap:24px;font-size:12px;margin:0 0 8px 26px;flex-wrap:wrap}}.swatch{{display:inline-block;width:11px;height:11px;margin-right:6px;border-radius:2px}}.swatch.blue{{background:#245ccb}}.swatch.amber{{background:#c07d15}}
ul,ol{{padding-left:23px}}li{{margin:5px 0}}footer{{border-top:1px solid var(--line);padding-top:15px;margin-top:30px;font-size:11px;color:var(--muted)}}.avoid-break{{break-inside:avoid}}a{{color:var(--blue)}}
@media(max-width:760px){{body{{padding:12px}}main{{padding:22px 16px}}h1{{font-size:28px}}.cards{{grid-template-columns:repeat(2,1fr)}}table{{font-size:10px}}th,td{{padding:6px 5px}}}}
@page{{size:A4;margin:15mm}}
@media print{{html,body{{background:white;font-size:10pt}}body{{padding:0;max-width:none}}main{{padding:0;border:0;border-radius:0}}header{{padding-bottom:14px}}h1{{font-size:25pt}}h2{{font-size:16pt;break-after:avoid}}h3{{break-after:avoid}}.cards{{gap:8px}}.card{{padding:9px}}.card strong{{font-size:20pt}}table{{font-size:8pt}}thead{{display:table-header-group}}tr,figure,.notice,.cards{{break-inside:avoid}}th,td{{padding:5px}}.matrix{{font-size:7.2pt}}.digest{{font-size:7.2pt}}.filename{{font-size:7.5pt}}.appendix{{break-before:page}}*{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
</style></head><body><main>
<header><div class="eyebrow">MINI AI Diagnostics · Analisi offline</div><h1>Dossier dei sei firmware</h1>
<p class="lead">Confronto riproducibile, integrità delle copie e limiti delle conclusioni.</p>
<p class="subtle">Dossier locale · Motore di audit {esc(report['analysis_version'])}.</p>
<span class="tag">Sola lettura</span><span class="tag">Nessun collegamento alla vettura</span><span class="tag">Documento autonomo stampabile</span></header>
<section><h2>1. Esito operativo</h2><p><strong>I sei file sono stati verificati rispetto al manifest degli allegati ricevuti.</strong> Le differenze delle due famiglie OBD e Bench sono confrontabili e riproducibili. L’audit non certifica l’originalità BMW né l’idoneità alla scrittura.</p>
<div class="cards"><div class="card"><strong>{report['evidence']['files_verified']}</strong><span>file verificati con SHA-256</span></div><div class="card"><strong>{number(report['evidence']['image_size_bytes'])}</strong><span>byte per immagine</span></div><div class="card"><strong>{number(first['different_bytes'])}</strong><span>byte: base / Stage 1</span></div><div class="card"><strong>{number(second['different_bytes'])}</strong><span>byte: Stage 1 / DPF_EGR</span></div></div>
<div class="notice"><strong>Completezza del backup da verificare.</strong> {esc(all_ff_statement)} Le ampie regioni uniformi possono dipendere dal formato o dalle memorie esportate. La sola dimensione del file non prova che siano presenti tutte le aree necessarie a un recupero ECU.</div>
<p>{esc(header_statement)} I nomi “base”, “Stage 1” e “DPF_EGR” sono etichette del mittente. La successione tra le versioni è un’interpretazione coerente con queste etichette, <strong>non una cronologia certificata</strong>.</p></section>
<section><h2>2. Relazioni verificate tra le versioni</h2>
<table><thead><tr><th>Controllo</th><th>Esito</th></tr></thead><tbody>{relation_html}<tr><td>Posizioni sovrapposte tra i due passaggi OBD / Bench</td><td>{relationships['stage1_second_step_overlap_positions_obd']} / {relationships['stage1_second_step_overlap_positions_bench']}</td></tr></tbody></table>
<table><thead><tr><th>Confronto</th><th class="num">Byte</th><th class="num">% del file</th><th class="num">Segmenti</th><th class="num">Pagine 4 KiB</th></tr></thead><tbody>{''.join(pair_rows)}</tbody></table>
<p class="micro">“Segmenti” indica sequenze contigue di byte diversi, non mappe. Il numero di byte modificati non misura potenza, rischio, qualità o correttezza della calibrazione.</p></section>
<section><h2>3. Distribuzione delle differenze</h2><p>Le due serie si riferiscono alla famiglia OBD; la trasformazione della famiglia Bench è stata verificata uguale. Ogni blocco contiene 65.536 byte. Le coordinate sono relative al file e non sono indirizzi ECU.</p>
<figure><div class="legend"><span><i class="swatch blue"></i>Base / Stage 1</span><span><i class="swatch amber"></i>Stage 1 / DPF_EGR</span></div>{chart}<figcaption>Conteggi esatti per tutti i {count_blocks} blocchi. Una barra assente indica zero differenze. Nessuna funzione del motore è assegnata ai blocchi.</figcaption></figure>
<table><thead><tr><th>Blocco</th><th>Intervallo nel file</th><th class="num">Base / Stage 1</th><th class="num">Stage 1 / DPF_EGR</th></tr></thead><tbody>{''.join(block_rows)}<tr><th colspan="2">Totale</th><th class="num">{number(sum(values_a))}</th><th class="num">{number(sum(values_b))}</th></tr></tbody></table><p class="micro">La tabella riporta solo i blocchi con differenze non nulle. Non contiene valori da scrivere né una patch.</p></section>
<section><h2>4. Matrice completa: 15 confronti</h2><p>Ogni cella indica il numero di byte differenti. La matrice è simmetrica; la diagonale confronta il file con sé stesso.</p>
<table class="matrix"><thead><tr><th>File</th>{alias_headers}</tr></thead><tbody>{''.join(matrix_rows)}</tbody></table></section>
<section><h2>5. Struttura delle immagini e identificativi</h2>
<table><thead><tr><th>File</th><th class="num">FF nel primo MiB</th><th>Primo MiB tutto FF</th><th class="num">00 totali</th><th class="num">FF totali</th><th class="num">Entropia</th></tr></thead><tbody>{''.join(structure_rows)}</tbody></table>
<p class="micro">Entropia di Shannon in bit per byte: descrive la distribuzione dei valori, non la qualità del tuning. La presenza di FF o 00 non dimostra cancellazione fisica o corruzione della ECU.</p>
<h3>Occorrenze delle stringhe selezionate</h3><table class="matrix"><thead><tr><th>Stringa</th>{alias_headers}</tr></thead><tbody>{''.join(identifier_rows)}</tbody></table>
<p>Per associare le stringhe alla centralina fisica occorrono l’etichetta e l’identificazione diagnostica della vettura.</p></section>
<section><h2>6. Limiti e prossime evidenze necessarie</h2><ul>{limitations}</ul>
<p><strong>Per turbina e farfalla manca il collegamento tra byte e funzioni.</strong> Servono definizioni di calibrazione affidabili corrispondenti all’esatto software. In loro assenza l’audit non assegna nomi, unità o significati alle modifiche e non identifica la causa dei sintomi.</p>
<table><thead><tr><th>Da acquisire</th><th>Utilità</th></tr></thead><tbody>
<tr><td>Identificazione reale ECU e software corrente</td><td>Collegare queste immagini alla vettura e risolvere la discordanza C41/C50.</td></tr>
<tr><td>Nome e SHA-256 del file effettivamente scritto</td><td>Accertare se coincide con una delle sei versioni consegnate.</td></tr>
<tr><td>Programmatore, versione, protocollo, modalità e memorie esportate</td><td>Chiarire lettura virtuale/reale, formato e completezza del materiale.</td></tr>
<tr><td>Fonte OEM del candidato originale e log delle operazioni</td><td>Verificare provenienza e sequenza degli interventi.</td></tr>
<tr><td>DTC completi, freeze frame e log diagnostici</td><td>Confrontare i sintomi con dati reali, senza sostituire componenti sulla sola base dei file.</td></tr>
</tbody></table>
<p>Hash delle copie, checksum ECU e originalità OEM sono verifiche distinte. Il pacchetto non contiene un firmware corretto, un file pronto da scrivere o una procedura automatica di ripristino.</p></section>
<section class="appendix"><h2>Appendice · Integrità dei sei file</h2><p>Gli SHA-256 seguenti identificano i file ricevuti e inclusi nel pacchetto. Non sono firme BMW e non certificano la provenienza OEM.</p>
<table><thead><tr><th>Alias</th><th>Nome ricevuto e SHA-256</th></tr></thead><tbody>{''.join(hash_rows)}</tbody></table>
<h3>Riproduzione dell’analisi</h3><p>Dalla cartella principale del progetto:</p><pre><code>python -m mini_diag.firmware
python -m mini_diag.firmware --json
python -m unittest discover -s tests -p test_firmware.py -v</code></pre>
<p class="micro">Fonti interne: sei immagini in firmware/, firmware/manifest.json, mini_diag/firmware.py e reports/firmware_audit.json. Il grafico è generato dai conteggi del report JSON. Il documento contiene solo HTML, CSS e SVG locali; nessuno script, font remoto o collegamento di rete è necessario.</p></section>
<footer>MINI AI Diagnostics · Audit {esc(report['analysis_version'])} · Analisi offline in sola lettura. Identificazione della ECU fisica, checksum di programmazione e funzionamento sulla vettura non verificati.</footer>
</main></body></html>'''


def write_reports(root: Path, output_dir: Path | None = None) -> dict[str, str]:
    """Write aggregate JSON/CSV/Markdown reports outside the evidence directory.

    Report generation re-verifies input hashes after its computations. Every
    written filename has the fixed ``firmware_`` prefix. No arbitrary original
    is ever opened for writing, and firmware output directories are rejected.
    """
    root = Path(root).resolve()
    output = Path(output_dir).resolve() if output_dir is not None else root / "reports"
    evidence_directory = root / "firmware"
    if output == evidence_directory or output.is_relative_to(evidence_directory):
        raise FirmwareAuditError("I report non possono essere scritti nella directory firmware.")
    report = audit(root)
    matrix_stream = io.StringIO(newline="")
    matrix_writer = csv.writer(matrix_stream, lineterminator="\n")
    matrix_writer.writerow(["file", *EXPECTED_IDS])
    for first in EXPECTED_IDS:
        matrix_writer.writerow([first, *[report["difference_matrix_bytes"][first][second] for second in EXPECTED_IDS]])
    block_stream = io.StringIO(newline="")
    block_writer = csv.writer(block_stream, lineterminator="\n")
    block_writer.writerow(["file", "block_index", "file_offset_hex", "size_bytes", "zero_bytes", "ff_bytes", "distinct_byte_values", "entropy_bits_per_byte", "sha256"])
    for key, item in report["files"].items():
        for block in item["blocks_64k"]:
            block_writer.writerow([key, block["block_index"], block["file_offset_hex"], block["size_bytes"], block["zero_bytes"], block["ff_bytes"], block["distinct_byte_values"], block["shannon_entropy_bits_per_byte"], block["sha256"]])
    contents = {
        "firmware_audit.json": json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        "firmware_summary.md": _summary(report),
        "firmware_matrix.csv": matrix_stream.getvalue(),
        "firmware_blocks.csv": block_stream.getvalue(),
        "firmware_SHA256SUMS.txt": "".join(f"{v['sha256']}  {v['file']}\n" for v in report["files"].values()),
        "firmware_dossier.html": render_dossier(report),
    }
    # Validate all destinations before creating any output file.
    for name in contents:
        candidate = output / name
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_file()):
            raise FirmwareAuditError(f"Destinazione report non consentita: {name}")
    _load_verified(root)
    output.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, text in contents.items():
        destination = output / name
        _atomic_text(destination, text)
        paths[name] = str(destination)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--json", action="store_true", help="Stampa audit JSON; non scrive report.")
    args = parser.parse_args(argv)
    try:
        if args.json:
            print(json.dumps(audit(args.root), ensure_ascii=True, indent=2))
        else:
            for name in write_reports(args.root, args.output):
                print(name)
        return 0
    except (FirmwareAuditError, OSError) as error:
        print(f"Audit interrotto: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
