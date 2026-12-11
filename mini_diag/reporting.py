"""Report HTML autonomi, senza JavaScript, con contenuti utente sempre escapati."""
from __future__ import annotations

import html
import json
import math
from collections import defaultdict


def esc(value) -> str:
    return html.escape(str(value), quote=True)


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
