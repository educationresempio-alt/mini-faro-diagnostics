"use strict";

(() => {
  let current = null, audit = null, sequence = 0, pending = false, timer = null;
  let chartKey = "", points = [], lastStamp = "";
  let auditProblem = "", auditLoading = false;
  const time = utc => new Date(utc).toLocaleTimeString("it-IT", {hour12:false});
  const metrics = {
    "mixture-values": [["03","Stato regolazione carburante"],["06","Correttore breve banco 1"],["07","Correttore lungo banco 1"],["08","Correttore breve banco 2"],["09","Correttore lungo banco 2"]],
    "motor-values": [["0C","Regime motore"],["0D","Velocità"],["04","Carico motore"],["05","Temperatura refrigerante"],["0F","Temperatura aria"],["10","Portata aria"],["23","Pressione rail"],["42","Tensione ECU"],["61","Coppia richiesta"],["62","Coppia effettiva"],["63","Coppia di riferimento"]],
    "turbo-values": [["70","Pressione richiesta / effettiva"],["71","Geometria variabile"],["72","Wastegate"],["74","Regime turbina"],["0B","Pressione assoluta collettore"],["33","Pressione barometrica"]],
    "throttle-values": [["6A","Farfalla aria diesel"],["6C","Comando / posizione relativa"],["11","Posizione generica OBD"],["45","Posizione relativa OBD"],["4C","Comando attuatore OBD"],["2C","Comando generico EGR"],["2D","Errore generico EGR"]]
  };
  const dtcAreas = {
    "turbo-values": new Set(["P0299", "P0234", "P2563"]),
    "throttle-values": new Set(["P0638", "P0639", "P2111", "P2112"]),
    "cal-values": new Set(["P0601", "P0602"])
  };
  const groups = {
    engine:["010C","010D","0105","0142","0104","010B","0110","010F","0123","0161","0162"],
    air:["0110","010B","0145","0111","014C","0133","010F"],
    fuel:["0106","0107","0108","0109"]
  };
  const guides = {
    maf: "A vettura ferma, registra il solo MAF per misurarne la variabilità con il massimo ritmo consentito dal collegamento.",
    cold: "Con motore freddo, a vettura ferma, collega a quadro acceso. Avvia il profilo prima di accendere il motore.",
    idle: "Per un confronto, lascia il motore al minimo con vettura ferma e annota temperatura e utenze attive.",
    drive: "Imposta il monitor guasti e avvia il profilo prima di partire. La registrazione si chiude dopo 15 minuti. Consulta i risultati a veicolo fermo.",
  };
  let intakeReport = null, analyzedTrace = "", loadedTrace = null, comparisonContext = "";
  function relatedCodes(region, ecu, page) {
    const linked = [];
    for (const [service,kind] of [["03","memorizzato"],["07","pendente"],["0A","permanente"],["0202","freeze frame 00"]]) {
      const observed = page?.fault_history?.latest[service];
      const sample = observed ? {codes:observed.value, utc:observed.utc} : page?.readings[service];
      for (const dtc of sample?.codes || sample?.freeze_dtc || []) {
        const label = dtcAreas[region]?.has(dtc) && (page.descriptions?.[dtc] || "Codice del fermo immagine");
        if (label) linked.push(tile(dtc + " · " + kind, label, ecu + " · " + time(sample.utc)));
      }
    }
    return linked;
  }

  function element(tag, text, cls) {
    const n = document.createElement(tag);
    n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function tile(label, content, source, absent=false) {
    const node = element("div", "", "live-value" + (absent ? " absent" : ""));
    node.append(element("span", label), element("strong", content), element("small", source));
    return node;
  }
  function selectOptions(id, choices, empty) {
    const select = $(id);
    const previous = select.value;
    const ids = choices.map(c => c[0]).join(",");
    if (select.dataset.options !== ids) {
      select.dataset.options = ids;
      select.replaceChildren(...(choices.length ? choices : [["",empty]]).map(([v,t]) => option(v,t)));
      if (choices.some(([v]) => v === previous)) select.value = previous;
    }
  }
  function renderMetrics(ecu, page) {
    $("mixture-panel").hidden = !metrics["mixture-values"].some(([pid]) => page?.supported?.["01"]?.includes(pid));
    for (const [region, entries] of Object.entries(metrics)) {
      const tiles = [];
      for (const [pid, label] of entries) {
        if (region === "mixture-values" && !page?.supported?.["01"]?.includes(pid)) continue;
        const sample = page?.readings["01" + pid];
        const src = (ecu ? ecu + " · " : "") + "PID " + pid;
        if (sample?.quality === "valido" && sample.signals?.length) {
          const recent = current.ecu_connected && (Date.now() - Date.parse(sample.utc)) <= 15000;
          for (const s of sample.signals) {
            const v = typeof s.value === "number" ? fmt(s.value) : String(s.value);
            tiles.push(tile(s.label, v + (s.unit ? " " + s.unit : ""), src + " · " + time(sample.utc) +
              (recent ? "" : " · ultimo campione") + (s.quality ? " · " + s.quality : ""), !recent || !!s.quality));
          }
        } else {
          const detail = sample?.reason || (sample ? "Canali non disponibili" :
            !page ? "In attesa della ECU" : page.supported["01"]?.includes(pid) ? "In attesa di lettura" : "Non dichiarato");
          tiles.push(tile(label, "—", src + " · " + detail, true));
        }
      }
      $(region).replaceChildren(...relatedCodes(region, ecu, page), ...tiles);
    }
  }
  function renderCalibration(ecu, page) {
    const labels = [["0902","VIN"],["0904","CAL ID"],["0906","CVN"],["090A","Nome centralina"]];
    $("cal-values").replaceChildren(...labels.map(([key,label]) => {
      const sample = page?.readings[key];
      return tile(label, sample?.records?.join(" · ") || "—",
        sample?.quality === "valido" ? ecu + " · " + time(sample.utc) : sample?.reason || "In attesa di identificazione", !sample?.records);
    }), ...relatedCodes("cal-values", ecu, page));
    const identity = [current.trace, ecu].join("/");
    if (identity !== comparisonContext) {
      comparisonContext = identity;
      $("pilot-compare").checked = false;
    }
    $("live-firmware").hidden = !state.pilot || !$("pilot-compare").checked;
    if ($("live-firmware").hidden) return;
    if (!audit) {
      $("live-firmware").textContent = auditProblem || (auditLoading ? "Verifica degli hash in corso…" : "Audit in attesa.");
      return;
    }
    const files = Object.values(audit.files), matrix = audit.difference_matrix_bytes;
    const text = ["Firmware verificati con SHA-256: " + files.filter(f => f.hash_matches_manifest).length + "/" + files.length + ".",
      "Differenze OBD: base → Stage 1 " + fmt(matrix.OBD_VR.OBD_STAGE1) + " byte, Stage 1 → DPF_EGR " +
        fmt(matrix.OBD_STAGE1.OBD_DPF_EGR) + " byte, base → DPF_EGR " + fmt(matrix.OBD_VR.OBD_DPF_EGR) + " byte. OBD / Bench omologhi: " +
        [matrix.OBD_VR.BENCH_NR,matrix.OBD_STAGE1.BENCH_STAGE1,matrix.OBD_DPF_EGR.BENCH_DPF_EGR].map(fmt).join(" / ") + " byte."];
    const shared = Object.keys(files[0].identifiers).filter(id => files.every(f => f.identifiers[id]?.count > 0));
    if (shared.length) text.push("Stringhe presenti in tutti e sei i file: " + shared.join(", ") + ".");
    const ids = page?.readings["0904"]?.records || [];
    for (const id of ids) {
      const matches = Object.entries(audit.files).filter(([,f]) => f.identifiers[id]?.count > 0).map(([name]) => name);
      const zero = /^\d{7}$/.test(id) ? "0" + id : null;
      const padded = zero ? Object.entries(audit.files).filter(([,f]) => f.identifiers[zero]?.count > 0).map(([name]) => name) : [];
      text.push("CAL ID «" + id + "» · " + (matches.length ? "stringa censita in " + matches.join(", ") :
        padded.length ? "forma con zero iniziale " + zero + " censita in " + padded.join(", ") : "nessuna corrispondenza tra le stringhe censite") + ".");
    }
    text.push("Per attribuire il file installato serve un riferimento verificato per CAL ID e CVN.");
    $("live-firmware").textContent = text.join(" ");
  }
  function renderObservations(ecu, page) {
    const readings = page?.readings || {};
    window.miniFaults.show({ecu, page, vehicle:current.vehicle, snapshot:current.snapshot, running:current.running,
      poll:current.poll, capture:current.capture, connected:current.ecu_connected, ecus:current.ecus});
    const rows = [];
    $("live-readiness").replaceChildren(...(page?.monitor_status || []).map(m =>
      tile(m.monitor, m.dalla_cancellazione, "Ciclo corrente · " + m.ciclo_corrente)));
    for (const [key,r] of Object.entries(readings).sort()) {
      if (!(r.readiness || ((key.startsWith("02") || key.startsWith("06")) && !r.supports))) continue;
      const title = (r.readiness ? "Readiness" : key.startsWith("02") ? "Freeze frame 00" : "Test monitor") + " · " + key;
      let output;
      if (r.quality !== "valido") output = r.reason;
      else if (r.readiness) {
        const t = r.readiness;
        output = t.accensione + ("MIL" in t ? " · MIL " + (t.MIL ? "accesa" : "spenta") + " · DTC " + t.DTC_memorizzati : "");
      } else if (r.freeze_dtc) output = r.freeze_dtc.join(", ") || "Nessun fermo immagine associato.";
      else if (r.signals?.length) output = r.signals.map(s => s.label + " " + s.value + " " + s.unit).join(", ");
      else output = r.test ? JSON.stringify(r.test) : r.raw;
      rows.push(tile(title, output, ecu + " · " + time(r.utc), r.quality !== "valido"));
    }
    $("live-monitors").replaceChildren(...(rows.length ? rows : [element("p", "Nessun record disponibile.")]));
    $("live-raw").textContent = page ? JSON.stringify({supported:page.supported, readings:page.readings}, null, 2) :
      "In attesa della prima risposta.";
  }
  function trendLine(canvas, samples, lower, upper, start, end) {
    const scale = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    ctx.strokeStyle = "#d1dfd7";
    for (const y of [5, h/2, h-5]) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#15715d";
    ctx.fillStyle = "#15715d";
    let previous;
    for (const [t, value] of samples) {
      if (value == null || t < start) { previous = null; continue; }
      const x = 2 + (t - start) / Math.max(1, end - start) * (w - 4);
      const y = upper === lower ? h/2 : h-5 - (value - lower) / (upper - lower) * (h-10);
      if (previous && t >= previous.t && t - previous.t <= 15000) {
        ctx.beginPath(); ctx.moveTo(previous.x, previous.y); ctx.lineTo(x, y); ctx.stroke();
      }
      ctx.beginPath(); ctx.arc(x, y, 1.8, 0, Math.PI * 2); ctx.fill();
      previous = {x, y, t};
    }
  }
  function renderTrends() {
    const source = $("live-ecu").value;
    const trends = current?.ecus[source]?.trends || {};
    const select = $("trend-group");
    const available = name => groups[name].some(k => trends[k]);
    for (const option of select.options) option.disabled = !available(option.value);
    if (!available(select.value)) select.value = Object.keys(groups).find(available) || "engine";
    const keys = groups[select.value].filter(k => trends[k]).slice(0,4);
    $("live-trends").hidden = !keys.length;
    if (!keys.length) { $("trend-grid").replaceChildren(); return; }
    const figures = keys.map(key => {
      const {label, unit, samples} = trends[key];
      const figure = element("figure", "");
      const canvas = element("canvas", "");
      canvas.setAttribute("aria-label", label);
      const last = samples.at(-1);
      const value = Number.isFinite(last[1]) ? fmt(last[1]) + " " + unit : "—";
      const stale = current.ecu_connected && Date.now() - Date.parse(last[0]) > 15000;
      figure.append(element("figcaption", label), element("strong", value), canvas,
        element("small", key + " · " + time(last[0]) + (stale ? " · ultimo campione" : "")));
      return {figure, canvas, samples:samples.map(([stamp, v]) => [Date.parse(stamp), v])};
    });
    $("trend-grid").replaceChildren(...figures.map(s => s.figure));
    const times = figures.flatMap(item => item.samples.map(p => p[0]));
    const end = Math.max(...times), start = Math.max(end - 60000, Math.min(...times));
    for (const {figure, canvas, samples} of figures) {
      const valid = samples.filter(([t,v]) => t >= start && Number.isFinite(v));
      if (!valid.length) { figure.append(element("small", "Nessuna misura valida nella finestra")); continue; }
      const values = valid.map(p => p[1]);
      const lo = Math.min(...values), hi = Math.max(...values);
      const duration = (valid.at(-1)[0] - valid[0][0]) / 1000;
      const rate = duration > 0 ? " · " + fmt((valid.length-1) / duration) + " Hz" : "";
      figure.append(element("small", "Min " + fmt(lo) + " · Max " + fmt(hi) + rate));
      trendLine(canvas, samples, lo, hi, start, end);
    }
    $("trend-time").textContent = "ECU " + source + " · " + time(start) + " – " + time(end) +
      " · Scale verticali indipendenti" + (current.ecu_connected ? "" : " · Sessione conclusa");
  }
  function renderWatch(ecu, page) {
    const ids = page?.watchable || [];
    selectOptions("watch-choice", ids.map(n => {
      const hex = n.toString(16).toUpperCase().padStart(2, "0");
      const label = Object.values(metrics).flat().find(item => item[0] === hex)?.[1];
      return [String(n), "PID " + hex + (label ? " · " + label : "")];
    }), "In attesa dei PID supportati");
    $("watch-start").disabled = pending || !current.ecu_connected || !!current.capture || !ids.length;
    const watch = current.watch;
    const key = [current.trace, ecu, watch?.source, watch?.pid].join("/");
    if (chartKey !== key) { chartKey = key; points = []; lastStamp = ""; }
    const hex = watch?.pid.toString(16).toUpperCase().padStart(2, "0");
    const r = watch?.source === ecu ? page?.readings["01" + hex] : null;
    const numeric = (r?.signals || []).filter(s => typeof s.value === "number" && !s.quality);
    if (r && lastStamp !== r.utc) {
      lastStamp = r.utc;
      points.push({utc:Date.parse(r.utc), values:numeric});
      if (points.length > 90) points.shift();
    }
    $("watch-values").replaceChildren(...(r ? [tile("PID " + hex,
      r.reason || r.signals?.map(s => s.label + " " + (typeof s.value === "number" ? fmt(s.value) : s.value) + " " + s.unit + (s.quality ? " · " + s.quality : "")).join(" · ") || r.raw || JSON.stringify(r.readiness || r.freeze_dtc),
      ecu + " · " + time(r.utc) + (current.ecu_connected ? "" : " · ultimo campione"))] : []));
    const fields = points.flatMap(p => p.values.map(v => v.label));
    selectOptions("watch-series", [...new Set(fields)].map(s => [s,s]), "");
    $("watch-series-label").hidden = !fields.length;
    drawTrend();
  }
  function drawTrend() {
    const name = $("watch-series").value, canvas = $("watch-chart");
    const series = points.map(p => ({t:p.utc, sample:p.values.find(v => v.label === name)}));
    const values = series.filter(p => p.sample);
    canvas.hidden = values.length < 2;
    $("watch-caption").textContent = "";
    if (canvas.hidden || !canvas.clientWidth) return;
    canvas.width = canvas.clientWidth * (window.devicePixelRatio || 1);
    canvas.height = 180 * (window.devicePixelRatio || 1);
    const ctx = canvas.getContext("2d"), w = canvas.width, h = canvas.height, pad = 14;
    const lo = Math.min(...values.map(p => p.sample.value)), hi = Math.max(...values.map(p => p.sample.value));
    const start = series[0].t, duration = Math.max(1, series.at(-1).t - start);
    ctx.strokeStyle = "#245fe5"; ctx.lineWidth = 2 * (window.devicePixelRatio || 1); ctx.beginPath();
    let previous = null;
    for (const p of series) {
      if (!p.sample) { previous = null; continue; }
      const x = pad + (w - 2*pad)*(p.t-start)/duration;
      const y = hi === lo ? h/2 : h-pad-(h-2*pad)*(p.sample.value-lo)/(hi-lo);
      if (previous !== null && p.t - previous < 15000) ctx.lineTo(x,y); else ctx.moveTo(x,y);
      previous = p.t;
    }
    ctx.stroke();
    $("watch-caption").textContent = values.length + " campioni visualizzati · " + fmt(duration/1000) + " s · minimo " +
      fmt(lo) + " / massimo " + fmt(hi) + " " + values[0].sample.unit;
  }
  async function loadTraces() {
    try {
      const traces = await api("/api/live/traces");
      selectOptions("intake-trace", traces.map(row => [row.id,
        new Date(row.modified * 1000).toLocaleString("it-IT") + " · " + row.id.slice(0, 8)]), "Nessuna registrazione");
      if (current?.trace && traces.some(row => row.id === current.trace) && loadedTrace !== current.trace) {
        $("intake-trace").value = current.trace;
        loadedTrace = current.trace;
      }
    } catch (e) { message(e.message, true); }
  }
  async function analyzeTrace() {
    const id = $("intake-trace").value;
    if (!id) return;
    try {
      intakeReport = await api("/api/live/analysis?id=" + encodeURIComponent(id));
      analyzedTrace = id;
      $("intake-analysis").dataset.trace = id;
      $("external-confirm").checked = false;
      selectOptions("intake-ecu", Object.keys(intakeReport.ecus).map(ecu => [ecu, "ECU " + ecu]), "Nessuna risposta valida");
      renderIntakeReport();
    } catch (e) { message(e.message, true); }
  }
  function renderIntakeReport() {
    const source = $("intake-ecu").value;
    const item = intakeReport?.ecus[source];
    $("intake-analysis").hidden = !intakeReport;
    $("intake-export").hidden = !intakeReport;
    if (!intakeReport) return;
    $("intake-export").href = "/api/live/analysis?format=json&id=" + encodeURIComponent(analyzedTrace);
    const box = $("intake-report");
    box.replaceChildren(element("p", intakeReport.records + " righe analizzate da ELM/OBD · " +
      (intakeReport.closed ? "Registrazione chiusa" : "Registrazione senza evento finale")));
    if (!item) return;
    const stats = item.series_stats["10"];
    if (stats) box.append(tile("MAF dalla traccia", fmt(stats.min) + "–" + fmt(stats.max) + " g/s",
      stats.count + " campioni · media " + fmt(stats.hz) + " Hz"));
    if (item.capture?.series_stats["10"]) {
      const captureMaf = item.capture.series_stats["10"];
      box.append(tile("MAF nel profilo", fmt(captureMaf.hz) + " Hz", captureMaf.count + " campioni"));
    }
    const variability = item.capture?.maf_variability || item.maf_variability;
    if (variability) {
      const period = variability.candidate_period;
      box.append(tile("Variabilità MAF", variability.jump_count + " salti oltre " +
        fmt(variability.jump_threshold_g_s) + " g/s · " + variability.spike_count + " picchi isolati",
        "Intervallo mediano " + fmt(variability.interval_median_s) + " s · P95 " +
        fmt(variability.interval_p95_s) + " s · " + variability.gaps_over_2x + " intervalli oltre 2× la mediana"));
      if (variability.largest_steps.length) {
        const event = variability.largest_steps[0];
        box.append(element("p", "Variazione più ampia tra due campioni vicini · " + fmt(event.delta_g_s) +
          " g/s in " + fmt(event.dt_s) + " s", "small muted"));
      }
      box.append(element("p", (period ? "Periodo candidato di " + fmt(period.seconds) + " s · " : "") +
        variability.period_note, "small muted"));
    }
    const aligned = item.capture?.alignment || item.alignment;
    const names = {"0B":"MAP", "0C":"RPM", "45":"Farfalla relativa", "11":"Farfalla generica",
      "05":"Refrigerante", "0D":"Velocità", "0F":"Aria aspirata", "2C":"Comando EGR", "2D":"Errore EGR"};
    box.append(element("p", "Associazione temporale rispetto al MAF, ±" + fmt(aligned.tolerance_s) +
      " s. Δt negativo se il campione precede il MAF.", "small muted"));
    for (const [pid, result] of Object.entries(aligned.pairs)) {
      box.append(element("p", names[pid] + " · " + result.pairs + " coppie · Pearson " + fmt(result.pearson), "small"));
    }
    if (aligned.rows.length) {
      box.append(intakePlot(aligned));
      const table = document.createElement("table");
      const head = document.createElement("tr");
      const fields = ["0B","0C",aligned.throttle_pid];
      head.append(...["Tempo (s)", "MAF (g/s)", "MAP (kPa assoluti)", "RPM", names[aligned.throttle_pid] + " (%)"].map(h => element("th", h)));
      table.createTHead().append(head);
      const body = table.createTBody();
      for (const row of aligned.rows.slice(-15)) {
        const tr = body.insertRow();
        tr.append(element("td", fmt(row.t)), element("td", fmt(row["10"])));
        for (const pid of fields) tr.append(element("td", pid in row ? fmt(row[pid]) + " (Δt " + fmt(row.dt_s[pid]) + " s)" : "—"));
      }
      const details = document.createElement("details");
      details.append(element("summary", "Ultimi campioni allineati"), table);
      box.append(details);
    }
    for (const finding of item.findings) {
      const entry = element("div", "", "info");
      entry.append(element("strong", finding.title), element("p", finding.evidence),
        element("p", "Ipotesi · " + finding.hypothesis), element("p", "Verifica · " + finding.verify));
      box.append(entry);
    }
  }
  function intakePlot(aligned) {
    const grid = element("div", "", "intake-plots");
    const first = aligned.rows[0].t, last = aligned.rows.at(-1).t;
    const span = Math.max(last - first, 1);
    for (const [pid, label] of [["10","MAF (g/s)"],["0B","MAP (kPa assoluti)"],["0C","Regime (rpm)"],
      [aligned.throttle_pid,"Farfalla PID " + aligned.throttle_pid + " (%)"]]) {
      const observed = aligned.rows.filter(row => Number.isFinite(row[pid]));
      if (!observed.length) continue;
      const min = Math.min(...observed.map(row => row[pid])), max = Math.max(...observed.map(row => row[pid]));
      const figure = element("figure", "", "intake-plot");
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 640 64");
      svg.setAttribute("aria-hidden", "true");
      for (const row of observed) {
        const dot = document.createElementNS(svg.namespaceURI, "circle");
        dot.setAttribute("cx", 5 + 630*(row.t-first)/span);
        dot.setAttribute("cy", min === max ? 32 : 58 - 52*(row[pid]-min)/(max-min));
        dot.setAttribute("r", "2");
        svg.append(dot);
      }
      figure.append(element("figcaption", label + " · " + fmt(min) + "–" + fmt(max)), svg);
      grid.append(figure);
    }
    return grid;
  }
  function render() {
    if (!current) return;
    $("live-status").textContent = current.message;
    $("live-status").classList.toggle("live-error", current.phase === "error" || current.phase === "missing");
    $("side-live").textContent = current.ecu_connected ? "Letture OBD in corso" : current.running ? "Connessione in corso" : "Veepeak scollegato";
    const offline = window.miniVehicleProfile.offline();
    $("live-connect").disabled = pending || current.running || offline;
    $("live-intro").hidden = !!current.ecu_connected;
    $("home-link").textContent = current.ecu_connected ? "Collegato" : current.running ? "Connessione…" : "Scollegato";
    $("home-responders").textContent = current.ecu_connected ? String(Object.keys(current.ecus).length) : "In attesa";
    $("live-stop").disabled = pending || !current.running || current.phase === "stopping";
    $("live-snapshot").disabled = pending || !current.ecu_connected || ["in corso","in coda"].includes(current.snapshot);
    $("live-link").textContent = [current.adapter, current.protocol, current.voltage ? "Tensione all’adattatore " + current.voltage : null].filter(Boolean).join(" · ");
    $("live-scan").textContent = current.trace ? "Lettura standard: " + current.snapshot + " · registrazione locale in user_data/veepeak" : "";
    $("live-trace").hidden = !current.trace;
    if (current.trace) $("live-trace").href = "/api/live/trace?id=" + encodeURIComponent(current.trace);
    $("device-label").hidden = current.phase !== "choose";
    selectOptions("device-choice", current.devices.map(d => [d.id, d.name + " · " + d.id]), "");
    selectOptions("live-ecu", Object.keys(current.ecus).sort().map(id => [id, "ECU " + id]), "In attesa di una ECU");
    const ecu = $("live-ecu").value, page = current.ecus[ecu];
    const supported = page?.supported?.["01"] || [];
    const capture = current.capture;
    const driving = $("capture-profile").value === "drive";
    const available = driving ? supported.some(pid => ["0C","0D","10","0B","45","11","04","05","33","42","06","07","08","09"].includes(pid)) : supported.includes("10");
    $("capture-start").disabled = pending || !current.ecu_connected || !available ||
      !!capture || ["in corso","in coda"].includes(current.snapshot);
    if (capture) $("live-snapshot").disabled = true;
    $("live-faults").disabled = $("live-snapshot").disabled || offline;
    $("capture-status").textContent = capture ? "Profilo " + capture.status + " · " + capture.source +
      (capture.status === "in corso" ? " · " + capture.remaining + " s rimanenti" : "") : "";
    $("intake-capabilities").textContent = page ?
      "ECU " + ecu + " · PID dichiarati per aria e sovralimentazione: " +
      (["10","0B","33","11","45","4C","6A","6C","70","71","72","74"].filter(pid => supported.includes(pid)).join(", ") || "nessuno") +
      ". I segnali specifici del costruttore richiedono una definizione verificata." : "In attesa dei PID dichiarati dalla centralina.";
    if (page?.voltage_warning) $("live-link").textContent += " · Misura adattatore discordante dalla tensione ECU (" + fmt(page.voltage_warning.ecu) + " V)";
    $("live-csv").hidden = !current.trace || !Object.values(page?.readings || {}).some(r => r.signals?.some(s => typeof s.value === "number" && !s.quality));
    if (!$("live-csv").hidden) $("live-csv").href = "/api/live/csv?id=" + encodeURIComponent(current.trace) + "&ecu=" + encodeURIComponent(ecu);
    renderMetrics(ecu, page);
    renderCalibration(ecu, page);
    renderObservations(ecu, page);
    renderTrends();
    renderWatch(ecu, page);
    document.dispatchEvent(new CustomEvent("mini-live-status", {detail:current}));
  }
  async function loadAudit() {
    if (!state.pilot || !$("pilot-compare").checked || audit || auditLoading) return;
    auditLoading = true;
    try { audit = await api("/api/firmware"); }
    catch (e) { auditProblem = "Audit non disponibile. " + e.message; }
    finally { auditLoading = false; render(); }
  }
  function schedule() {
    clearTimeout(timer);
    if (current?.running || $("live").classList.contains("active")) timer = setTimeout(refresh, 1200);
  }
  async function refresh() {
    if (pending) return;
    const order = ++sequence;
    try {
      const fresh = await api("/api/live");
      if (order === sequence) current = fresh;
    } catch (e) {
      if (order === sequence && current) current = {...current, phase:"error", ecu_connected:false, running:false, message:"Server locale non raggiungibile. " + e.message};
    } finally { if (order === sequence) { render(); schedule(); } }
  }
  async function action(name, options) {
    if (pending) return;
    pending = true;
    ++sequence;
    clearTimeout(timer);
    try {
      render();
      if (!state.token) state.token = (await api("/api/bootstrap")).token;
      const device = current?.phase === "choose" ? $("device-choice").value : null;
      const body = name === "poll" ? options :
        name === "watch" ? {source:$("live-ecu").value, pid:Number($("watch-choice").value)} :
        name === "capture" ? {source:$("live-ecu").value, profile:$("capture-profile").value} :
        name === "connect" ? {vehicle:window.miniVehicleProfile.read(), ...(device ? {device} : {})} : {};
      current = await post("/api/live/" + name, body);
    } catch (e) { message(e.message, true); }
    finally { pending = false; render(); schedule(); }
  }
  $("overview-live").onclick = () => {
    if (window.miniVehicleProfile.offline()) { view("sessions"); return; }
    view("live"); loadAudit(); loadTraces(); action("connect");
  };
  $("overview-faults").onclick = () => {
    view("live"); refresh();
    if (window.miniVehicleProfile.offline()) $("fault-history").open = true;
    $("faults-panel").focus();
    $("faults-panel").scrollIntoView({block:"start"});
  };
  document.addEventListener("mini-profile-change", render);
  document.querySelector(".nav[data-view='live']").addEventListener("click", () => { refresh(); loadAudit(); loadTraces(); });
  $("live-connect").onclick = () => action("connect");
  $("live-stop").onclick = () => action("stop");
  $("live-snapshot").onclick = () => action("snapshot");
  $("live-faults").onclick = () => action("faults");
  $("trend-group").onchange = renderTrends;
  window.addEventListener("resize", renderTrends);
  $("fault-interval").onchange = e => action("poll", {seconds:Number(e.target.value)});
  $("watch-start").onclick = () => action("watch");
  $("watch-series").onchange = drawTrend;
  $("live-ecu").onchange = () => { $("fault-filter").value = ""; render(); };
  $("capture-profile").onchange = () => {
    $("capture-guide").textContent = guides[$("capture-profile").value];
    render();
  };
  $("capture-profile").onchange();
  $("capture-start").onclick = () => action("capture");
  $("intake-analyze").onclick = analyzeTrace;
  $("intake-trace").onfocus = loadTraces;
  $("intake-ecu").onchange = renderIntakeReport;
  $("live-audit").onclick = () => $("overview-audit").click();
  $("pilot-compare").onchange = () => { loadAudit(); render(); };
  refresh();
})();
