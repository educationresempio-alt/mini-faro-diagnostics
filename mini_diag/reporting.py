"""Report HTML autonomi, senza JavaScript, con contenuti utente sempre escapati."""
from __future__ import annotations

import html
import json
import math
from collections import defaultdict


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def render_fault_html(data):
    """Printable, self-contained view of the selected scan or live observation set."""
    def codes(items):
        if items is None:
            return "Indisponibile"
        return ", ".join(esc(c) for c in items) or "0 codici"

    def fields(samples):
        return " · ".join(f"{esc(s['label'])} {esc(s['value'])} {esc(s['unit'])}" for s in samples)

    def mil(value):
        return {True: "accesa", False: "spenta", None: "indisponibile"}[value]

    vehicle = data.get("vehicle") or {}
    title = " ".join(str(vehicle[k]) for k in ("make", "model", "model_year", "powertrain") if vehicle.get(k))
    body = [f"<h1>{esc(title or 'Veicolo senza profilo')}</h1>",
            f"<p>ECU {esc(data['ecu'])} · {esc(data.get('protocol') or data['source'])} · {esc(data['scan'])}</p>",
            f"<p>Spia motore {mil(data['mil']['on'])} · {esc(data['mil']['utc'] or 'orario assente')}</p>",
            "<table><thead><tr><th>Memoria</th><th>Codici</th><th>Ora e qualità della risposta</th></tr></thead><tbody>"]
    for row in data["statuses"]:
        body.append(f"<tr><td>{esc(row['service'])} · {esc(row['label'])}</td><td>{codes(row['codes'])}</td>"
                    f"<td>{esc(row['utc'] or '—')}<br>{esc(row['reason'] or row['quality'])}</td></tr>")
    body.append("</tbody></table>")
    for code, description in data["descriptions"].items():
        body.append(f"<p><b>{esc(code)}</b> · {esc(description)}</p>")
    if "comparison" in data:
        diff = data["comparison"]
        body.append(f"<h2>Confronto con la registrazione del {esc(diff['before'])}</h2>"
                    f"<p>Spia motore {mil(diff['mil_before'])} → {mil(diff['mil_after'])}</p>")
        for row in diff["changes"]:
            text = "Confronto indisponibile"
            if row["comparable"]:
                text = (f"Comparsi · {codes(row['added'])} / Ripetuti · {codes(row['repeated'])} / "
                        f"Non più riportati · {codes(row['missing'])}")
            body.append(f"<p><b>{esc(row['label'])}</b> · {text}</p>")
    freeze = data["freeze_frame_00"]
    if freeze["utc"]:
        body.append(f"<h2>Fermo immagine 00</h2><p>{codes(freeze['dtcs'])} · {esc(freeze['utc'])}</p>")
        for row in freeze["fields"]:
            body.append(f"<p>PID {esc(row['pid'])} · {fields(row['signals'])}</p>")
    for item in data["observations"]:
        body.append(f"<section><h2>{esc(item['title'])}</h2><p>{esc(item['utc'])} · {esc(item['evidence'])}</p>"
                    f"<p>{esc(item['check'])}</p></section>")
    if data.get("signal_findings"):
        body.append("<h2>Segnali dell’intera registrazione</h2>")
        for item in data["signal_findings"]:
            body.append(f"<section><h3>{esc(item['title'])}</h3><p>{esc(item['evidence'])}</p>"
                        f"<p>Interpretazione · {esc(item['hypothesis'])}</p><p>{esc(item['verify'])}</p></section>")
    for case in data["assessment"]:
        body.append(f"<section><h2>{esc(case['system'])} · {codes(case['evidence'])}</h2>")
        if case["hypotheses"]:
            body.append("<p>Ipotesi da verificare · " + " / ".join(esc(v) for v in case["hypotheses"]) + "</p>")
        body.append("<ol>" + "".join(f"<li>{esc(v)}</li>" for v in case["checks"]) + "</ol></section>")
    if data["monitors"]:
        body.append("<h2>Monitor di bordo</h2><table><thead><tr><th>Monitor</th><th>Dalla cancellazione</th>"
                    "<th>Ciclo corrente</th></tr></thead><tbody>")
        for item in data["monitors"]:
            body.append(f"<tr><td>{esc(item['monitor'])}</td><td>{esc(item['dalla_cancellazione'])}</td>"
                        f"<td>{esc(item['ciclo_corrente'])}</td></tr>")
        body.append("</tbody></table>")
    history = data["history"]
    if history["events"]:
        body.append(f"<h2>Cronologia · {len(history['events'])} di {int(history['total_events'])} eventi</h2>")
        names = {"baseline": "Prima lettura", "change": "Variazione", "unavailable": "Dato indisponibile",
                 "recovered": "Risposta ripresa"}
        for event in history["events"]:
            value = event["value"]
            if value is None:
                label = esc(event.get("reason") or "Dato indisponibile")
            elif event["service"] == "0101":
                label = f"Spia {mil(value['mil'])}, {esc(value['stored_count'])} memorizzati dichiarati"
            else:
                label = codes(value)
            body.append(f"<section><p><b>{names[event['kind']]} · {esc(event['service'])}</b> · {label}"
                        f"<br>{esc(event['utc'])}</p>")
            if event["context"]:
                context = " · ".join(f"{fields([s])} ({esc(s['age_s'])} s prima)" for s in event["context"])
                body.append(f"<p>Campioni precedenti · {context}</p>")
            body.append("</section>")
    return """<!doctype html><html lang="it"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Faro Diagnostics · Rapporto OBD</title>
<style>body{font:15px/1.5 system-ui,sans-serif;color:#142d28;margin:32px auto;max-width:950px;padding:0 20px}
h1,h2{line-height:1.2}h2{font-size:18px;margin-top:24px}p{margin:8px 0}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:8px;border-bottom:1px solid #b5c6bf;overflow-wrap:anywhere}
th{background:#e8f4ec}section{border-left:3px solid #618d7c;padding-left:12px;break-inside:avoid}
header,footer{margin:20px 0;color:#3e6457}tr{break-inside:avoid}@media print{body{font-size:10pt;margin:0}}</style>
<body><header>FARO DIAGNOSTICS · Rapporto OBD emissioni · Sola lettura</header>""" + "".join(body) + (
        f"<footer>{esc(data['scope'])}<br>Rapporto generato il {esc(data['generated_at'])}. "
        "Gli orari indicano le osservazioni dello strumento.</footer></body></html>")


def extrema_downsample(points, limit=600):
    """Keep first/last and local extrema for display; statistics use all points."""
    if len(points) <= limit:
        return points
    buckets = max(1, (limit - 2) // 2)
    selected = [points[0]]
    size = (len(points) - 2) / buckets
    for i in range(buckets):
        part = points[1 + int(i * size):1 + int((i + 1) * size)]
        if not part:
            continue
        low = min(range(len(part)), key=lambda j: part[j][1])
        high = max(range(len(part)), key=lambda j: part[j][1])
        selected.extend(part[j] for j in sorted({low, high}))
    selected.append(points[-1])
    return selected


def _sparkline(points) -> str:
    points = [(float(t), float(v)) for t, v in points
              if isinstance(t, (int, float)) and isinstance(v, (int, float))
              and math.isfinite(t) and math.isfinite(v)]
    if not points:
        return "<p>Nessun campione numerico con tempo valido.</p>"
    points.sort(key=lambda p: p[0])
    t0, t1 = points[0][0], points[-1][0]
    lo, hi = min(p[1] for p in points), max(p[1] for p in points)
    dt, dy = t1 - t0 or 1, hi - lo or 1
    coords = " ".join(f"{36+(t-t0)/dt*780:.2f},{144-(v-lo)/dy*112:.2f}"
                      for t, v in extrema_downsample(points))
    return (f'<svg viewBox="0 0 850 180" role="img" aria-label="Grafico temporale">'
            '<path d="M36 24V144H820" fill="none" stroke="#cbd5e1"/>'
            f'<polyline points="{coords}" fill="none" stroke="#2563eb" stroke-width="1.7"/>'
            f'<text x="36" y="170">{t0:.2f} s</text>'
            f'<text x="730" y="170">{t1:.2f} s</text>'
            f'<text x="38" y="18">min {lo:.4g} / max {hi:.4g}</text></svg>')


def render_session_html(session: dict) -> str:
    kind = session.get("source_kind", session.get("source", {}).get("kind", "imported"))
    demo = kind == "demo"
    status = "DEMO — DATI SINTETICI, NON RILEVATI SULLA MINI" if demo else "DATI IMPORTATI — provenienza da verificare nel file sorgente"
    by_signal = defaultdict(list)
    for sample in session.get("samples", []):
        by_signal[sample["signal"]].append((sample.get("time_s"), sample.get("value")))
    sections = []
    for signal in session.get("signals", []):
        key = signal["key"]
        points = by_signal[key]
        vals = [float(v) for t, v in points if isinstance(v, (int, float)) and math.isfinite(v)]
        stats = f"Campioni: {len(vals)}"
        if vals:
            stats += f" · Min: {min(vals):.5g} · Max: {max(vals):.5g} · Media campioni: {sum(vals)/len(vals):.5g}"
        sections.append(f'<section><h2>{esc(signal.get("label", key))}</h2>'
                        f'<p>{esc(signal.get("unit", ""))} · riferimento pressione: '
                        f'{esc(signal.get("pressure_basis", "unknown"))}</p><p>{stats}</p>'
                        f'{_sparkline(points)}</section>')
    warnings = "".join(f"<li>{esc(w)}</li>" for w in session.get("warnings", [])) or "<li>Nessun avviso emesso dall'importatore; ciò non certifica l'affidabilità del sensore.</li>"
    notes = "".join(f'<li><strong>{esc(n.get("created_at", ""))}</strong> — {esc(n.get("content", ""))}</li>'
                    for n in session.get("notes", [])) or "<li>Nessuna annotazione.</li>"
    quality = esc(json.dumps(session.get("quality", {}), ensure_ascii=False, indent=2))
    return f'''<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MINI Faro Diagnostics — rapporto sessione</title>
<style>body{{font:15px/1.6 system-ui,Arial,sans-serif;color:#14243b;max-width:1000px;margin:32px auto;padding:0 24px}}h1{{font-size:30px}}h2{{font-size:19px}}header{{border-bottom:3px solid #2563eb;padding-bottom:24px}}.badge{{background:{'#fff4cf' if demo else '#eaf2ff'};padding:12px;border-radius:8px;font-weight:700}}section{{margin-top:24px;border:1px solid #dce5ef;padding:18px;border-radius:12px;break-inside:avoid}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6fa;padding:14px}}svg{{width:100%;height:auto}}svg text{{font:11px system-ui;fill:#53647a}}li{{margin:8px 0}}footer{{border-top:1px solid #ddd;margin-top:30px;padding:20px 0}}@media print{{body{{margin:8mm;font-size:10pt}}section{{border-radius:0}}}}</style>
</head><body><header><p>MINI AI DIAGNOSTICS / ANALISI LOCALE</p><h1>Rapporto della sessione</h1>
<p class="badge">{status}</p><p>File: {esc(session.get('source_filename',session.get('source',{}).get('filename','')))}<br>
Sessione: {esc(session.get('session_id','non archiviata'))}<br>Registrazione archivio (UTC): {esc(session.get('created_at',''))}<br>
SHA-256 sorgente: {esc(session.get('raw_sha256',session.get('source',{}).get('sha256','')))}</p></header>
<section><h2>Qualità e limiti dei dati</h2><ul>{warnings}</ul><pre>{quality}</pre>
<p>Le linee collegano visivamente i campioni: non stimano valori mancanti. I grafici possono essere ridotti preservando estremi locali; statistiche calcolate su tutti i campioni validi. La media è per campione, non ponderata nel tempo. Pressione assoluta e relativa rimangono distinte.</p></section>
{''.join(sections)}<section><h2>Annotazioni del proprietario</h2><ul>{notes}</ul><p>Le note sono informazioni riferite, non verifiche automatiche.</p></section>
<footer>Analisi di file in sola lettura. Nessuna comunicazione con il veicolo, nessuna modifica ECU. Questo rapporto documenta segnali e qualità del file; non accerta autonomamente un guasto o la correttezza della calibrazione. Mancano ancora identificazione ECU reale, DTC originali e verifica del software installato.</footer></body></html>'''
