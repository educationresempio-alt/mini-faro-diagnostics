"use strict";

(() => {
  const phases = [
    ["keyon", "Quadro acceso, motore spento", "Tieni il motore spento per tutti i 30 secondi. Se disponibile, misura la tensione al multimetro prima di confermare."],
    ["cold", "Avviamento a freddo", "Conferma mentre il motore è ancora spento. Quando la registrazione risulta in corso avvia il motore e lascialo al minimo per tre minuti."],
    ["maf", "Solo MAF", "Con il motore al minimo avvia 60 secondi di registrazione del solo MAF."],
    ["idle", "Minimo", "Registra due minuti a veicolo fermo e motore al minimo. Mantieni costanti le utenze elettriche."],
    ["warm", "Motore caldo", "A motore caldo, con la vettura ferma, registra due minuti al minimo. La temperatura del refrigerante sarà inclusa nel confronto."]
  ];
  const profileKey = () => {
    const id = window.miniVehicleProfile.read()?.id;
    return id ? "mini-guide-" + id : "mini-guide-050";
  };
  let storageKey = profileKey();
  let state05 = {completed:[], pending:null}, live = null, busy05 = false, importSeq = 0;
  function restore() {
    storageKey = profileKey();
    state05 = {completed:[], pending:null};
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey));
      if (saved && Array.isArray(saved.completed)) state05 = saved;
    } catch {}
  }
  restore();
  function save() {
    try { localStorage.setItem(storageKey, JSON.stringify(state05)); } catch {}
  }
  function show(tag, label) {
    const node = document.createElement(tag); node.textContent = label;
    return node;
  }
  function update() {
    const index = state05.completed.length, phase = phases[index], capture = live?.capture;
    const same = state05.pending && state05.pending.trace === live?.trace;
    if (same && capture?.status === "completata" && !live.running) {
      state05.completed.push(state05.pending);
      state05.pending = null;
      $("trial-confirm").checked = false;
      $("trial-voltage").value = "";
      save();
      return update();
    }
    if (same && capture?.status === "interrotta") {
      state05.pending = null;
      $("trial-confirm").checked = false;
      save();
      $("trial-status").textContent = live.message;
    } else if (same && capture?.status === "in corso") {
      $("trial-status").textContent = "Registrazione in corso · " + capture.remaining + " s" +
        (phase?.[0] === "cold" ? " · Avvia adesso il motore." : "");
    } else if (same && capture?.status === "in coda") {
      $("trial-status").textContent = "Verifica delle condizioni in corso. Tieni il motore nello stato indicato.";
    }
    $("trial-list").replaceChildren(...phases.map((p, i) => show("li", p[1] +
      (i < index ? " · completata" : i === index ? " · fase corrente" : ""))),
      show("li", "Confronto delle registrazioni" + (phase ? "" : " · disponibile")));
    $("trial-instructions").textContent = phase?.[2] || "Le cinque fasi sono pronte per il confronto.";
    const source = $("live-ecu").value;
    const sourceOk = !state05.completed.length || source === state05.completed[0].source;
    const vehicleOk = (live?.vehicle?.id || "") === (window.miniVehicleProfile.read()?.id || "");
    const pids = live?.ecus?.[source]?.supported?.["01"] || [];
    $("trial-start").disabled = busy05 || !phase || !!live?.capture || !live?.ecu_connected ||
      !sourceOk || !vehicleOk || !pids.includes("10") || !pids.includes("0C") ||
      !$("trial-confirm").checked || ["in corso","in coda"].includes(live?.snapshot);
    if (phase && live?.ecu_connected && !sourceOk) $("trial-status").textContent = "Seleziona la stessa ECU delle fasi precedenti.";
    if (phase && live?.ecu_connected && !vehicleOk) $("trial-status").textContent = "Il collegamento in corso appartiene a un altro profilo vettura.";
    $("trial-compare").disabled = !!phase;
    $("trial-reset").disabled = !!state05.pending && !!live?.running;
  }
  async function start() {
    if ($("trial-start").disabled) return;
    const phase = phases[state05.completed.length];
    const field = $("trial-voltage");
    if (!field.checkValidity()) { field.reportValidity(); return; }
    busy05 = true;
    update();
    try {
      if (!state.token) state.token = (await api("/api/bootstrap")).token;
      const source = $("live-ecu").value;
      const result = await post("/api/live/capture", {source, profile:phase[0], confirmed:$("trial-confirm").checked,
        multimeter:field.value === "" ? null : field.valueAsNumber});
      state05.pending = {trace: result.trace, source};
      save();
      live = result;
    } catch (e) { $("trial-status").textContent = e.message; }
    finally { busy05 = false; update(); }
  }
  async function compare() {
    const query = new URLSearchParams({ecu:state05.completed[0].source});
    for (const stage of state05.completed) query.append("trace", stage.trace);
    try {
      const result = await api("/api/live/trial-comparison?" + query);
      $("trial-result").replaceChildren(...result.stages.map((s, i) => {
        const stats = s.stats["10"], temp = s.stats["05"];
        const voltage = s.supply[0];
        const additional = voltage ? " · Multimetro " + fmt(voltage.multimeter_v) + " V · ECU " +
          fmt(voltage.ecu_v) + " V · ATRV " + fmt(voltage.adapter_v) + " V" : "";
        return show("p", phases[i][1] + " · MAF " + fmt(stats?.min) + "–" + fmt(stats?.max) + " g/s · " +
          fmt(stats?.hz) + " Hz · Refrigerante mediano " + fmt(temp?.median) + " °C" + additional +
          (s.notes.length ? " · " + s.notes.join(" ") : ""));
      }), show("p", result.repeated_maf_spread ? "Escursione MAF ripetuta nelle due fasi comparabili." :
        result.comparable_idle_warm ? "Escursione MAF ripetuta non evidenziata con questo criterio." :
          "Minimo e caldo non confrontabili con questo criterio."), show("p", result.method));
      query.set("format", "json");
      $("trial-export").href = "/api/live/trial-comparison?" + query;
      $("trial-export").hidden = false;
    } catch (e) { $("trial-result").textContent = e.message; }
  }
  document.addEventListener("mini-live-status", e => { live = e.detail; update(); });
  document.addEventListener("mini-profile-change", () => {
    restore();
    $("trial-confirm").checked = false;
    $("trial-voltage").value = "";
    $("trial-result").replaceChildren();
    $("trial-status").textContent = "";
    $("trial-export").hidden = true;
    update();
  });
  $("trial-confirm").onchange = update;
  $("trial-start").onclick = start;
  $("trial-compare").onclick = compare;
  $("trial-reset").onclick = () => {
    state05 = {completed:[], pending:null};
    $("trial-confirm").checked = false;
    $("trial-status").textContent = "";
    $("trial-export").hidden = true;
    $("trial-result").textContent = "";
    save(); update();
  };
  update();

  async function externalSignals() {
    const sequence = ++importSeq;
    const id = $("external-session").value;
    const select = $("external-signal");
    $("external-confirm").checked = false;
    select.replaceChildren(option("", "Seleziona un canale"));
    if (!id) return;
    try {
      const data = await api("/api/session/signals?id=" + encodeURIComponent(id));
      if (sequence !== importSeq) return;
      if (!data.exporter) throw new Error("Scegli una sessione importata con il formato BimmerLink o Car Scanner.");
      select.append(...data.signals.map(s => option(s.key, s.label + " · " + (s.unit || "unità da mappare"))));
    } catch (e) { if (sequence === importSeq) $("external-result").textContent = e.message; }
  }
  $("external-compare").ontoggle = async () => {
    if (!$("external-compare").open) return;
    try {
      const sessions = await api("/api/sessions");
      $("external-session").replaceChildren(option("", "Seleziona una sessione"), ...sessions
        .filter(row => row.source_kind === "imported").map(row => option(row.session_id, row.filename)));
      externalSignals();
    } catch (e) { $("external-result").textContent = e.message; }
  };
  $("external-session").onchange = externalSignals;
  for (const id of ["external-signal", "external-pid", "intake-ecu"]) $(id).addEventListener("change", () => { $("external-confirm").checked = false; });
  $("external-run").onclick = async () => {
    const trace = $("intake-analysis").dataset.trace, ecu = $("intake-ecu").value;
    const session = $("external-session").value, signal = $("external-signal").value;
    if (!trace || !ecu || !session || !signal || !$("external-confirm").checked) {
      $("external-result").textContent = "Analizza una traccia, seleziona i canali e conferma le condizioni di confronto.";
      return;
    }
    const query = new URLSearchParams({trace, ecu, session, signal, pid:$("external-pid").value});
    try {
      const r = await api("/api/live/external-comparison?" + query);
      $("external-result").textContent = "Veepeak " + fmt(r.veepeak.min) + "–" + fmt(r.veepeak.max) + " " + r.unit +
        " · " + r.external_signal + " " + fmt(r.external.min) + "–" + fmt(r.external.max) + " " + r.unit + ". " + r.method;
    } catch (e) { $("external-result").textContent = e.message; }
  };
})();
