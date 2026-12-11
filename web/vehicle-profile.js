"use strict";

(() => {
  const field = id => document.getElementById(id);
  const key = "mini-faro-garage-v1";
  const oldKey = "mini-faro-vehicle-profile-v1";
  const garage = {vehicles: [], active: ""};
  const formIds = ["vehicle-model", "vehicle-year", "vehicle-powertrain", "vehicle-variant"];
  const maxYear = new Date().getFullYear() + 1;
  let draft = false;
  let running = false;
  const active = () => garage.vehicles.find(v => v.id === garage.active) || null;
  const offline = v => !!v && (v.powertrain === "Elettrica" ||
    ["MINI classica", "MINI Electric / Cooper SE", "Aceman"].includes(v.model));
  const subtitle = v => [v?.series_or_engine, v?.model_year, v?.powertrain].filter(Boolean).join(" · ");
  const newId = () => crypto.randomUUID().replaceAll("-", "");
  const caption = v => v.model + (subtitle(v) ? " · " + subtitle(v) : "");
  function restore() {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "null");
      if (saved && Array.isArray(saved.vehicles)) {
        garage.vehicles = saved.vehicles.filter(v => v && /^[0-9a-f]{32}$/.test(v.id) &&
          typeof v.model === "string" && v.model.length > 0 && v.model.length <= 80);
        garage.active = saved.active;
      } else {
        const old = JSON.parse(localStorage.getItem(oldKey) || "null");
        if (typeof old?.model === "string" && old.model !== "non specificata" && old.model.trim()) {
          const migrated = {id:newId(), model:old.model.trim().slice(0,80), model_year:Number(old.model_year) || null,
            powertrain:old.powertrain || "", series_or_engine:old.series_or_engine || ""};
          garage.vehicles.push(migrated);
          garage.active = migrated.id;
          localStorage.setItem(key, JSON.stringify(garage));
        }
      }
    } catch { field("vehicle-feedback").textContent = "Archivio browser non disponibile. Puoi usare il profilo in questa finestra."; }
  }
  function displayProfile() {
    const v = active();
    const choice = field("vehicle-select");
    choice.replaceChildren(new Option("Profilo generico OBD", ""), ...garage.vehicles.map(v => new Option(caption(v), v.id)));
    choice.value = v?.id || "";
    const detail = document.createElement("span");
    detail.textContent = subtitle(v) || "OBD su CAN";
    field("vehicle-summary").replaceChildren(document.createTextNode(v?.model || "MINI generica"), detail);
    field("garage-heading").textContent = v?.model || "Il tuo garage MINI";
    field("garage-subtitle").textContent = subtitle(v) || "Collega la tua MINI, leggi i guasti o riapri una registrazione.";
    field("vehicle-coverage-title").textContent = offline(v) ? "Registrazioni e importazione" : "Diagnostica OBD su CAN";
    let coverage = "Il Veepeak BLE+ legge i servizi emissioni disponibili su questa centralina. La prova in vettura è stata eseguita sulla Countryman R60 Cooper SD.";
    if (v?.model === "MINI classica") coverage = "Puoi consultare e confrontare file locali. Per la MINI classica non è convalidato un protocollo diagnostico in questa versione.";
    else if (offline(v)) coverage = "Importa dati da una fonte compatibile. Le centraline di trazione e della batteria richiedono un profilo specifico ancora da convalidare.";
    else if (v?.powertrain === "Ibrida plug-in") coverage = "La lettura riguarda i servizi emissioni della parte termica, se disponibili. Per trazione e batteria usa registrazioni esterne.";
    field("vehicle-coverage").textContent = coverage;
    field("live-intro").textContent = offline(v) ? coverage : "Associa VEEPEAK nelle impostazioni Bluetooth di Windows. Collega l’adattatore a vettura ferma e accendi il quadro.";
    document.querySelectorAll("[data-combustion]").forEach(node => { node.hidden = offline(v); });
    field("overview-live").textContent = offline(v) ? "Apri le registrazioni" : "Connetti il Veepeak";
  }
  function fill(v) {
    for (const [i, value] of [v?.model, v?.model_year, v?.powertrain, v?.series_or_engine].entries()) {
      field(formIds[i]).value = value ?? "";
    }
  }
  function select(v) {
    garage.active = v?.id || "";
    draft = false;
    fill(v);
    displayProfile();
    try { localStorage.setItem(key, JSON.stringify(garage)); }
    catch { field("vehicle-feedback").textContent = "Profilo disponibile solo in questa finestra."; }
    document.dispatchEvent(new CustomEvent("mini-profile-change"));
  }
  field("vehicle-year").max = maxYear;
  restore();
  fill(active());
  displayProfile();
  field("vehicle-select").onchange = e => {
    if (running) return;
    field("vehicle-feedback").textContent = "Profilo attivo per la prossima connessione.";
    select(garage.vehicles.find(v => v.id === e.target.value));
  };
  field("vehicle-new").onclick = () => {
    if (running) return;
    draft = true;
    fill(null);
    field("vehicle-model").focus();
    field("vehicle-feedback").textContent = "Compila il modello e premi Salva profilo.";
  };
  field("vehicle-save").onclick = () => {
    if (running) return;
    const model = field("vehicle-model"), year = field("vehicle-year");
    model.setCustomValidity(model.value.trim() ? "" : "Indica il modello MINI.");
    if (!model.reportValidity() || !year.reportValidity()) return;
    const v = {id:(!draft && active()?.id) || newId(), model:model.value.trim(), model_year:year.value ? Number(year.value) : null,
      powertrain:field("vehicle-powertrain").value, series_or_engine:field("vehicle-variant").value.trim()};
    if (v.powertrain && v.powertrain !== "Elettrica" && ["MINI Electric / Cooper SE","Aceman"].includes(v.model)) {
      field("vehicle-feedback").textContent = "Controlla modello e alimentazione per il profilo elettrico selezionato.";
      return;
    }
    const idx = garage.vehicles.findIndex(x => x.id === v.id);
    if (idx === -1) garage.vehicles.push(v); else garage.vehicles[idx] = v;
    field("vehicle-feedback").textContent = "Profilo salvato su questo browser.";
    select(v);
  };
  formIds.forEach(id => field(id).addEventListener("input", () => {
    field("vehicle-feedback").textContent = "Premi Salva profilo per applicare le modifiche.";
  }));
  document.addEventListener("mini-live-status", e => {
    running = !!e.detail?.running;
    for (const id of [...formIds, "vehicle-select", "vehicle-new", "vehicle-save"]) field(id).disabled = running;
  });
  window.miniVehicleProfile = Object.freeze({read: active, offline: () => offline(active()), caption});
})();
