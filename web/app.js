"use strict";
const $ = id => document.getElementById(id);
const state = {token: "", session: null, sessions: [], mapping: null, pilot: false};
const fmt = value => typeof value === "number" && Number.isFinite(value)
  ? new Intl.NumberFormat("it-IT", {maximumFractionDigits: 4}).format(value) : "—";
const basisLabel = value => ({absolute:"assoluta",relative:"relativa",unknown:"non specificato",not_applicable:"non applicabile"}[value] || value);

function message(text, error=false) {
  const box = $("global-message");
  box.textContent = text; box.classList.toggle("error", error); box.hidden = false;
}
function view(name) {
  document.querySelectorAll(".view").forEach(el => el.classList.toggle("active", el.id === name));
  document.querySelectorAll(".nav").forEach(el => el.classList.toggle("active", el.dataset.view === name));
  if(name === "sessions" && state.session) requestAnimationFrame(drawChart);
  window.scrollTo({top:0, behavior:"auto"});
}
async function api(url, opts={}) {
  const headers = {...(opts.headers || {})};
  if(opts.method && opts.method !== "GET") headers["X-Mini-Token"] = state.token;
  const response = await fetch(url, {...opts, headers, credentials:"same-origin"});
  let result;
  try { result = await response.json(); } catch { throw new Error("Risposta locale non leggibile."); }
  if(!response.ok) throw new Error(result.error || `Errore ${response.status}`);
  return result;
}
function post(url, data) {
  return api(url, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data || {})});
}
async function busy(button, action) {
  if(button.disabled) return;
  button.disabled = true;
  try { await action(); } catch(error) { message(error.message || String(error), true); }
  finally {button.disabled = false;}
}
function option(value, text) {const el = document.createElement("option");el.value=value;el.textContent=text;return el;}
function cell(tag, text, cls="") {const el=document.createElement(tag);el.textContent=String(text);if(cls)el.className=cls;return el;}

async function refreshSessions(selectedId) {
  state.sessions = await api("/api/sessions");
  for(const name of ["session-select", "compare-first", "compare-second"]) {
    const sel = $(name); const previous=sel.value; sel.replaceChildren();
    if(!state.sessions.length) sel.append(option("", "Nessuna sessione"));
    for(const entry of state.sessions) {
      const label = `${entry.source_kind === "demo" ? "[DEMO] " : ""}${entry.filename} · ${entry.created_at}`;
      sel.append(option(entry.session_id,label));
    }
    if(selectedId && name === "session-select") sel.value=selectedId;
    else if(previous && state.sessions.some(s=>s.session_id===previous)) sel.value=previous;
  }
}
function renderNotes() {
  $("notes").replaceChildren();
  for(const note of state.session.notes || []) {
    const li = document.createElement("li"); li.textContent=`${note.created_at} — ${note.content}`; $("notes").append(li);
  }
}
function showSession(session) {
  state.session=session;
  $("session-empty").hidden=true; $("session-body").hidden=false; $("pair-result").hidden=true;
  const demo=session.source_kind === "demo" || session.source?.kind === "demo";
  $("session-kind").classList.toggle("demo",demo);
  $("session-kind").textContent=demo ? "DEMO · DATI SINTETICI — non acquisiti sulla tua MINI" : `DATI IMPORTATI · ${session.source_filename || session.source?.filename || "CSV"}`;
  $("signal-count").textContent=session.signals.length;
  $("sample-count").textContent=fmt(session.samples.length);
  $("warning-count").textContent=session.warnings.length;
  for(const name of ["signal-select","requested-select","actual-select"]) {
    const el=$(name);el.replaceChildren();
    for(const signal of session.signals) el.append(option(signal.key,`${signal.label} (${signal.unit || "unità assente"})`));
  }
  const target=session.signals.find(s=>/requested|richiest/.test(s.key));
  const actual=session.signals.find(s=>/actual|effettiv/.test(s.key));
  if(target) $("requested-select").value=target.key;
  if(actual) $("actual-select").value=actual.key;
  if(actual) $("signal-select").value=actual.key;
  $("warnings").replaceChildren();
  const warnings=session.warnings.length ? session.warnings : ["Nessun avviso emesso dall’importatore. L’affidabilità del sensore non è stata verificata."];
  for(const warning of warnings) {const li=document.createElement("li");li.textContent=warning;$("warnings").append(li);}
  $("quality-json").textContent=JSON.stringify(session.quality,null,2);
  renderNotes();
  for(const format of ["html","csv","json","source"]) $("export-"+format).href=`/api/export?id=${encodeURIComponent(session.session_id)}&format=${format}`;
  view("sessions");
  requestAnimationFrame(drawChart);
}
async function demo(button) {
  return busy(button, async()=> {message("Caricamento della demo sintetica…");const s=await post("/api/demo");await refreshSessions(s.session_id);showSession(s);message("Demo caricata: tutti i valori visualizzati sono sintetici.");});
}
function minMaxSample(points, max=900) {
  if(points.length<=max) return points;
  const bins=Math.floor((max-2)/2), size=(points.length-2)/bins, out=[points[0]];
  for(let i=0;i<bins;i++) {
    const start=1+Math.floor(i*size), end=1+Math.floor((i+1)*size);
    let lo=start,hi=start;
    for(let j=start+1;j<end;j++){if(points[j].value<points[lo].value)lo=j;if(points[j].value>points[hi].value)hi=j;}
    if(start<end) {out.push(points[Math.min(lo,hi)]);if(lo!==hi)out.push(points[Math.max(lo,hi)]);}
  }
  out.push(points[points.length-1]);return out;
}
function drawChart() {
  if(!state.session || !$("sessions").classList.contains("active")) return;
  const key=$("signal-select").value;
  const signal=state.session.signals.find(s=>s.key===key); if(!signal)return;
  const points=state.session.samples.filter(s=>s.signal===key && Number.isFinite(s.value) && Number.isFinite(s.time_s)).sort((a,b)=>a.time_s-b.time_s);
  $("chart-title").textContent=signal.label;
  $("chart-meta").textContent=`${signal.unit || "Unità non specificata"} · riferimento pressione: ${basisLabel(signal.pressure_basis)} · ${points.length} campioni`;
  const canvas=$("chart"),rect=canvas.getBoundingClientRect(),width=Math.max(300,rect.width),height=320,dpr=window.devicePixelRatio || 1;
  canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
  const ctx=canvas.getContext("2d");ctx.scale(dpr,dpr);ctx.clearRect(0,0,width,height);
  $("signal-stats").replaceChildren();
  if(!points.length){ctx.fillStyle="#66758a";ctx.fillText("Nessun campione con valore e tempo validi",30,50);return;}
  let min=Infinity,max=-Infinity;for(const p of points){min=Math.min(min,p.value);max=Math.max(max,p.value);}
  const vmin=min,vmax=max;
  if(min===max){const pad=Math.abs(min)*.05 || 1;min-=pad;max+=pad;} else {const pad=(max-min)*.09;min-=pad;max+=pad;}
  const t0=points[0].time_s,t1=points[points.length-1].time_s,dt=t1-t0 || 1;
  const L=62,R=20,T=18,B=36,W=width-L-R,H=height-T-B;
  ctx.font="11px system-ui";ctx.textAlign="right";
  for(let i=0;i<=4;i++) {
    const y=T+i*H/4;ctx.strokeStyle="#e4eaf3";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(L,y);ctx.lineTo(width-R,y);ctx.stroke();
    ctx.fillStyle="#75859b";ctx.fillText(fmt(max-i*(max-min)/4),L-10,y+4);
  }
  ctx.textAlign="center";for(let i=0;i<=4;i++)ctx.fillText(fmt(t0+i*dt/4)+" s",L+i*W/4,height-10);
  const displayed=minMaxSample(points);ctx.strokeStyle="#245fe5";ctx.lineWidth=2;ctx.beginPath();
  displayed.forEach((p,i)=>{const x=L+(p.time_s-t0)/dt*W,y=T+(max-p.value)/(max-min)*H;i?ctx.lineTo(x,y):ctx.moveTo(x,y);});ctx.stroke();
  if(displayed.length===1){const p=displayed[0];ctx.beginPath();ctx.arc(L,T+(max-p.value)/(max-min)*H,3,0,Math.PI*2);ctx.fillStyle="#245fe5";ctx.fill();}
  const summary=state.session.summary?.[key] || {};
  for(const [label,value] of [["Min",vmin],["Max",vmax],["Media campioni",summary.mean],["Durata (s)",t1-t0]]) {
    const part=document.createElement("span");part.textContent=`${label}: `;const strong=document.createElement("b");strong.textContent=fmt(value);part.append(strong);$("signal-stats").append(part);
  }
}
async function firmware(button) {
  view("firmware");
  let noLocalSet=false;
  await busy(button,async()=>{
    $("firmware-results").hidden=true;$("firmware-status").textContent="Verifica SHA-256 e confronto in corso…";
    let result;
    try { result=await post("/api/firmware/verify"); }
    catch(error) {
      if(/directory firmware|manifest assente|file mancante/i.test(error.message)) {
        noLocalSet=true;
        $("firmware-status").textContent="Audit non eseguito: manca il dataset firmware locale completo. Nessun file è stato alterato o inviato.";
        message("L’audit firmware è facoltativo. Aggiungi un dataset locale coerente per abilitarlo.");
        return;
      }
      throw error;
    }
    $("firmware-status").textContent=`${result.evidence.files_verified} file verificati: tutti gli hash corrispondono al manifest. Checksum ECU e originalità BMW non verificati.`;
    const table=$("firmware-table");table.replaceChildren();
    for(const [name,item] of Object.entries(result.files)) {
      const row=document.createElement("tr");row.append(cell("td",name),cell("td",fmt(item.bytes)+" byte"),cell("td",item.sha256,"hash"));table.append(row);
    }
    const matrix=document.createElement("table"),head=document.createElement("thead"),hr=document.createElement("tr");
    const keys=Object.keys(result.files);hr.append(cell("th","Byte differenti"));for(const key of keys)hr.append(cell("th",key));head.append(hr);matrix.append(head);
    const body=document.createElement("tbody");
    for(const key of keys){const row=document.createElement("tr");row.append(cell("th",key));for(const col of keys)row.append(cell("td",fmt(result.difference_matrix_bytes[key][col])));body.append(row);}
    matrix.append(body);$("firmware-matrix").replaceChildren(matrix);$("firmware-json").textContent=JSON.stringify(result,null,2);$("firmware-results").hidden=false;
    message("Confronto completato: nessun firmware è stato modificato.");
  });
  if($("firmware-results").hidden&&!noLocalSet)$("firmware-status").textContent="Verifica non completata. Consultare il messaggio di errore; nessun esito di integrità viene certificato.";
}
document.querySelectorAll(".nav").forEach(el=>el.addEventListener("click",()=>view(el.dataset.view)));
$("overview-audit").onclick=()=>firmware($("overview-audit"));
$("refresh-firmware").onclick=()=>firmware($("refresh-firmware"));
$("overview-demo").onclick=()=>demo($("overview-demo"));
$("demo-button").onclick=()=>demo($("demo-button"));
$("overview-import").onclick=()=>{view("sessions");$("csv-file").focus();};
$("mapping-file").addEventListener("change",async event=>{
  state.mapping=null;$("mapping-name").textContent="";const file=event.target.files[0];if(!file)return;
  try {if(file.size>16000)throw new Error("Configurazione troppo grande.");state.mapping=JSON.parse(await file.text());$("mapping-name").textContent=`Configurazione: ${file.name}`;}
  catch(error){event.target.value="";message("Configurazione non valida: "+error.message,true);}
});
$("import-button").onclick=()=>busy($("import-button"),async()=>{
  const file=$("csv-file").files[0];if(!file)throw new Error("Seleziona un file CSV.");
  const exporter = $("csv-exporter")?.value;
  const limit = exporter ? 32 : 10;
  if(file.size>limit*1024*1024)throw new Error("Il limite per file è " + limit + " MiB.");
  const headers={"Content-Type":"text/csv"};
  // HTTP header values are ASCII; unicode mapping names are JSON escaped.
  if(state.mapping)headers["X-Mini-Mapping"]=JSON.stringify(state.mapping).replace(/[\u007f-\uffff]/g,c=>"\\u"+c.charCodeAt(0).toString(16).padStart(4,"0"));
  const result=await api("/api/import?filename="+encodeURIComponent(file.name)+(exporter ? "&exporter="+encodeURIComponent(exporter) : ""),{method:"POST",headers,body:await file.arrayBuffer()});
  await refreshSessions(result.session_id);showSession(result);message("CSV importato. La fonte originale è stata conservata con il suo hash.");
});
$("load-session").onclick=()=>busy($("load-session"),async()=>{const id=$("session-select").value;if(!id)throw new Error("Nessuna sessione disponibile.");showSession(await api("/api/session?id="+encodeURIComponent(id)));});
$("signal-select").onchange=drawChart;
window.addEventListener("resize",drawChart);
$("pair-button").onclick=()=>busy($("pair-button"),async()=>{
  $("pair-result").hidden=true;
  const result=await post("/api/pair",{id:state.session.session_id,requested:$("requested-select").value,actual:$("actual-select").value,tolerance_s:Number($("tolerance").value)});
  $("pair-json").textContent=JSON.stringify(result,null,2);
  $("pair-summary").textContent="Confronto numerico completato entro la tolleranza indicata. Gli scarti non costituiscono da soli una diagnosi; consulta il dettaglio delle coppie e dei campioni esclusi.";
  $("pair-result").hidden=false;
});
$("save-note").onclick=()=>busy($("save-note"),async()=>{
  const content=$("note").value;if(!content.trim())throw new Error("Scrivi una nota prima di salvarla.");
  const note=await post("/api/note",{id:state.session.session_id,content});state.session.notes.push(note);$("note").value="";renderNotes();message("Annotazione aggiunta alla sessione.");
});
$("compare-button").onclick=()=>busy($("compare-button"),async()=>{
  const first=$("compare-first").value,second=$("compare-second").value;
  if(!first || !second || first===second)throw new Error("Seleziona due sessioni diverse.");
  $("compare-result").textContent=JSON.stringify(await post("/api/compare",{first,second}),null,2);
});
(async () => {
  try {
    const boot = await api("/api/bootstrap");
    state.token = boot.token;
    state.pilot = boot.pilot_dossier === true;
    $("version").textContent = "Versione " + boot.version;
    document.querySelectorAll("[data-pilot]").forEach(node => { node.hidden = !state.pilot; });
    await refreshSessions();
  } catch (error) { message("Avvio non completato. " + error.message, true); }
})();
