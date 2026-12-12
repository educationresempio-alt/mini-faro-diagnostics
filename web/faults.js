"use strict";

(() => {
  const services = [["03", "Memorizzati"], ["07", "Pendenti"], ["0A", "Permanenti"]];
  const categories = {P:"Propulsore", B:"Carrozzeria", C:"Telaio", U:"Comunicazione"};
  let latest = null;
  let traces = [];
  let sequence = 0;
  const at = utc => utc ? new Date(utc).toLocaleString("it-IT") : "";
  const node = (tag, text, cls) => {
    const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; return el;
  };
  function badge(status) {
    const valid = Array.isArray(status.codes) && status.quality === "valido";
    const box = node("div", "", "live-value" + (valid ? "" : " absent"));
    const text = status.quality === "non previsto" ? "Non previsto" : "Non disponibile";
    if (valid && status.codes.length) box.classList.add("with-faults");
    box.append(node("span", status.label), node("strong", valid ? status.codes.length + (status.codes.length === 1 ? " codice" : " codici") : text),
      node("small", ["Servizio " + status.service, status.reason, at(status.utc)].filter(Boolean).join(" · ")));
    return box;
  }
  function codeRows(statuses, known = {}) {
    const rows = [];
    for (const s of statuses) {
      if (!Array.isArray(s.codes) || s.quality !== "valido") continue;
      for (const code of s.codes) {
        const row = node("div", "", "dtc-entry");
        row.append(node("strong", code), node("span", known[code] || "Descrizione da verificare per la variante"),
          node("small", [s.label, categories[code[0]], at(s.utc)].filter(Boolean).join(" · ")));
        rows.push(row);
      }
    }
    return rows;
  }
  function observationRows(observations) {
    return (observations || []).map(note => {
      const box = node("div", "", "fault-alert");
      box.append(node("strong", note.title), node("p", note.evidence + " " + note.check), node("small", at(note.utc)));
      return box;
    });
  }
  function comparisonRows(diff) {
    if (!diff) return [];
    const mil = state => state == null ? "indisponibile" : state ? "accesa" : "spenta";
    const rows = [node("h3", "Confronto · " + at(diff.before) + " → " + at(diff.after)),
      node("p", "Spia motore " + mil(diff.mil_before) + " → " + mil(diff.mil_after))];
    for (const row of diff.changes) {
      const parts = [];
      if (!row.comparable) parts.push("Confronto indisponibile per questa memoria");
      else {
        if (row.added.length) parts.push("Comparsi " + row.added.join(", "));
        if (row.repeated.length) parts.push("Ripetuti " + row.repeated.join(", "));
        if (row.missing.length) parts.push("Non più riportati " + row.missing.join(", "));
        if (!parts.length) parts.push("Zero codici in entrambe le letture");
      }
      rows.push(node("p", row.label + " · " + parts.join(" · ")));
    }
    return rows;
  }

  function printLink(id, jsonLink) {
    const link = $(id);
    link.hidden = jsonLink.hidden;
    if (link.hidden) link.removeAttribute("href");
    else {
      const url = new URL(jsonLink.href);
      url.searchParams.set("format", "html");
      link.href = url.href;
    }
  }

  function selectResponder(source) {
    view("live");
    $("fault-filter").value = "";
    $("live-ecu").value = source;
    $("live-ecu").dispatchEvent(new Event("change"));
    $("faults-panel").scrollIntoView({block:"start"});
  }

  function showResponders({ecus, ecu, connected}) {
    const box = $("ecu-summary");
    const ids = Object.keys(ecus || {}).sort();
    box.hidden = ids.length < 2;
    if (box.dataset.sources !== ids.join(",")) {
      box.dataset.sources = ids.join(",");
      box.replaceChildren(...ids.map(source => {
        const button = node("button", "", "ecu-item");
        button.onclick = () => selectResponder(source);
        button.append(node("strong", "ECU " + source), node("small", ""));
        return button;
      }));
    }
    let newest = null;
    ids.forEach((source, i) => {
      const history = ecus[source].fault_history;
      const valid = services.map(([key]) => history?.latest[key]?.value).filter(Array.isArray);
      const codes = [...new Set(valid.flat())];
      const mil = history?.latest["0101"]?.value?.mil;
      const total = source.startsWith("OBD-") ? 2 : 3;
      const button = box.children[i];
      button.setAttribute("aria-pressed", String(ecu === source));
      button.classList.toggle("attention", !!codes.length || mil === true);
      button.lastChild.textContent = [valid.length + "/" + total + " memorie lette",
        codes.length ? codes.join(", ") : valid.length ? "0 codici letti" : "Dati assenti",
        mil == null ? "" : mil ? "MIL accesa" : "MIL spenta"].filter(Boolean).join(" · ");
      const event = [...(history?.events || [])].reverse().find(e => e.kind === "change" ||
        (e.kind === "recovered" && JSON.stringify(e.value) !== JSON.stringify(e.previous)));
      if (event && (!newest || event.utc > newest.event.utc)) newest = {source, event};
    });
    const notice = $("live-notice");
    notice.hidden = !connected || !newest;
    if (!notice.hidden) {
      const {source, event} = newest;
      const detail = event.service === "0101" ? "Stato spia o conteggio variato" :
        services.find(([key]) => key === event.service)[1] + " · " + (event.value.join(", ") || "0 codici");
      const text = "ECU " + source + " · " + detail + " · " + at(event.utc) + " →";
      if (notice.textContent !== text) notice.textContent = text;
      notice.onclick = () => selectResponder(source);
    }
  }
  function caseRows(cases) {
    return (cases || []).map(item => {
      const box = node("article", "", "diagnostic-case");
      box.append(node("strong", item.system), node("p", "Evidenze · " + Object.entries(item.evidence)
        .map(([code, observations]) => code + " (" + observations.map(o => o.service).join(", ") + ")").join(" · ")));
      if (item.freeze_codes.length) {
        const values = item.freeze_fields.flatMap(f => f.signals.map(s => s.label + " " + s.value + " " + s.unit));
        box.append(node("p", "Fermo immagine " + item.freeze_codes.join(", ") + (values.length ? " · " + values.join(" · ") : "")));
      }
      if (item.hypotheses.length) box.append(node("p", "Ipotesi da verificare · " + item.hypotheses.join(" / ")));
      const checks = node("ol", "");
      checks.append(...item.checks.map(text => node("li", text)));
      box.append(node("small", "Controlli in ordine", "muted"), checks);
      return box;
    });
  }
  function eventRows(history) {
    const names = {baseline:"Prima lettura valida", change:"Variazione", unavailable:"Dato indisponibile", recovered:"Risposta ripresa"};
    return [...(history?.events || [])].reverse().slice(0, 12).map(e => {
      const li = node("li", "", "event-" + e.kind);
      const label = services.find(([key]) => key === e.service)?.[1] || "Spia motore";
      li.append(node("strong", names[e.kind] + " · " + label), node("time", at(e.utc)));
      let reading;
      if (e.value === null) reading = e.reason || "Nessuna risposta valida";
      else if (e.service === "0101") reading = "MIL " + (e.value.mil ? "accesa" : "spenta") + " · " + e.value.stored_count + " memorizzati dichiarati";
      else reading = e.value.join(", ") || "0 codici";
      if (e.added?.length) reading += " · Comparsi: " + e.added.join(", ");
      if (e.removed?.length) reading += " · Non più riportati: " + e.removed.join(", ");
      li.append(node("p", reading));
      if (e.context?.length) li.append(node("small", "Campioni precedenti · " + e.context.map(s =>
        s.label + " " + Number(s.value.toFixed(2)).toLocaleString("it-IT") + " " + s.unit +
        " (" + s.age_s.toLocaleString("it-IT") + " s prima)").join(" · ")));
      return li;
    });
  }
  function renderLive() {
    const {snapshot, ecu, page, vehicle, running, poll, capture, connected} = latest || {};
    if (latest) showResponders(latest);
    const readings = page?.readings || {};
    const history = page?.fault_history;
    const statuses = services.map(([service,label]) => {
      const row = history?.latest?.[service];
      if (service === "0A" && ecu?.startsWith("OBD-")) return {service, label, quality:"non previsto", reason:"Riservato al profilo CAN"};
      return row ? {service, label, codes:row.value, quality:row.quality, reason:row.reason, utc:row.utc} :
        {service, label, ...readings[service]};
    });
    $("live-dtc").replaceChildren(...statuses.map(badge));
    const filter = $("fault-filter").value;
    const selected = statuses.filter(s => !filter || s.service === filter);
    const rows = codeRows(selected, page?.descriptions);
    const validCount = selected.filter(s => s.quality === "valido").length;
    if (!rows.length) {
      const empty = validCount ? "Nessun codice nelle " + validCount + " categorie con risposta valida." :
        "In attesa di una risposta valida per gli stati selezionati.";
      rows.push(node("p", empty, "small muted"));
    }
    $("live-dtc-codes").replaceChildren(...rows);
    const mil = history?.latest?.["0101"] ? history.latest["0101"].value?.mil : readings["0101"]?.readiness?.MIL;
    const context = ecu ? [[vehicle?.make,vehicle?.model].filter(Boolean).join(" ") || "Profilo generico", "ECU " + ecu,
      running ? "Sessione aperta" : "Ultima lettura", typeof mil === "boolean" ? "Spia motore " + (mil ? "accesa" : "spenta") : "Spia motore non letta"] :
      ["Collega la vettura o apri una registrazione qui sotto."];
    $("fault-context").textContent = context.join(" · ");
    const link = $("live-dtc-report");
    link.hidden = !ecu || snapshot !== "completata";
    if (!link.hidden) link.href = "/api/live/fault-report?" + new URLSearchParams({ecu, format:"json"});
    else link.removeAttribute("href");
    printLink("scan-print", link);
    const status = !connected ? (ecu ? "Sessione conclusa" : "In attesa di connessione") :
      capture && capture.profile !== "drive" ? "Sospeso durante il profilo di acquisizione" : ["in coda","in corso"].includes(snapshot) ? "Scansione manuale in corso" :
      !poll?.seconds ? "In pausa" : poll.in_progress ? "Interrogazione in corso" : "Attivo";
    $("poll-status").textContent = [status, poll?.finished_utc && "Ultimo ciclo " + at(poll.finished_utc),
      poll?.period_s != null && "Periodo misurato " + poll.period_s.toLocaleString("it-IT") + " s"].filter(Boolean).join(" · ");
    const interval = $("fault-interval");
    interval.disabled = !connected;
    interval.value = String(poll?.seconds ?? 15);
    $("live-observations").replaceChildren(...observationRows(page?.observations));
    const cases = (page?.assessment || []).map(item => {
      if (!filter) return item;
      const evidence = {};
      for (const [code, entries] of Object.entries(item.evidence)) {
        const kept = entries.filter(o => o.service === filter);
        if (kept.length) evidence[code] = kept;
      }
      return {...item, evidence, freeze_codes:item.freeze_codes.filter(code => code in evidence)};
    }).filter(item => Object.keys(item.evidence).length);
    $("fault-assessment").replaceChildren(...caseRows(cases));
    const count = history?.total_events || 0;
    $("timeline-count").textContent = count ? "Ultime " + Math.min(count, 12) + " di " + count + " osservazioni e variazioni per questa ECU." :
      "Le variazioni appariranno alla prima risposta della centralina.";
    $("fault-events").replaceChildren(...eventRows(history));
    const change = [...(history?.events || [])].reverse().find(e => e.kind === "change" ||
      (e.kind === "recovered" && JSON.stringify(e.value) !== JSON.stringify(e.previous)));
    const alert = $("fault-alert");
    alert.hidden = !change;
    if (change) {
      const detail = change.service === "0101" ? "MIL " + (change.value.mil ? "accesa" : "spenta") +
        " · " + change.value.stored_count + " codici dichiarati" :
        [change.added?.length && "Comparsi " + change.added.join(", "),
         change.removed?.length && "Non più riportati " + change.removed.join(", ")].filter(Boolean).join(" · ");
      const message = "Ultima variazione · " + detail + " · " + at(change.utc);
      if (alert.textContent !== message) alert.textContent = message;
    }
    const exportLink = $("fault-monitor-export");
    exportLink.hidden = !ecu || !count;
    if (!exportLink.hidden) exportLink.href = "/api/live/fault-report?" + new URLSearchParams({ecu, view:"monitor", format:"json"});
    else exportLink.removeAttribute("href");
    printLink("monitor-print", exportLink);
  }
  function clearArchive() {
    $("fault-replay-results").replaceChildren();
    $("fault-archive-export").hidden = true;
    $("fault-archive-export").removeAttribute("href");
    printLink("archive-print", $("fault-archive-export"));
    $("fault-replay-status").textContent = "";
  }
  function traceLabel(trace) {
    return [at(trace.modified * 1000), trace.vehicle && window.miniVehicleProfile.caption(trace.vehicle),
      trace.id.slice(0,8)].filter(Boolean).join(" · ");
  }
  function loadBaselines() {
    const selected = traces.find(t => t.id === $("fault-trace").value);
    const others = traces.filter(t => t.id !== selected?.id && t.vehicle && t.vehicle.id === selected?.vehicle?.id);
    $("fault-baseline").replaceChildren(new Option("Solo questa scansione", ""),
      ...others.map(t => new Option(traceLabel(t), t.id)));
    $("fault-baseline-field").hidden = !others.length || $("fault-archive-view").value === "monitor";
  }
  async function loadArchive() {
    const order = ++sequence;
    clearArchive();
    $("fault-replay").disabled = true;
    $("fault-source").disabled = true;
    $("fault-archive-view").disabled = true;
    $("fault-source").replaceChildren();
    $("fault-trace").replaceChildren(new Option("Scegli una registrazione", ""));
    traces = [];
    loadBaselines();
    try {
      const results = await api("/api/live/traces");
      if (sequence !== order) return;
      traces = results;
      $("fault-archive-view").disabled = false;
      $("fault-trace").append(...traces.map(t => new Option(traceLabel(t), t.id)));
      if (!traces.length) $("fault-replay-status").textContent = "Nessuna registrazione su questo PC.";
    } catch (e) { if (sequence === order) $("fault-replay-status").textContent = e.message; }
  }
  async function loadResponders() {
    const order = ++sequence;
    clearArchive();
    $("fault-source").replaceChildren();
    $("fault-replay").disabled = true;
    $("fault-source").disabled = true;
    const id = $("fault-trace").value;
    $("fault-archive-view").disabled = true;
    $("fault-baseline").disabled = true;
    loadBaselines();
    if (!id) return;
    $("fault-replay-status").textContent = "Lettura della registrazione…";
    try {
      const trace = await api("/api/live/analysis?" + new URLSearchParams({id}));
      if (sequence !== order) return;
      const sources = Object.keys(trace.ecus);
      $("fault-source").replaceChildren(...sources.map(s => new Option("ECU " + s, s)));
      $("fault-replay").disabled = $("fault-source").disabled = !sources.length;
      $("fault-replay-status").textContent = sources.length ? "" : "Nessuna ECU identificata.";
    } catch (e) { if (sequence === order) $("fault-replay-status").textContent = e.message; }
    finally {
      if (sequence === order) {
        $("fault-archive-view").disabled = false;
        $("fault-baseline").disabled = false;
      }
    }
  }
  async function replay() {
    const order = ++sequence;
    clearArchive();
    const query = new URLSearchParams({id:$("fault-trace").value, ecu:$("fault-source").value});
    const monitoring = $("fault-archive-view").value === "monitor";
    if (monitoring) query.set("view", "monitor");
    else if ($("fault-baseline").value) query.set("before", $("fault-baseline").value);
    $("fault-replay-status").textContent = "Verifica delle risposte OBD…";
    try {
      const data = await api("/api/live/fault-report?" + query);
      if (sequence !== order) return;
      const box = $("fault-replay-results");
      const summary = node("div", "", "live-values");
      summary.append(...data.statuses.map(badge));
      const freeze = data.freeze_frame_00;
      const freezeNote = Array.isArray(freeze.dtcs) ? (freeze.dtcs.join(", ") || "Nessun codice associato") : "Non disponibile";
      const log = node("ol", "", "event-log");
      log.append(...eventRows(data.history));
      box.append(summary, ...codeRows(data.statuses, data.descriptions), ...observationRows(data.observations),
        ...comparisonRows(data.comparison));
      if (!monitoring) box.append(node("p", "Fermo immagine 00 · " + freezeNote + " · " + freeze.fields.length + " parametri"));
      box.append(...caseRows(data.assessment));
      if (data.signal_findings?.length) {
        box.append(node("h3", "Segnali dell’intera registrazione"));
        for (const item of data.signal_findings) {
          const note = node("article", "", "diagnostic-case");
          note.append(node("strong", item.title), node("p", item.evidence), node("p", item.hypothesis), node("p", item.verify));
          box.append(note);
        }
      }
      box.append(node("h3", "Cronologia della registrazione"),
        node("p", (data.history?.total_events || 0) + " osservazioni e variazioni"), log);
      $("fault-replay-status").textContent = [[data.vehicle?.make,data.vehicle?.model].filter(Boolean).join(" ") || "Veicolo non annotato", "ECU " + data.ecu, data.scan].join(" · ");
      query.set("format","json");
      $("fault-archive-export").href = "/api/live/fault-report?" + query;
      $("fault-archive-export").hidden = false;
      printLink("archive-print", $("fault-archive-export"));
    } catch (e) { if (sequence === order) $("fault-replay-status").textContent = e.message; }
  }
  $("fault-history").ontoggle = () => { if ($("fault-history").open) loadArchive(); };
  $("fault-filter").onchange = renderLive;
  $("fault-trace").onchange = loadResponders;
  $("fault-source").onchange = () => { ++sequence; clearArchive(); };
  $("fault-archive-view").onchange = () => { ++sequence; clearArchive(); loadBaselines(); };
  $("fault-baseline").onchange = () => { ++sequence; clearArchive(); };
  $("fault-replay").onclick = replay;
  window.miniFaults = Object.freeze({show: data => { latest = data; renderLive(); }});
})();
