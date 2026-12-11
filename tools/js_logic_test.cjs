#!/usr/bin/env node
"use strict";
/**
 * Test della logica di web/app.js con DOM e canvas SIMULATI, backend HTTP reale.
 * Non apre né usa un browser: non verifica CSS, layout, pixel, accessibilità o UX.
 * Usa soltanto moduli Node integrati e richieste all'origine loopback passata.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const crypto = require("node:crypto");
const {performance} = require("node:perf_hooks");

const started = performance.now();
const base = new URL(process.argv[2] || "");
const project = path.resolve(process.argv[3] || path.join(__dirname,".."));
if(base.protocol !== "http:" || base.hostname !== "127.0.0.1" || !base.port) {
  throw new Error("Il test richiede un'origine HTTP 127.0.0.1 con porta esplicita.");
}
const checks = [], requests = [], drawing = [];
let executionError = null;

class FakeClassList {
  constructor(initial="") {this.values=new Set(initial.split(/\s+/).filter(Boolean));}
  contains(value) {return this.values.has(value);}
  toggle(value,force) {const wanted=force === undefined ? !this.values.has(value):Boolean(force);wanted?this.values.add(value):this.values.delete(value);return wanted;}
  add(...values) {values.forEach(value=>this.values.add(value));}
  remove(...values) {values.forEach(value=>this.values.delete(value));}
  toString(){return [...this.values].join(" ");}
}
const canvasContext = {};
for(const method of ["scale","clearRect","fillText","beginPath","moveTo","lineTo","stroke","arc","fill"]) {
  canvasContext[method] = (...args) => drawing.push({method,args});
}
class FakeElement {
  constructor(tag,id="",attrs={}) {
    this.tagName=tag.toUpperCase(); this.id=id; this.children=[]; this._text="";
    this.classList=new FakeClassList(attrs.class || "");this.dataset={};
    if(attrs["data-view"])this.dataset.view=attrs["data-view"];
    this._value=attrs.value || "";this.hidden=Object.hasOwn(attrs,"hidden");
    this.disabled=false;this.files=[];this.handlers=new Map();this.href=attrs.href||"";
  }
  set textContent(value){this._text=String(value);this.children=[];}
  get textContent(){return this._text+this.children.map(c=>typeof c==="string"?c:c.textContent).join("");}
  set className(value){this.classList=new FakeClassList(String(value));}
  get className(){return this.classList.toString();}
  set value(value){this._value=String(value);}
  get value(){return this._value;}
  append(...children){
    for(const child of children){this.children.push(child);if(this.tagName==="SELECT"&&this.children.length===1&&child instanceof FakeElement)this._value=child.value;}
  }
  replaceChildren(...children){this.children=[];this._text="";if(this.tagName==="SELECT")this._value="";this.append(...children);}
  addEventListener(type,handler){const all=this.handlers.get(type)||[];all.push(handler);this.handlers.set(type,all);}
  async dispatch(type){for(const handler of this.handlers.get(type)||[])await handler({target:this});}
  focus(){this.focused=true;}
  getBoundingClientRect(){return {width:960,height:320,x:0,y:0};}
  getContext(kind){assert.equal(kind,"2d");return canvasContext;}
}
function attrs(text){
  const result={};for(const match of text.matchAll(/([\w:-]+)(?:="([^"]*)")?/g))result[match[1]]=match[2]??"";return result;
}
const html=fs.readFileSync(path.join(project,"web","index.html"),"utf8");
const elements=new Map(), nav=[], views=[];
for(const match of html.matchAll(/<([a-zA-Z][\w:-]*)\b([^>]*)>/g)){
  const props=attrs(match[2]);
  if(!props.id && !(props.class||"").split(/\s+/).includes("nav"))continue;
  const el=new FakeElement(match[1],props.id||"",props);
  if(props.id){assert(!elements.has(props.id),"ID HTML duplicato");elements.set(props.id,el);}
  if(el.classList.contains("nav"))nav.push(el);
  if(el.classList.contains("view"))views.push(el);
}
function get(id){const el=elements.get(id);if(!el)throw new Error(`Nodo richiesto da app.js ma assente in index.html: ${id}`);return el;}
const document={getElementById:get,createElement:tag=>new FakeElement(tag),querySelectorAll:selector=>selector===".nav"?nav:selector===".view"?views:[]};
const allowedFetch=async(resource,options={})=>{
  const url=new URL(String(resource),base);
  if(url.origin!==base.origin)throw new Error("Il test blocca ogni origine diversa dal backend locale.");
  const response=await fetch(url,options);
  requests.push({method:options.method||"GET",path:url.pathname,status:response.status});
  return response;
};
const context=vm.createContext({document,window:{devicePixelRatio:1,scrollTo(){},addEventListener(){}},
  requestAnimationFrame:callback=>{callback();return 1;},fetch:allowedFetch,
  Intl,Number,String,JSON,Math,Boolean,Array,Object,Error,encodeURIComponent,
  console:{log(){},warn(){},error(){}},setTimeout,clearTimeout});
const evaluate=expression=>vm.runInContext(expression,context);
async function until(predicate,timeout=5000){const stop=performance.now()+timeout;while(!predicate()){if(performance.now()>stop)throw new Error("Timeout attesa logica asincrona: "+get("global-message").textContent);await new Promise(r=>setTimeout(r,10));}}
async function check(name,action){
  const t=performance.now();
  try {const details=await action();checks.push({name,status:"passed",duration_ms:Math.round(performance.now()-t),details:details||{}});}
  catch(error){checks.push({name,status:"failed",duration_ms:Math.round(performance.now()-t),error:error.message});throw error;}
}
function fileObject(name,buffer){return {name,size:buffer.length,text:async()=>buffer.toString("utf8"),arrayBuffer:async()=>buffer.buffer.slice(buffer.byteOffset,buffer.byteOffset+buffer.byteLength)};}
function flattenedRows(el){return el.children.filter(x=>x instanceof FakeElement);}

(async()=>{
  try{
    await check("bootstrap_js_con_backend_reale",async()=>{
      new vm.Script(fs.readFileSync(path.join(project,"web","app.js"),"utf8"),{filename:"web/app.js"}).runInContext(context);
      await until(()=>evaluate("Boolean(state.token)") && get("session-select").children.length>0);
      assert.match(get("version").textContent,/Versione/);
      assert(requests.some(r=>r.path==="/api/bootstrap"&&r.status===200));
      return {id_elements_found:elements.size,transport:"HTTP loopback"};
    });
    let demoId,importedId;
    await check("demo_etichetta_e_contratto_sessione",async()=>{
      await get("overview-demo").onclick();
      const s=evaluate("state.session");assert(s);assert.equal(s.source.kind,"demo");demoId=s.session_id;
      assert.match(get("session-kind").textContent,/DEMO.*SINTETICI/);
      assert.equal(get("signal-select").children.length,s.signals.length);
      assert(s.samples.length>0);assert.equal(get("session-body").hidden,false);
      assert.equal(get("overview-demo").disabled,false);
      return {signals:s.signals.length,samples:s.samples.length,kind:s.source.kind};
    });
    await check("grafico_chiamate_canvas_finite_non_rendering",async()=>{
      drawing.length=0;evaluate("drawChart()");
      assert(drawing.some(x=>x.method==="lineTo"));assert(drawing.some(x=>x.method==="stroke"));
      for(const call of drawing)for(const arg of call.args)if(typeof arg==="number")assert(Number.isFinite(arg));
      assert(get("chart-title").textContent.length>0);assert.equal(get("signal-stats").children.length,4);
      return {canvas_calls:drawing.length,pixel_check:false};
    });
    await check("audit_firmware_opzionale",async()=>{
      await get("overview-audit").onclick();
      if(!fs.existsSync(path.join(project,"firmware","manifest.json"))) {
        assert.equal(get("firmware-results").hidden,true);
        assert.match(get("firmware-status").textContent,/Audit non eseguito.*dataset firmware locale/);
        return {available:false,behavior:"avviso leggibile; nessuna immagine inviata"};
      }
      const result=JSON.parse(get("firmware-json").textContent);
      assert.equal(result.evidence.files_verified,6);assert.equal(get("firmware-table").children.length,6);
      const matrix=get("firmware-matrix").children[0];assert.equal(matrix.tagName,"TABLE");
      const body=matrix.children.find(x=>x.tagName==="TBODY");assert.equal(body.children.length,6);
      for(const row of body.children)assert.equal(row.children.length,7);
      const keys=Object.keys(result.files);for(const key of keys)assert.equal(result.difference_matrix_bytes[key][key],0);
      assert.equal(get("firmware-results").hidden,false);
      return {file_rows:6,matrix_rows:6,matrix_numeric_columns:6};
    });
    const demoRaw=fs.readFileSync(path.join(project,"examples","DEMO_sintetica.csv"));
    await check("mapping_e_import_csv_con_backend_reale",async()=>{
      const rawMapping=fs.readFileSync(path.join(project,"examples","DEMO_mapping.json"));
      get("mapping-file").files=[fileObject("mapping_test.json",rawMapping)];await get("mapping-file").dispatch("change");
      assert(evaluate("Boolean(state.mapping && state.mapping.signals)"));
      get("csv-file").files=[fileObject("JS_logic_import.csv",demoRaw)];await get("import-button").onclick();
      const s=evaluate("state.session");assert.equal(s.source.kind,"imported");importedId=s.session_id;
      assert.notEqual(importedId,demoId);assert.match(get("session-kind").textContent,/DATI IMPORTATI/);
      assert(s.import_config.explicit_mapping.signals);assert.equal(s.samples.length,1089);
      assert(get("session-select").children.length>=2);
      return {source_kind:s.source.kind,mapping_preserved:true,samples:s.samples.length};
    });
    const noteText="Test logica JS: <img src=x onerror=alert(1)> & annotazione.";
    await check("annotazione_salvata_e_riletta",async()=>{
      get("note").value=noteText;await get("save-note").onclick();
      assert.equal(get("notes").children.length,1);assert(get("notes").textContent.includes(noteText));
      assert.equal(get("note").value,"");get("session-select").value=importedId;await get("load-session").onclick();
      assert.equal(evaluate("state.session.notes[0].content"),noteText);
      return {persisted_notes:1,dom_text_only:true};
    });
    await check("export_json_csv_html_e_fonte_integrale",async()=>{
      const outputs={};for(const kind of ["json","csv","html","source"]){
        const response=await allowedFetch(get("export-"+kind).href);assert.equal(response.status,200);outputs[kind]=Buffer.from(await response.arrayBuffer());
      }
      const json=JSON.parse(outputs.json.toString("utf8"));assert.equal(json.source.kind,"imported");assert(json.import_config);
      assert(outputs.csv.toString("utf8").includes("source_kind,source_sha256"));
      assert(outputs.html.toString("utf8").includes("DATI IMPORTATI"));
      assert(outputs.html.toString("utf8").includes("&lt;img src=x onerror=alert(1)&gt;"));
      assert(!outputs.html.toString("utf8").includes("<img src=x"));
      assert(outputs.source.equals(demoRaw));
      return {formats_checked:4,source_sha256:crypto.createHash("sha256").update(outputs.source).digest("hex"),note_escaped_in_html:true};
    });
    await check("coppia_richiesto_effettivo_ui_http",async()=>{
      get("requested-select").value="boost_requested";get("actual-select").value="boost_actual";get("tolerance").value="0.25";
      await get("pair-button").onclick();assert.equal(get("pair-result").hidden,false);
      const result=JSON.parse(get("pair-json").textContent);assert.equal(result.matched_count,121);assert.equal(result.diagnostic_conclusion,null);
      assert.match(get("pair-summary").textContent,/non costituiscono.*diagnosi/);
      return {pairs:result.matched_count,diagnostic_conclusion:null};
    });
    await check("errore_coppia_stesso_segnale_gestito",async()=>{
      get("actual-select").value="boost_requested";await get("pair-button").onclick();
      assert.equal(get("pair-result").hidden,true);assert.match(get("global-message").textContent,/distinti/);
      assert.equal(get("pair-button").disabled,false);
      return {expected_rejection:true};
    });
    await check("confronto_sessioni_preserva_demo_importato",async()=>{
      get("compare-first").value=demoId;get("compare-second").value=importedId;await get("compare-button").onclick();
      const result=JSON.parse(get("compare-result").textContent);
      assert.equal(result.source_kind_a,"demo");assert.equal(result.source_kind_b,"imported");assert.equal(result.mixed_demo_imported,true);
      assert.match(result.note,/DEMO\/IMPORTATO/);assert(result.warnings.length>0);
      return {source_kind_a:result.source_kind_a,source_kind_b:result.source_kind_b,mixed_label:true};
    });
    await check("riduzione_grafico_conserva_estremi",async()=>{
      const result=evaluate(`(()=>{const p=Array.from({length:2000},(_,i)=>({time_s:i,value:i===999?10000:i===1001?-9000:Math.sin(i)}));const r=minMaxSample(p);return {count:r.length,first:r[0].time_s,last:r[r.length-1].time_s,max:Math.max(...r.map(x=>x.value)),min:Math.min(...r.map(x=>x.value))};})()`);
      assert(result.count<=900);assert.equal(result.first,0);assert.equal(result.last,1999);assert.equal(result.max,10000);assert.equal(result.min,-9000);
      return result;
    });
  }catch(error){executionError={message:error.message,name:error.name};}
  const report={
    schema_version:1,status:executionError?"failed":"passed",validation_type:"javascript_logic_with_simulated_dom",
    generated_at_utc:new Date().toISOString(),node_version:process.version,platform:process.platform,
    real_http_backend:true,dom_simulated:true,canvas_pixel_rendering:false,browser_used:false,
    scope:"Esecuzione della logica app.js con backend Python reale e DOM/canvas simulati. Non è un collaudo browser o visuale.",
    passed:checks.filter(c=>c.status==="passed").length,failed:checks.filter(c=>c.status==="failed").length,
    checks,http_requests:requests,duration_ms:Math.round(performance.now()-started),error:executionError,
    not_verified:["Rendering HTML/CSS e layout in browser reale","Pixel del grafico canvas","Accessibilità e navigazione reale con tastiera","Selettore file e download del browser reale","Collegamento Veepeak o veicolo"]
  };
  process.stdout.write(JSON.stringify(report,null,2)+"\n");
  process.exitCode=executionError?1:0;
})().catch(error=>{process.stderr.write(error.stack+"\n");process.exitCode=1;});
