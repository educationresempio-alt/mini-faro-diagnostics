"use strict";

(() => {
  const services = [["03", "Memorizzati"], ["07", "Pendenti"], ["0A", "Permanenti"]];
  const categories = {P:"Propulsore", B:"Carrozzeria", C:"Telaio", U:"Comunicazione"};
  const known = {
    P0299:"Sovralimentazione insufficiente", P0234:"Sovralimentazione eccessiva",
    P2563:"Segnale di posizione della regolazione turbo fuori intervallo o incoerente",
    P0638:"Regolazione farfalla banco 1, intervallo o prestazioni", P0639:"Regolazione farfalla banco 2, intervallo o prestazioni",
    P2111:"Farfalla indicata bloccata aperta", P2112:"Farfalla indicata bloccata chiusa",
    P0601:"Controllo della memoria interna della ECU", P0602:"Errore di programmazione segnalato dalla ECU",
    P0300:"Mancate accensioni multiple o casuali", P0102:"Segnale MAF basso", P0103:"Segnale MAF alto"
  };
  let latest = null;
  let sequence = 0;
  const at = utc => utc ? new Date(utc).toLocaleString("it-IT") : "";
  const node = (tag, text, cls) => {
    const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; return el;
  };
  function badge(status) {
    const valid = Array.isArray(status.codes) && status.quality === "valido";
    const box = node("div", "", "live-value" + (valid ? "" : " absent"));
    box.append(node("span", status.label), node("strong", valid ? status.codes.length + " codici" : "Non disponibile"),
      node("small", ["Servizio " + status.service, status.reason, at(status.utc)].filter(Boolean).join(" · ")));
    return box;
  }
  function codeRows(statuses) {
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
  function renderLive() {
    const {snapshot, ecu, page, vehicle, running} = latest || {};
    const readings = page?.readings || {};
    const statuses = services.map(([service,label]) => ({service, label, ...readings[service]}));
    $("live-dtc").replaceChildren(...statuses.map(badge));
    const filter = $("fault-filter").value;
    const selected = statuses.filter(s => !filter || s.service === filter);
    const rows = codeRows(selected);
    const validCount = selected.filter(s => s.quality === "valido").length;
    if (!rows.length) {
      const empty = validCount ? "Nessun codice nelle " + validCount + " categorie con risposta valida." :
        "In attesa di una risposta valida per gli stati selezionati.";
      rows.push(node("p", empty, "small muted"));
    }
    $("live-dtc-codes").replaceChildren(...rows);
    const ready = readings["0101"]?.readiness;
    const context = ecu ? [vehicle?.model || "Profilo generico", "ECU " + ecu,
      running ? "Sessione aperta" : "Ultima lettura", typeof ready?.MIL === "boolean" ? "Spia motore " + (ready.MIL ? "accesa" : "spenta") : "Spia motore non letta"] :
      ["Collega la vettura o apri una registrazione qui sotto."];
    $("fault-context").textContent = context.join(" · ");
    const link = $("live-dtc-report");
    link.hidden = !ecu || snapshot !== "completata";
    if (!link.hidden) link.href = "/api/live/fault-report?" + new URLSearchParams({ecu, format:"json"});
    else link.removeAttribute("href");
  }
  function clearArchive() {
    $("fault-replay-results").replaceChildren();
    $("fault-archive-export").hidden = true;
    $("fault-archive-export").removeAttribute("href");
    $("fault-replay-status").textContent = "";
  }
  async function loadArchive() {
    const order = ++sequence;
    clearArchive();
    $("fault-replay").disabled = true;
    $("fault-source").disabled = true;
    $("fault-source").replaceChildren();
    $("fault-trace").replaceChildren(new Option("Scegli una registrazione", ""));
    try {
      const traces = await api("/api/live/traces");
      if (sequence !== order) return;
      $("fault-trace").append(...traces.map(t => new Option(at(t.modified * 1000) + " · " + t.id.slice(0,8), t.id)));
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
  }
  async function replay() {
    const order = ++sequence;
    clearArchive();
    const query = new URLSearchParams({id:$("fault-trace").value, ecu:$("fault-source").value});
    $("fault-replay-status").textContent = "Verifica delle risposte CAN…";
    try {
      const data = await api("/api/live/fault-report?" + query);
      if (sequence !== order) return;
      const box = $("fault-replay-results");
      const summary = node("div", "", "live-values");
      summary.append(...data.statuses.map(badge));
      const freeze = data.freeze_frame_00;
      const freezeNote = Array.isArray(freeze.dtcs) ? (freeze.dtcs.join(", ") || "Nessun codice associato") : "Non disponibile";
      box.append(summary, ...codeRows(data.statuses), node("p", "Fermo immagine 00 · " + freezeNote + " · " + freeze.fields.length + " parametri"));
      $("fault-replay-status").textContent = [data.vehicle?.model || "Veicolo non annotato", "ECU " + data.ecu, data.scan].join(" · ");
      query.set("format","json");
      $("fault-archive-export").href = "/api/live/fault-report?" + query;
      $("fault-archive-export").hidden = false;
    } catch (e) { if (sequence === order) $("fault-replay-status").textContent = e.message; }
  }
  $("fault-history").ontoggle = () => { if ($("fault-history").open) loadArchive(); };
  $("fault-filter").onchange = renderLive;
  $("fault-trace").onchange = loadResponders;
  $("fault-source").onchange = () => { ++sequence; clearArchive(); };
  $("fault-replay").onclick = replay;
  window.miniFaults = Object.freeze({known, show: data => { latest = data; renderLive(); }});
})();
