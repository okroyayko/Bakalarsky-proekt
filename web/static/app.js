// Vizualizacia krizovatky - prehliadacova cast.
// Server posiela snimky (frame) cez WebSocket, my ich kreslime na canvas
// a medzi dvoma snimkami polohy plynulo interpolujeme.

const $ = (s) => document.querySelector(s);
const canvas = $("#map");
const ctx = canvas.getContext("2d");
const staticLayer = document.createElement("canvas");
let overviewMode = false;
const panKeys = new Set();
let panFrame = null, panFrameAt = 0;

function setOverviewMode(enabled) {
  overviewMode = !!enabled;
  const button = $("#overviewToggle");
  button?.classList.toggle("active", overviewMode);
  button?.setAttribute("aria-pressed", String(overviewMode));
  if (button) {
    button.textContent = overviewMode ? "← Späť" : "◎ Prehľad mapy";
    button.title = overviewMode ? "Návrat k úpravám alebo simulácii" : "Režim prehľadu: potiahnutím myšou posunieš mapu";
  }
  if (overviewMode) { editHover = null; roadCorePreview = null; }
  canvas.style.cursor = overviewMode || !editMode ? "grab" : "crosshair";
  canvas.classList.toggle("overview-mode", overviewMode);
  canvas.focus({ preventScroll: true });
}

function mapDirectionForKey(event) {
  const key = event.key.toLowerCase();
  const physicalKey = ({ KeyA: "left", KeyD: "right", KeyW: "up", KeyS: "down" })[event.code];
  return physicalKey || ({ arrowleft: "left", a: "left", arrowright: "right", d: "right", arrowup: "up", w: "up", arrowdown: "down", s: "down" })[key] || null;
}

function mapNavigationKey(event) {
  if (!$("#tab-live").classList.contains("active")) return null;
  const target = event.target;
  if (target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName))) return null;
  return mapDirectionForKey(event);
}

function animateMapPan(time) {
  if (!panKeys.size) { panFrame = null; panFrameAt = 0; return; }
  const elapsed = panFrameAt ? Math.min(0.05, Math.max(0, (time - panFrameAt) / 1000)) : 0;
  panFrameAt = time;
  let dx = (panKeys.has("right") ? 1 : 0) - (panKeys.has("left") ? 1 : 0);
  let dy = (panKeys.has("down") ? 1 : 0) - (panKeys.has("up") ? 1 : 0);
  const magnitude = Math.hypot(dx, dy) || 1;
  const step = (overviewMode ? 440 : 320) * elapsed / Math.max(0.05, view.scale) / magnitude;
  view.cx += dx * step;
  view.cy -= dy * step;
  if (elapsed) staticDirty = true;
  panFrame = requestAnimationFrame(animateMapPan);
}

window.addEventListener("keydown", event => {
  const direction = mapNavigationKey(event);
  if (!direction) return;
  event.preventDefault();
  panKeys.add(direction);
  if (panFrame === null) panFrame = requestAnimationFrame(animateMapPan);
});
window.addEventListener("keyup", event => {
  const direction = mapDirectionForKey(event);
  if (direction) panKeys.delete(direction);
});
function clearMapPanKeys() { panKeys.clear(); if (panFrame !== null) cancelAnimationFrame(panFrame); panFrame = null; panFrameAt = 0; }
window.addEventListener("blur", clearMapPanKeys);
document.addEventListener("visibilitychange", () => { if (document.hidden) clearMapPanKeys(); });
// In overview mode a click must never leak through to road creation tools.
canvas.addEventListener("click", event => { if (overviewMode) { event.preventDefault(); event.stopImmediatePropagation(); } }, true);

const COLORS = {
  grass: "#e4ebdf",
  asphalt: "#43484f",
  marking: "#d9dde2",
  sidewalk: "#c8ccd1",
  zebra: "#f4f4f4",
  G: "#22c55e", g: "#86efac", y: "#facc15", r: "#ef4444", o: "#9ca3af",
  veh: ["#4a7fd6", "#e3962a", "#2fa463"],
  ped: "#b03aa0", pedWait: "#f97316",
};
const VEH_SIZE = [[4.5, 1.8], [9.0, 2.4], [12.0, 2.5]];   // dlzka, sirka [m]

let net = null, cfg = null, ws = null;
let prev = null, cur = null, lastFrameAt = 0, frameInterval = 100;
let stages = [], plan = null;
let latestSeries = [], latestSeed = null;
let running = false, started = false;
let pendingStart = null;
const view = { cx: 0, cy: 0, scale: 3 };
let staticDirty = true;

// ------------------------------------------------------------------ init
async function init() {
  initEditor();
  // Connect independently: loading network geometry must not keep the live link offline.
  connect();
  // Konfigurácia, mapa a WebSocket zlyhávajú nezávisle: chyba simulácie nesmie vypnúť editor.
  try { const cr=await fetch("/api/config"); if(!cr.ok)throw Error(`Konfigurácia API: HTTP ${cr.status}`); cfg=await cr.json(); }
  catch(err){ cfg={controllers:{adaptive:"Adaptívny",fixed:"Pevný",actuated:"Reaktívny"},levels:{nizka:.5,stredna:1,vysoka:1.5,extremna:2}}; showInitError(err); }
  buildControls();
  loadResults();
  try { const nr=await fetch("/api/network"); if(!nr.ok)throw Error(`Mapa API: HTTP ${nr.status}`); net=await nr.json(); if(!net.lanes?.length||!net.center)throw Error("API nevrátilo cestnú sieť."); rebuildBaseSnapIndex(); }
  catch(err){ net=fallbackNetwork(); rebuildBaseSnapIndex(); showInitError(err); }
  resize(); resetView(); requestAnimationFrame(render);
}
function showInitError(err){console.error("Inicializácia aplikácie zlyhala",err);$("#conn").textContent=`chyba aplikácie: ${err.message}`;$("#conn").classList.remove("ok");$("#editStatus").textContent=`Aplikáciu sa nepodarilo inicializovať: ${err.message}`;}
function fallbackNetwork(){return {center:[0,0],lanes:[{kind:"road",internal:false,width:14,shape:[[-140,0],[140,0]]},{kind:"road",internal:false,width:14,shape:[[0,-140],[0,140]]}],junctions:[{shape:[[-9,-9],[9,-9],[9,9],[-9,9]]}],signals:[],ped_signals:[],approaches:[]};}

let reconnectTimer = null, reconnectBlocked = false, reconnectDelay = 2500;
function connect(force = false) {
  if (reconnectBlocked && !force) return;
  if (force) reconnectBlocked = false;
  if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
  if (reconnectTimer !== null) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  // SUMO server listens on IPv4 loopback; bypass Windows localhost IPv6 resolution.
  const wsHost = ["localhost", "::1", "[::1]"].includes(location.hostname) ? "127.0.0.1" : location.hostname;
  const port = location.port || (proto === "wss" ? 443 : 80);
  setConn(false, `pripájam na ${wsHost}:${port}…`);
  const socket = new WebSocket(`${proto}://${wsHost}:${port}/ws`);
  ws = socket;
  let serverMessage = "";
  socket.onopen = () => {
    if (ws !== socket) return;
    serverMessage = ""; reconnectDelay = 2500; setConn(true);
    if (pendingStart) { socket.send(JSON.stringify(pendingStart)); pendingStart = null; }
  };
  socket.onclose = (e) => {
    if (ws !== socket) return;
    running = false;
    setConn(false, serverMessage || (e.code === 1006 ? `WebSocket sa odpojil (${wsHost}:${port}, kód 1006). Skontroluj, či stránka aj server používajú rovnaký port.` : `Spojenie zatvorené (${e.code}).`));
    ws = null;
    if (serverMessage.includes("Server už používa iné okno")) {
      reconnectBlocked = true;
      setConn(false, `${serverMessage} Po uvoľnení spojenia stlač Štart.`);
      return;
    }
    reconnectTimer = window.setTimeout(() => { reconnectTimer = null; connect(); }, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 30000);
  };
  socket.onerror = () => { if (ws === socket) setConn(false, `Chyba WebSocket na ${wsHost}:${port}.`); };
  socket.onmessage = (e) => {
    let message;
    try { message = JSON.parse(e.data); }
    catch (err) { console.error("Neplatná správa zo servera", err); setConn(false, "Server poslal nečitateľnú správu."); return; }
    if (message.type === "error") { serverMessage = message.msg || "Server odmietol pripojenie."; setConn(false, serverMessage); }
    onMessage(message);
  };
}

function setConn(ok, detail = "") {
  const b = $("#conn");
  b.textContent = ok ? "pripojené" : (detail || "odpojené");
  b.classList.toggle("ok", ok);
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) { ws.send(JSON.stringify(obj)); return true; }
  return false;
}

function restart() {
  const rawSeed = $("#seedValue").value.trim();
  const seed = rawSeed === "" ? Math.floor(Math.random() * 2147483647) + 1 : Number(rawSeed);
  if (!Number.isSafeInteger(seed) || seed < 1 || seed > 2147483647) {
    $("#seedValue").setCustomValidity("Zadaj celé číslo od 1 do 2147483647.");
    $("#seedValue").reportValidity();
    return;
  }
  $("#seedValue").setCustomValidity("");
  const command = {
    cmd: "start",
    edit_revision: editorRevision,
    controller: $("#controller").value,
    level: +$("#vehLevel").value,
    ped_level: +$("#pedLevel").value,
    seed,
    editor_items: editItems,
    editor_graph: roadCoreGraph,
  };
  started = false; running = false; prev = cur = null; lastFrameAt = 0;
  $("#seedActive").textContent = `Semeno posledného behu: ${seed}`;
  $("#clock").textContent = "0:00";
  $("#editStatus").textContent = networkDirty
    ? "Zostavujem cestnú sieť zo zmien v editore…"
    : "Spúšťam premávku…";
  if (!send(command)) { pendingStart = command; connect(true); }
}

// ------------------------------------------------------------- ovladanie
function buildControls() {
  $("#seedRandom").onclick = () => {
    $("#seedValue").value = String(Math.floor(Math.random() * 2147483647) + 1);
    $("#seedValue").setCustomValidity("");
  };
  $("#seedValue").oninput = () => $("#seedValue").setCustomValidity("");
  $("#btnCsv").onclick = downloadMetricsCsv;

  const sel = $("#controller");
  for (const [k, label] of Object.entries(cfg.controllers)) {
    const o = document.createElement("option");
    o.value = k; o.textContent = label;
    sel.appendChild(o);
  }
  sel.value = "adaptive";

  const names = { nizka: "Nízka", stredna: "Stredná", vysoka: "Vysoká", extremna: "Extrémna" };
  const pr = $("#presets");
  for (const [k, v] of Object.entries(cfg.levels)) {
    const b = document.createElement("button");
    b.textContent = names[k] || k;
    b.dataset.v = v;
    b.onclick = () => { $("#vehLevel").value = v; onLevel(); };
    pr.appendChild(b);
  }

  $("#vehLevel").oninput = onLevel;
  $("#pedLevel").oninput = onLevel;
  onLevel(false);

  document.querySelectorAll("#speed button").forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll("#speed button").forEach((x) => x.classList.remove("on"));
      b.classList.add("on");
      send({ cmd: "speed", value: +b.dataset.v });
    };
  });

  $("#btnStart").onclick = () => {
    if (!started || networkDirty) restart();
    else { send({ cmd: "resume" }); running = true; }
  };
  $("#btnPause").onclick = () => { send({ cmd: "pause" }); running = false; };
  $("#btnReset").onclick = restart;

  document.querySelectorAll(".tab").forEach((t) => {
    t.onclick = () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      document.querySelectorAll(".tabpage").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      $("#tab-" + t.dataset.tab).classList.add("active");
      if (t.dataset.tab === "live") { resize(); }

      else loadResults();
    };
  });
}

function onLevel(updateServer = true) {
  const vehicles = Number($("#vehLevel").value);
  const pedestrians = Number($("#pedLevel").value);
  $("#vehVal").textContent = `${vehicles.toFixed(1)}×`;
  $("#pedVal").textContent = `${pedestrians.toFixed(1)}×`;
  if (updateServer && started) send({ cmd: "level", veh: vehicles, ped: pedestrians });
}

// Editor kresli priamo nad mapou simulácie; cesty majú rzeczywiste pruhy i oznaczenia.
 let editItems = [];
let roadCoreGraph = null;
try { roadCoreGraph = JSON.parse(localStorage.getItem("road-editor-graph") || "null"); } catch { localStorage.removeItem("road-editor-graph"); }
 try {
  const stored = JSON.parse(localStorage.getItem("road-editor-items") || "[]");
  if (Array.isArray(stored)) editItems = stored;
 } catch { localStorage.removeItem("road-editor-items"); }
 let editPending = null, editControl = null, editHover = null, roadStart = null, roadControl = null, lastSnap = false, editMode = false;
 let networkIncludesEdits = false;
 let networkDirty = editItems.length > 0;
let roadCoreSession = localStorage.getItem("road-editor-session"), roadCoreSurfaces = null, roadCorePreview = null, roadCoreJunctions = [], roadCoreNodes = [], roadCoreCrossings = [], roadNodeDrag = null, roadCoreReady = Promise.resolve(), roadCoreQueue = Promise.resolve();
let selectedRoadNode = null, selectedLaneStart = null;
canvas.addEventListener("click", () => requestAnimationFrame(() => {
  if (!editMode || !selectedRoadNode) return;
  const junction = roadCoreJunctions.find(item => item.nodeId === selectedRoadNode);
  const keys = (junction?.connections || []).map(item => `${item.in_lane}>${item.out_lane}`);
  $("#nodeConnections").textContent = keys.length
    ? `Povolené spojenia pre fázy: ${keys.join(", ")}`
    : "Na tomto uzle nie sú jazdné spojenia.";
}));
let networkApplyTimer = null, networkAutoApplying = false, editorRevision = 0;
let editorUndoStack=[],editorRedoStack=[],replayingEditHistory=false,editorSavedSnapshot=null;
const snapBucketSize = 64;
let baseSnapCells = new Map(), editorSnapCells = new Map(), editorSnapNodeCells = new Map(), roadSnapRadius = 12, roadSnapMaxRadius = 64;
function newRoadEditorSession(){return crypto.randomUUID?crypto.randomUUID():"xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,c=>{const r=Math.random()*16|0;return(c==="x"?r:(r&3|8)).toString(16);});}
async function postRoadAction(action){const response=await fetch("/api/roads/editor/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({session_id:roadCoreSession,action})});if(!response.ok){const detail=await response.json().catch(()=>({}));throw Error(detail.detail||`Chyba editora ciest HTTP ${response.status}`);}return response.json();}
const graphOwnedLegacyItems=new Set(["crossing","signal","ped_signal","lane_connection","intersection"]);
function applyRoadCore(data,persist=true){const previousGraph=roadCoreGraph?JSON.stringify(roadCoreGraph):null;roadCoreSurfaces=data.surfaces||null;roadCorePreview=data.preview||null;roadCoreJunctions=data.junctions||[];roadCoreNodes=data.nodes||[];roadCoreCrossings=data.crossings||[];if(data.start_snap!==undefined)roadStart=data.start_snap?.point||null;if(data.control_point!==undefined)roadControl=data.control_point||null;if(data.network){roadCoreGraph=data.network;localStorage.setItem("road-editor-graph",JSON.stringify(roadCoreGraph));}if(Number.isFinite(data.snap_radius)&&data.snap_radius>0)roadSnapRadius=data.snap_radius;if(Number.isFinite(data.snap_radius_max)&&data.snap_radius_max>=roadSnapRadius)roadSnapMaxRadius=data.snap_radius_max;rebuildSnapIndex();if(!persist)return;const graphChanged=previousGraph!==null&&data.network&&previousGraph!==JSON.stringify(data.network),other=editItems.filter(item=>item.kind!=="road"&&!graphOwnedLegacyItems.has(item.kind));editItems=[...other,...(data.items||[])];const itemChanged=saveEdit();if(graphChanged&&!itemChanged){editorRevision++;networkDirty=true;staticDirty=true;scheduleNetworkApply();}}
function initializeRoadCore(){roadCoreReady=(async()=>{try{if(!roadCoreSession){roadCoreSession=newRoadEditorSession();localStorage.setItem("road-editor-session",roadCoreSession);}const response=await fetch(`/api/roads/editor?session_id=${encodeURIComponent(roadCoreSession)}`);if(!response.ok)throw Error(`Chyba editora ciest HTTP ${response.status}`);const initial=await response.json();if(initial.created&&roadCoreGraph){const data=await postRoadAction({type:"load_graph",network:roadCoreGraph,items:editItems});applyRoadCore(data);}else if(initial.created&&editItems.length){const data=await postRoadAction({type:"import",items:editItems});applyRoadCore(data);}else applyRoadCore(initial);localStorage.removeItem("road-editor-core");}catch(error){console.error("Road core init failed",error);$("#editStatus").textContent=`Editor ciest sa nepripojil: ${error.message}`;}})();return roadCoreReady;}
function roadSettings(){
 const fields=[$("#editLanes"),$("#editReverseLanes")];
 const counts=fields.map(field=>{const value=Number(field.value);return Number.isFinite(value)?Math.min(8,Math.max(0,Math.floor(value))):0;});
 if(counts[0]+counts[1]===0){counts[0]=1;$("#editStatus").textContent="Cesta musí mať aspoň jeden jazdný pruh.";}
 fields.forEach((field,index)=>field.value=counts[index]);
 return{mode:$("#editCurve").value==="curve"?"curve":"straight",lanes_forward:counts[0],lanes_reverse:counts[1],forward_outer_kind:$("#editForwardOuterKind").value,backward_outer_kind:$("#editBackwardOuterKind").value,sidewalk_width:Number($("#editSidewalk").value),speed_limit:Number($("#editSpeed").value)||13.888889,start_elevation:0,elevation:0,structure:"ground"};
}
function refreshRoadProfile(){
 const forward=Number($("#editLanes").value),reverse=Number($("#editReverseLanes").value);
 $("#roadProfileSummary").textContent=`${forward} v smere kreslenia + ${reverse} v protismere`;
 const key=forward===1&&reverse===0?"oneway":forward===1&&reverse===1?"both":forward===2&&reverse===2?"two":null;
 document.querySelectorAll("[data-road-preset]").forEach(button=>button.classList.toggle("selected",button.dataset.roadPreset===key));
 $("#customRoadProfile").classList.toggle("selected",!key);
}
function updateLocalRoadPreview(end){if(!roadStart||!end){roadCorePreview=null;return;}let points;if(!roadControl)points=[roadStart,end];else{const p0=roadStart,p3=end,p1=[p0[0]+(roadControl[0]-p0[0])*2/3,p0[1]+(roadControl[1]-p0[1])*2/3],p2=[p3[0]+(roadControl[0]-p3[0])*2/3,p3[1]+(roadControl[1]-p3[1])*2/3];points=Array.from({length:25},(_,i)=>{const t=i/24,u=1-t;return[u*u*u*p0[0]+3*u*u*t*p1[0]+3*u*t*t*p2[0]+t*t*t*p3[0],u*u*u*p0[1]+3*u*u*t*p1[1]+3*u*t*t*p2[1]+t*t*t*p3[1]];});}const length=Math.hypot(end[0]-roadStart[0],end[1]-roadStart[1]),valid=length>=4;roadCorePreview={points,color:valid?"#16a34a":"#dc2626",valid,message:valid?"":"Cesta musí mať dĺžku aspoň 4 m."};}
function sendRoadAction(action){roadCoreQueue=roadCoreQueue.then(async()=>{await roadCoreReady;if(!roadCoreSession)throw Error("Relácia editora ciest nie je pripravená");let data=await postRoadAction(action);if(data.session_created&&action.type!=="import"){await postRoadAction({type:"import",items:editItems});data=await postRoadAction(action);}const persist=action.type!=="move"&&!(action.type==="click"&&!data.event?.committed);applyRoadCore(data,persist);return data;}).catch(error=>{$("#editStatus").textContent=`Editor ciest: ${error.message}`;console.error(error);return null;});return roadCoreQueue;}
function rebuildRoadCore(){return sendRoadAction({type:"import",items:editItems});}
function cancelPendingRoad(){roadStart=null;roadControl=null;roadCorePreview=null;return sendRoadAction({type:"cancel"});}
function scheduleNetworkApply(){if(!editMode)return;clearTimeout(networkApplyTimer);networkApplyTimer=setTimeout(()=>{if(!networkDirty)return;networkAutoApplying=true;$("#editStatus").textContent="Zmeny sa použijú na mape a premávka sa obnoví na novej sieti…";restart();},700);}
function initEditor(){
 initializeRoadCore();
 $("#overviewToggle").onclick=()=>setOverviewMode(!overviewMode);
 const gridSnapToggle=$("#roadGridSnap"),circleGuideToggle=$("#roadCircleGuide");
 gridSnapToggle.checked=localStorage.getItem("road-editor-grid-snap")==="true";
 circleGuideToggle.checked=localStorage.getItem("road-editor-circle-guide")==="true";
 gridSnapToggle.onchange=()=>{localStorage.setItem("road-editor-grid-snap",String(gridSnapToggle.checked));staticDirty=true;};
 circleGuideToggle.onchange=()=>{localStorage.setItem("road-editor-circle-guide",String(circleGuideToggle.checked));staticDirty=true;};
 const closeEditor=async()=>{clearTimeout(networkApplyTimer);editMode=false;editPending=null;editControl=null;selectedLaneStart=null;$("#roadEditor").classList.remove("open");$("#editToggle").classList.remove("editor-open");$("#editToggle").textContent="✎ Editor";canvas.style.cursor="grab";await cancelPendingRoad();await sendRoadAction({type:"mode",mode:roadSettings().mode});if(networkDirty||!started)restart();};
 $("#editToggle").onclick=()=>{if(!editMode)setOverviewMode(false);editMode=!editMode;$("#roadEditor").classList.toggle("open",editMode);$("#editToggle").classList.toggle("editor-open",editMode);$("#editToggle").textContent=editMode?"Zavrieť editor":"✎ Editor";canvas.style.cursor=editMode&&!overviewMode?"crosshair":"grab";if(!editMode){editPending=null;editControl=null;cancelPendingRoad();canvas.focus({preventScroll:true});}};
 $("#editExit").onclick=closeEditor;
 document.querySelectorAll("[data-tool]").forEach(button=>button.onclick=()=>{selectedLaneStart=null;document.querySelectorAll("[data-tool]").forEach(item=>item.classList.toggle("selected",item===button));$("#editKind").value=button.dataset.tool;$("#editKind").dispatchEvent(new Event("change"));});
 document.querySelectorAll("[data-road-preset]").forEach(button=>button.onclick=()=>{
  const presets={oneway:[1,0],both:[1,1],two:[2,2]},[forward,reverse]=presets[button.dataset.roadPreset];
  $("#editLanes").value=forward;$("#editReverseLanes").value=reverse;$("#editSidewalk").value="2.5";
  $("#editForwardOuterKind").value="car";$("#editBackwardOuterKind").value="car";
  document.querySelector('[data-tool="road"]').click();refreshRoadProfile();
 });
 $("#customRoadProfile").onclick=()=>{$("#editLanes").focus();$("#editLanes").select();};
 for(const field of [$("#editLanes"),$("#editReverseLanes")]){
  field.oninput=()=>{refreshRoadProfile();if(roadStart)updateLocalRoadPreview(editHover);};
  field.onchange=()=>{const value=Number(field.value);field.value=Number.isFinite(value)?Math.min(8,Math.max(0,Math.floor(value))):0;refreshRoadProfile();};
 }
 refreshRoadProfile();
 $("#applyNodeType").onclick=async()=>{if(!selectedRoadNode){$("#editStatus").textContent="Najprv klikni na uzol križovatky.";return;}const data=await sendRoadAction({type:"set_node_type",node_id:selectedRoadNode,node_type:$("#nodeType").value});if(data?.changed)$("#editStatus").textContent="Pravidlo križovatky uložené v grafe.";};
 $("#applySignalPlan").onclick=async()=>{if(!selectedRoadNode||$("#nodeType").value!=="traffic_light"){$("#editStatus").textContent="Najprv vyber uzol so semaforom.";return;}try{const phases=[],durations=[];for(const line of $("#signalPlan").value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean)){const parts=line.split("|");if(parts.length!==2)throw Error("Použi tvar: sekundy | spojenie, spojenie");const duration=Number(parts[0].trim()),keys=parts[1].split(",").map(x=>x.trim()).filter(Boolean);if(!(duration>0)||!keys.length)throw Error("Každá fáza potrebuje kladný čas a aspoň jedno zelené spojenie.");durations.push(duration);phases.push(keys);}if(!phases.length)throw Error("Pridaj aspoň jednu fázu.");const data=await sendRoadAction({type:"set_signal_plan",node_id:selectedRoadNode,phases,durations});if(data?.changed)$("#editStatus").textContent="Program semafora uložený do cestného grafu.";}catch(error){$("#editStatus").textContent=error.message;}};
 $("#editUndo").onclick=()=>restoreEditorHistory(editorUndoStack,editorRedoStack);
 $("#editRedo").onclick=()=>restoreEditorHistory(editorRedoStack,editorUndoStack);
 $("#fitMap").onclick=resetView;
 $("#loadVillage").onclick=async()=>{const data=await sendRoadAction({type:"load_example",name:"village"});if(data?.changed){selectedRoadNode=null;selectedLaneStart=null;resetView();$("#editStatus").textContent=data.message+" Späť obnoví predchádzajúcu mapu.";}};
 $("#editClear").onclick=async()=>{if(!confirm("Odstrániť všetky vlastné objekty mapy?"))return;editItems=[];editPending=null;saveEdit();await rebuildRoadCore();$("#editStatus").textContent="Vlastné objekty mapy odstránené.";};
 $("#editAuto").onclick=async()=>{const c=worldCenter();addIntersection(c[0],c[1],40);saveEdit();await rebuildRoadCore();$("#editStatus").textContent="Pridané vzorové križovatkové jadro so štyrmi prístupmi.";};
 $("#editSave").onclick=()=>{const a=document.createElement("a"),u=URL.createObjectURL(new Blob([JSON.stringify({format:"krizovatka-editor",version:3,items:editItems,network:roadCoreGraph},null,2)],{type:"application/json"}));a.href=u;a.download="mapa-ulic.json";a.click();setTimeout(()=>URL.revokeObjectURL(u),0);};
 $("#editLoad").onclick=()=>$("#editFile").click();$("#editFile").onchange=async e=>{try{const d=JSON.parse(await e.target.files[0].text()),graphV3=d.format==="krizovatka-editor"&&d.version===3&&d.network,v1=d.format==="krizovatka-editor-v1",v2=d.format==="krizovatka-editor"&&d.version===2;if(!graphV3&&(!v1&&!v2||!Array.isArray(d.items)))throw Error();editItems=d.items||[];saveEdit();if(graphV3){const data=await sendRoadAction({type:"load_graph",network:d.network,items:editItems});if(!data)throw Error("Graf mapy sa nepodarilo načítať.");}else await rebuildRoadCore();$("#editStatus").textContent=v1?"Mapa načítaná zo staršieho formátu.":"Mapa načítaná.";}catch(error){alert(`Mapu sa nepodarilo načítať: ${error.message}`);}finally{e.target.value="";}};
 $("#editCurve").onchange=()=>{roadStart=null;roadControl=null;roadCorePreview=null;return sendRoadAction({type:"mode",mode:roadSettings().mode});};
 const toolHelp={road:"Klikni na začiatok a koniec. Cesta sa prichytí k najbližšej ceste alebo uzlu.",slip_lane:"Klikni na začiatok a koniec pravého zjazdu.",slip_lane_convert:"Klikni na existujúcu cestu, ktorú chceš zmeniť na jednosmerný zjazd.",upgrade:"Klikni na cestu, aby si zmenil jej pruhy a chodník.",move_node:"Potiahni oranžový uzol.",delete_node:"Klikni na oranžový uzol a odstráni ho aj s pripojenými vlastnými cestami.",crossing:"Klikni na cestu a pridá alebo odstráni sa na nej priechod.",lane_connection:"Klikni na vjazdový pruh. Zelená šípka znamená povolený smer, červená prerušovaná — zakázaný. Kliknutím na cieľový pruh prepni smer.",junction:"Vyber uzol a uprav prednosť alebo semafor.",rail:"Klikni na dva body železničného prejazdu.",intersection:"Vloží vzorovú križovatku.",signal:"Klikni na križovatku a zapni alebo vypni semafor.",ped_signal:"Klikni na križovatku a pridaj semafor pre chodcov.",delete:"Klikni na cestu alebo značku, ktorú chceš vymazať."};
 toolHelp.roundabout="Vyber polomer a pruhy. Klikni na stred križovatky alebo na voľnú plochu. Príjazdy sa pripoja automaticky.";
 $("#roundaboutRadius").oninput=()=>{$("#roundaboutSize").value=$("#roundaboutRadius").value;};
 $("#roundaboutSize").oninput=()=>{$("#roundaboutRadius").value=$("#roundaboutSize").value;};
 $("#editKind").onchange=()=>{$("#roundaboutOptions").hidden=$("#editKind").value!=="roundabout";if($("#editKind").value!=="road"){if(roadStart)cancelPendingRoad();editPending=null;editControl=null;roadCorePreview=null;}$("#editStatus").textContent=toolHelp[$("#editKind").value]||"Vyber nástroj a klikni na mapu.";};
 canvas.addEventListener("mousedown",e=>{if(!editMode||overviewMode||$("#editKind").value!=="move_node")return;const p=screenToWorld(e),radius=14/Math.max(.05,view.scale);let best=null,distance=radius;for(const node of roadCoreNodes){const d=Math.hypot(p[0]-node.point[0],p[1]-node.point[1]);if(d<distance){distance=d;best=node;}}if(best){roadNodeDrag={id:best.id,point:[...best.point]};e.preventDefault();}});
 window.addEventListener("mouseup",()=>{if(!roadNodeDrag)return;const move=roadNodeDrag;roadNodeDrag=null;sendRoadAction({type:"move_node",node_id:move.id,point:move.point}).then(data=>{if(data?.changed)$("#editStatus").textContent="Uzol a pripojené cesty boli presunuté.";});});
 canvas.addEventListener("contextmenu",e=>{if(!editMode||overviewMode)return;e.preventDefault();cancelPendingRoad();$("#editStatus").textContent="Kreslenie cesty zrušené.";});
 window.addEventListener("keydown",e=>{if(!editMode)return;if(e.key==="Escape"){cancelPendingRoad();editPending=null;editControl=null;$("#editStatus").textContent="Rozpracovaná akcia zrušená.";return;}if(e.target instanceof HTMLElement&&(e.target.isContentEditable||/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)))return;if(e.ctrlKey||e.metaKey){const key=e.key.toLowerCase();if(key==="z"){e.preventDefault();$(e.shiftKey?"#editRedo":"#editUndo").click();}else if(key==="y"){e.preventDefault();$("#editRedo").click();}}});
 canvas.addEventListener("mousemove",e=>{if(!editMode||overviewMode)return;const point=screenToWorld(e);if(roadNodeDrag){roadNodeDrag.point=point;staticDirty=true;return;}editHover=snapRoadPoint(point);if(["road","slip_lane"].includes($("#editKind").value))updateLocalRoadPreview(editHover);});
 canvas.addEventListener("click",e=>{const kind=$("#editKind").value;if(!editMode||!(kind==="signal"||kind==="ped_signal"))return;e.stopImmediatePropagation();const point=screenToWorld(e),limit=Math.min(60,24/Math.max(.05,view.scale));let nearest=null,distance=limit;for(const node of roadCoreGraph?.nodes||[]){if((node.segment_ids||[]).length<3)continue;const d=Math.hypot(point[0]-node.x,point[1]-node.y);if(d<distance){nearest=node;distance=d;}}if(!nearest){$("#editStatus").textContent="Klikni na existujúcu križovatku s tromi alebo viacerými cestami.";return;}const action=kind==="signal"?{type:"set_node_type",node_id:nearest.id,node_type:nearest.type==="traffic_light"?"priority":"traffic_light"}:{type:"toggle_ped_signal",node_id:nearest.id};sendRoadAction(action).then(data=>{if(!data?.changed)return;$("#editStatus").textContent=kind==="signal"?(action.node_type==="traffic_light"?"Semafor pridaný do križovatky.":"Semafor odstránený; križovatka má prednosť."):(data.enabled?"Križovatka dostala signál pre chodcov a semafor.":"Značka semafora pre chodcov odstránená.");});});
 canvas.addEventListener("click",e=>{if(!editMode||$("#editKind").value!=="crossing")return;e.stopImmediatePropagation();const road=nearestGraphRoad(screenToWorld(e));if(!road){$("#editStatus").textContent="Klikni priamo na cestu, kde chceš pridať alebo odstrániť priechod.";return;}sendRoadAction({type:"toggle_crosswalk_at",segment_id:road.segmentId,point:road.point}).then(data=>{if(data?.changed)$("#editStatus").textContent=data.enabled?"Priechod pridaný do grafu a mapy.":"Priechod odstránený z grafu a mapy.";});});
 canvas.addEventListener("click",e=>{if(!editMode||$("#editKind").value!=="roundabout")return;e.stopImmediatePropagation();const point=snapRoadPoint(screenToWorld(e),null);$("#editStatus").textContent="Vytváram kruhový objazd…";sendRoadAction({type:"roundabout",point,radius:Number($("#roundaboutRadius").value),roundabout_lanes:Number($("#roundaboutLanes").value)}).then(data=>{if(data?.changed)$("#editStatus").textContent=data.message;});});
 canvas.addEventListener("click",e=>{if(!editMode||$("#editKind").value!=="lane_connection"||!selectedLaneStart)return;const point=screenToWorld(e),junction=selectedLaneStart.node,candidates=(junction.automaticConnections||junction.connections||[]).filter(item=>item.in_lane===selectedLaneStart.lane.key);let best=null,distance=Infinity;candidates.forEach((connection,index)=>{const current=laneTurnArrowDistance(point,junction,connection,index);if(current<distance){distance=current;best=connection;}});if(!best||distance>7/Math.max(.05,view.scale))return;const nodeId=junction.nodeId;selectedLaneStart=null;e.stopImmediatePropagation();sendRoadAction({type:"connect_lanes",node_id:nodeId,in_lane:best.in_lane,out_lane:best.out_lane}).then(data=>{if(data?.changed)$("#editStatus").textContent="Šípka križovatky prepnutá.";});});
 canvas.addEventListener("click",e=>{if(!editMode)return;const p=screenToWorld(e),k=$("#editKind").value;if(k==="move_node"){return;}if(k==="junction"){let nearest=null,distance=22/Math.max(.05,view.scale);for(const node of roadCoreJunctions){const d=Math.hypot(p[0]-node.center[0],p[1]-node.center[1]);if(d<distance){nearest=node;distance=d;}}if(!nearest){$("#editStatus").textContent="Klikni bližšie k uzlu križovatky.";return;}selectedRoadNode=nearest.nodeId;$("#nodeType").value=nearest.type||"priority";const graphNode=roadCoreGraph?.nodes?.find(item=>item.id===nearest.nodeId);$("#selectedNodeLabel").textContent=`Uzol ${nearest.nodeId} · ${nearest.lanes?.length||0} pruhov`;$("#nodeConnections").textContent=graphNode?.manual_connections?`Ručne nastavené spojenia: ${graphNode.connections.length}`:"Spojenia jazdných pruhov: automaticky podľa grafu.";$("#signalPlan").value=graphNode?.signal_plan?.phases?.map((phase,index)=>`${graphNode.signal_plan.durations[index]} | ${phase.join(", ")}`).join("\n")||"";$("#editStatus").textContent="Uzol vybraný. Nastav prednosť, spojenia alebo semafor.";return;}if(k==="delete_node"){let nearest=null,distance=18/Math.max(.05,view.scale);for(const node of roadCoreNodes){const d=Math.hypot(p[0]-node.point[0],p[1]-node.point[1]);if(d<distance){nearest=node;distance=d;}}if(!nearest){$("#editStatus").textContent="Klikni na uzol vlastnej cesty, ktorý chceš odstrániť.";return;}const marker=editItems.find(item=>item.kind==="intersection"&&item.point&&Math.hypot(item.point[0]-nearest.point[0],item.point[1]-nearest.point[1])<2),junctionId=marker?.junctionId;sendRoadAction({type:"remove_node",node_id:nearest.id}).then(async data=>{if(!data?.changed)return;if(junctionId){editItems=editItems.filter(item=>item.junctionId!==junctionId);saveEdit();await rebuildRoadCore();}$("#editStatus").textContent="Uzol a pripojené cesty odstránené; zmena sa dá vrátiť.";});return;}if(k==="delete"){deleteAt(p);return;}if(k==="upgrade"){upgradeRoadAt(p);return;}if(k==="slip_lane_convert"){convertRoadToSlipLane(p);return;}if(k==="road"||k==="slip_lane"){if(!roadStart){roadStart=snapRoadPoint(p,null);roadControl=null;updateLocalRoadPreview(roadStart);}const settings=k==="slip_lane"?{mode:"curve",lanes_forward:1,lanes_reverse:0,sidewalk_width:0,speed_limit:13.888889}:roadSettings();sendRoadAction({type:"click",point:snapRoadPoint(p,roadStart),snap_radius:lastSnap?snapRadiusForView():0,...settings,role:k==="slip_lane"?"slip_lane":"road"}).then(data=>{const event=data?.event;if(!event)return;const message=event.message;if(message==="Začiatok vybraný"){roadStart=event.snap?.point||snapRoadPoint(p);roadControl=null;}else if(message==="Bod oblúka vybraný"){roadControl=event.snap?.point||snapRoadPoint(p);}else if(event.committed){roadStart=null;roadControl=null;roadCorePreview=null;}if(message)$("#editStatus").textContent=event.committed?(k==="slip_lane"?"Voľný pravý zjazd pridaný a mapa aktualizovaná.":"Cesta pridaná; mapa sa automaticky zostavuje."):message==="Začiatok vybraný"?"Začiatok označený. Posuň kurzor a klikni na koniec cesty.":message==="Bod oblúka vybraný"?"Smer oblúka označený. Posuň kurzor a potvrď koniec.":message;if(event.committed||message==="Začiatok vybraný"||message==="Bod oblúka vybraný")updateLocalRoadPreview(editHover||snapRoadPoint(p));});return;}if(k==="lane_connection"){let hit=null,distance=8/Math.max(.05,view.scale);for(const node of roadCoreJunctions)for(const lane of node.lanes||[]){const d=distanceToPolyline(p,lane.path||[lane.point]);if(d<distance){hit={node,lane};distance=d;}}if(!hit){$("#editStatus").textContent="Klikni priamo na zobrazený jazdný pruh pri križovatke.";return;}if(!selectedLaneStart){if(hit.lane.role!=="in"){$("#editStatus").textContent="Najprv vyber vjazdový pruh.";return;}selectedLaneStart=hit;$("#editStatus").textContent="Vjazd zvolený. Teraz klikni na cieľový výjazdový pruh.";}else{const source=selectedLaneStart;selectedLaneStart=null;if(source.node.nodeId!==hit.node.nodeId||hit.lane.role!=="out"){$("#editStatus").textContent="Vyber výjazdový pruh tej istej križovatky.";return;}sendRoadAction({type:"connect_lanes",node_id:hit.node.nodeId,in_lane:source.lane.key,out_lane:hit.lane.key}).then(data=>{if(data?.changed)$("#editStatus").textContent="Spojenie pruhov uložené do križovatky.";});}return;}if(k==="rail"){if(!editPending){editPending=snapRoadPoint(p);$("#editStatus").textContent="Klikni na koniec prejazdu.";}else{editItems.push({kind:"rail",points:[editPending,snapRoadPoint(p)],lanes:1});editPending=null;saveEdit();rebuildRoadCore();}return;}if(k==="crossing"){const cross=makeCrossing(p);if(cross){const groupId=newRoadEditorSession();cross.groupId=groupId;editItems.push(cross,{kind:"ped_signal",point:cross.points[0],groupId},{kind:"ped_signal",point:cross.points[1],groupId});saveEdit();$("#editStatus").textContent="Prechod zarovnaný kolmo k ceste.";}else $("#editStatus").textContent="Klikni bližšie k ceste, aby sa prechod vedel zarovnať.";}else if(k==="intersection"){addIntersection(p[0],p[1],40);saveEdit();rebuildRoadCore();$("#editStatus").textContent="Križovatka uložená; mapa sa automaticky obnoví.";}else{editItems.push({kind:k,point:snapRoadPoint(p)});saveEdit();$("#editStatus").textContent="Objekt uložený; mapa sa automaticky obnoví.";}});
}
function worldCenter(){return net?.center||[0,0];}
function screenToWorld(e){const r=canvas.getBoundingClientRect();return [(e.clientX-r.left-r.width/2)/view.scale+view.cx,view.cy-(e.clientY-r.top-r.height/2)/view.scale];}
function addSnapLine(cells,line,reference=line,halfWidth=0){for(let i=0;i<line.length-1;i++){const a=line[i],b=line[i+1];if(!a||!b)continue;const segment={a,b,refA:reference[i],refB:reference[i+1],startReference:reference[0],endReference:reference.at(-1),halfWidth},minX=Math.floor(Math.min(a[0],b[0])/snapBucketSize),maxX=Math.floor(Math.max(a[0],b[0])/snapBucketSize),minY=Math.floor(Math.min(a[1],b[1])/snapBucketSize),maxY=Math.floor(Math.max(a[1],b[1])/snapBucketSize);for(let x=minX;x<=maxX;x++)for(let y=minY;y<=maxY;y++){const key=`${x},${y}`,bucket=cells.get(key)||[];bucket.push(segment);cells.set(key,bucket);}}}
function addSnapNode(cells,point){const x=Math.floor(point[0]/snapBucketSize),y=Math.floor(point[1]/snapBucketSize),key=`${x},${y}`,bucket=cells.get(key)||[];bucket.push(point);cells.set(key,bucket);}
function rebuildSnapIndex(){editorSnapCells=new Map();editorSnapNodeCells=new Map();const graph=roadCoreGraph,nodes=new Map((graph?.nodes||[]).map(node=>[node.id,node])),types=new Map((graph?.road_types||[]).map(road=>[road.id,road]));if(graph?.segments?.length){for(const node of nodes.values())addSnapNode(editorSnapNodeCells,[node.x,node.y]);for(const segment of graph.segments){const start=nodes.get(segment.start_node),end=nodes.get(segment.end_node);if(!start||!end)continue;const d0=segment.start_direction||[0,0],d1=segment.end_direction||[0,0],p0=[start.x,start.y],p1=[start.x+d0[0],start.y+d0[1]],p2=[end.x-d1[0],end.y-d1[1]],p3=[end.x,end.y],estimate=Math.hypot(p3[0]-p0[0],p3[1]-p0[1])+Math.hypot(d0[0],d0[1])+Math.hypot(d1[0],d1[1]),count=Math.max(8,Math.min(96,Math.ceil(estimate/8))),points=Array.from({length:count+1},(_,i)=>{const t=i/count,u=1-t;return[u*u*u*p0[0]+3*u*u*t*p1[0]+3*u*t*t*p2[0]+t*t*t*p3[0],u*u*u*p0[1]+3*u*u*t*p1[1]+3*u*t*t*p2[1]+t*t*t*p3[1]];});const lanes=types.get(segment.road_type)?.lanes||[],low=Math.min(...lanes.map(lane=>lane.offset-lane.width/2)),high=Math.max(...lanes.map(lane=>lane.offset+lane.width/2));
if(lanes.length)addSnapLine(editorSnapCells,offsetRoadPath(points,(low+high)/2),points,(high-low)/2);else addSnapLine(editorSnapCells,points);}return;}for(const item of editItems)if(item.kind==="road"||item.kind==="rail")addSnapLine(editorSnapCells,item.points||[]);}
function rebuildBaseSnapIndex(){baseSnapCells=new Map();if(roadCoreGraph?.segments?.length){rebuildSnapIndex();return;}const byEdge=new Map();for(const lane of net?.lanes||[]){if(lane.kind!=="road"||lane.internal)continue;const rows=byEdge.get(lane.edge)||[];rows.push(lane.shape||[]);byEdge.set(lane.edge,rows);}for(const shapes of byEdge.values()){const length=Math.min(...shapes.map(shape=>shape.length));if(length<2)continue;const centerline=Array.from({length},(_,i)=>[shapes.reduce((sum,shape)=>sum+shape[i][0],0)/shapes.length,shapes.reduce((sum,shape)=>sum+shape[i][1],0)/shapes.length]);addSnapLine(baseSnapCells,centerline);}}
function snapRadiusForView(){return Math.min(roadSnapMaxRadius,Math.max(.5,14/Math.max(.05,view.scale)));}
function snapRoadPoint(p,anchor=roadStart){
 const threshold=snapRadiusForView();let best=[...p],distance=threshold,nodeBest=null,nodeDistance=threshold;
 const cellX=Math.floor(p[0]/snapBucketSize),cellY=Math.floor(p[1]/snapBucketSize),radius=Math.ceil(threshold/snapBucketSize)+1,visitedSegments=new Set();
 for(let x=cellX-radius;x<=cellX+radius;x++)for(let y=cellY-radius;y<=cellY+radius;y++){
  for(const segment of editorSnapCells.get(`${x},${y}`)||[]){
   if(visitedSegments.has(segment))continue;visitedSegments.add(segment);
   const {a,b}=segment,dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy||1;
   const t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/length2)),point=[a[0]+t*dx,a[1]+t*dy];
   const centerDistance=Math.hypot(p[0]-point[0],p[1]-point[1]),half=segment.halfWidth||0;
   const d=Math.max(0,centerDistance-half)+Math.min(centerDistance,half)*.001;
   if(d<distance){const ra=segment.refA||a,rb=segment.refB||b;best=[ra[0]+t*(rb[0]-ra[0]),ra[1]+t*(rb[1]-ra[1])];
    const endpoints=[segment.startReference,segment.endReference].filter(Boolean).sort((a,b)=>Math.hypot(best[0]-a[0],best[1]-a[1])-Math.hypot(best[0]-b[0],best[1]-b[1]));
    if(endpoints[0]&&Math.hypot(best[0]-endpoints[0][0],best[1]-endpoints[0][1])<4)best=endpoints[0];
    distance=d;}
  }
  for(const point of editorSnapNodeCells.get(`${x},${y}`)||[]){const d=Math.hypot(p[0]-point[0],p[1]-point[1]);if(d<nodeDistance){nodeBest=point;nodeDistance=d;}}
 }
 if(!editorSnapCells.size)for(const cells of [baseSnapCells])for(let x=cellX-radius;x<=cellX+radius;x++)for(let y=cellY-radius;y<=cellY+radius;y++)for(const segment of cells.get(`${x},${y}`)||[]){const{a,b}=segment,dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/length2)),point=[a[0]+t*dx,a[1]+t*dy],d=Math.hypot(p[0]-point[0],p[1]-point[1]);if(d<distance){best=point;distance=d;}}
 if(nodeBest&&nodeDistance<=threshold&&nodeDistance<=distance+1){best=nodeBest;distance=nodeDistance;}
 lastSnap=distance<threshold;
 const gridEnabled=editMode&&["road","slip_lane"].includes($("#editKind").value)&&$("#roadGridSnap")?.checked;
 if(gridEnabled&&!lastSnap){const size=Number($("#roadGridSize").value)||16;best=[Math.round(p[0]/size)*size,Math.round(p[1]/size)*size];return best;}
 if(anchor&&!lastSnap){const dx=p[0]-anchor[0],dy=p[1]-anchor[1],length=Math.hypot(dx,dy);if(length>1){const step=Math.PI/12,angle=Math.atan2(dy,dx),aligned=Math.round(angle/step)*step,difference=Math.abs(Math.atan2(Math.sin(angle-aligned),Math.cos(angle-aligned)));if(difference<=Math.PI/72)best=[anchor[0]+Math.cos(aligned)*length,anchor[1]+Math.sin(aligned)*length];}}
 return best;
}
function addIntersection(x,y,arm){
 const settings=roadSettings(),forward=settings.lanes_forward,reverse=settings.lanes_reverse,lanes=forward+reverse,w=lanes*3.2;
 const junctionId=newRoadEditorSession(),roadOptions={lanes,lanesForward:forward,lanesReverse:reverse,sidewalkWidth:settings.sidewalk_width,speed:settings.speed_limit};
 editItems.push({kind:"road",points:[[x-arm,y],[x+arm,y]],...roadOptions},{kind:"road",points:[[x,y-arm],[x,y+arm]],...roadOptions},{kind:"intersection",point:[x,y],radius:w*.82,junctionId});
 const off=w/2+3, half=w*1.35, cross=(cx,cy,axis)=>{const perp=[-axis[1],axis[0]],ends=[[cx-perp[0]*half,cy-perp[1]*half],[cx+perp[0]*half,cy+perp[1]*half]],groupId=newRoadEditorSession();editItems.push({kind:"crossing",points:ends,axis,halfWidth:1.5,groupId,junctionId},{kind:"ped_signal",point:ends[0],groupId,junctionId},{kind:"ped_signal",point:ends[1],groupId,junctionId});};
 cross(x-off,y,[1,0]);cross(x+off,y,[1,0]);cross(x,y-off,[0,1]);cross(x,y+off,[0,1]);
 for(const [sx,sy] of [[x-off-2,y-w/2-1],[x+off+2,y+w/2+1],[x+w/2+1,y-off-2],[x-w/2-1,y+off+2]])editItems.push({kind:"signal",point:[sx,sy],junctionId,groupId:newRoadEditorSession()});
}
function nearestRoad(p){let best=null,dist=Infinity;const candidates=editItems.filter(o=>o.kind==="road").map(o=>({points:o.points||[],width:((o.lanesForward??o.lanes??1)+(o.lanesReverse??o.lanes??1))*3.2})),byEdge=new Map();for(const lane of net?.lanes||[]){if(lane.kind!=="road"||lane.internal||!lane.shape?.length)continue;const entry=byEdge.get(lane.edge)||{shapes:[],width:0};entry.shapes.push(lane.shape);entry.width+=+lane.width||3.2;byEdge.set(lane.edge,entry);}const directed=[];for(const entry of byEdge.values()){const n=Math.min(...entry.shapes.map(shape=>shape.length));if(n<2)continue;const points=Array.from({length:n},(_,i)=>[entry.shapes.reduce((sum,shape)=>sum+shape[Math.round(i*(shape.length-1)/(n-1))][0],0)/entry.shapes.length,entry.shapes.reduce((sum,shape)=>sum+shape[Math.round(i*(shape.length-1)/(n-1))][1],0)/entry.shapes.length]);directed.push({points,width:entry.width});}const paired=new Set();for(let i=0;i<directed.length;i++){if(paired.has(i))continue;const a=directed[i],a0=a.points[0],a1=a.points.at(-1);let mate=-1,mateScore=Infinity;for(let j=i+1;j<directed.length;j++){if(paired.has(j))continue;const b=directed[j],b0=b.points[0],b1=b.points.at(-1),dot=(a1[0]-a0[0])*(b1[0]-b0[0])+(a1[1]-a0[1])*(b1[1]-b0[1]);if(dot>=0)continue;const score=Math.max(Math.hypot(a0[0]-b1[0],a0[1]-b1[1]),Math.hypot(a1[0]-b0[0],a1[1]-b0[1])),limit=Math.max(8,(a.width+b.width)*.5+2);if(score<limit&&score<mateScore){mate=j;mateScore=score;}}if(mate<0){candidates.push(a);continue;}paired.add(i);paired.add(mate);const b=directed[mate],n=Math.min(a.points.length,b.points.length),points=Array.from({length:n},(_,k)=>{const ia=Math.round(k*(a.points.length-1)/(n-1)),ib=Math.round((n-1-k)*(b.points.length-1)/(n-1));return[(a.points[ia][0]+b.points[ib][0])/2,(a.points[ia][1]+b.points[ib][1])/2];});candidates.push({points,width:a.width+b.width});}for(let i=0;i<directed.length;i++)if(!paired.has(i)&&!candidates.includes(directed[i]))candidates.push(directed[i]);for(const road of candidates){const points=road.points||[];for(let i=0;i<points.length-1;i++){const a=points[i],b=points[i+1],dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/length2)),proj=[a[0]+dx*t,a[1]+dy*t],d=Math.hypot(p[0]-proj[0],p[1]-proj[1]);if(d<dist){dist=d;const length=Math.sqrt(length2);best={proj,axis:[dx/length,dy/length],width:road.width};}}}return dist<40?best:null;}
function makeCrossing(p){const r=nearestRoad(p);if(!r)return null;const perp=[-r.axis[1],r.axis[0]],half=r.width/2+0.7;return {kind:"crossing",points:[[r.proj[0]-perp[0]*half,r.proj[1]-perp[1]*half],[r.proj[0]+perp[0]*half,r.proj[1]+perp[1]*half]],axis:r.axis,halfWidth:1.6};}
function nearestGraphRoad(point){
 const graph=roadCoreGraph;if(!graph?.nodes?.length||!graph?.segments?.length)return null;
 const nodes=new Map(graph.nodes.map(node=>[node.id,node])),types=new Map(graph.road_types.map(road=>[road.id,road]));
 const maxDistance=Math.min(60,24/Math.max(.05,view.scale));let best=null;
 for(const segment of graph.segments){
  const start=nodes.get(segment.start_node),end=nodes.get(segment.end_node),lanes=types.get(segment.road_type)?.lanes||[];
  if(!start||!end||!lanes.length)continue;
  const low=Math.min(...lanes.map(l=>l.offset-l.width/2)),high=Math.max(...lanes.map(l=>l.offset+l.width/2));
  const p0=[start.x,start.y],p1=[start.x+segment.start_direction[0],start.y+segment.start_direction[1]],p3=[end.x,end.y],p2=[end.x-segment.end_direction[0],end.y-segment.end_direction[1]];
  const reference=Array.from({length:33},(_,i)=>{const t=i/32,u=1-t;return [u*u*u*p0[0]+3*u*u*t*p1[0]+3*u*t*t*p2[0]+t*t*t*p3[0],u*u*u*p0[1]+3*u*u*t*p1[1]+3*u*t*t*p2[1]+t*t*t*p3[1]];});
  const shape=offsetRoadPath(reference,(low+high)/2);
  for(let i=1;i<shape.length;i++){
   const a=shape[i-1],b=shape[i],dx=b[0]-a[0],dy=b[1]-a[1],size=dx*dx+dy*dy||1;
   const t=Math.max(0,Math.min(1,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/size));
   const separation=Math.hypot(point[0]-a[0]-dx*t,point[1]-a[1]-dy*t),half=(high-low)/2;
   const distance=Math.max(0,separation-half)+Math.min(separation,half)*.001;
   if(distance<maxDistance&&(!best||distance<best.distance))best={segmentId:segment.id,point:[reference[i-1][0]+(reference[i][0]-reference[i-1][0])*t,reference[i-1][1]+(reference[i][1]-reference[i-1][1])*t],distance};
  }
 }
 return best;
}

function roadItemAt(p){let idx=-1,best=12/Math.max(.05,view.scale);editItems.forEach((item,i)=>{if(item.kind!=="road")return;const points=item.points||[];for(let j=0;j<points.length-1;j++){const a=points[j],b=points[j+1],dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/length2)),d=Math.hypot(p[0]-a[0]-dx*t,p[1]-a[1]-dy*t);if(d<best){best=d;idx=i;}}});return idx;}
function deleteAt(p){let idx=-1,best=10/Math.max(.05,view.scale);editItems.forEach((o,i)=>{if(o.kind==="road")return;const points=o.points||[];if(points.length>1){for(let j=0;j<points.length-1;j++){const a=points[j],b=points[j+1],dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/length2)),d=Math.hypot(p[0]-a[0]-dx*t,p[1]-a[1]-dy*t);if(d<best){best=d;idx=i;}}}else{const q=o.point||points[0];if(q){const d=Math.hypot(p[0]-q[0],p[1]-q[1]);if(d<best){best=d;idx=i;}}}});if(idx<0){const road=nearestGraphRoad(p);if(road){sendRoadAction({type:"remove_segment",segment_id:road.segmentId}).then(data=>{if(data?.changed)$("#editStatus").textContent="Cesta odstránená; zmenu môžeš vrátiť.";});return;}}if(idx>=0){const target=editItems[idx],groupId=target.groupId,junctionId=target.kind==="intersection"?target.junctionId:null;if(groupId)editItems=editItems.filter(item=>item.groupId!==groupId);else if(junctionId)editItems=editItems.filter(item=>item.junctionId!==junctionId);else editItems.splice(idx,1);saveEdit();$("#editStatus").textContent="Objekt odstránený. Kliknutím môžeš vymazať ďalší.";}else $("#editStatus").textContent="Klikni na bod alebo čiaru objektu, ktorý chceš vymazať.";}
async function upgradeRoadAt(p){
 const road=nearestGraphRoad(p);if(!road){$("#editStatus").textContent="Klikni na cestu, ktorú chceš upraviť.";return false;}
 const data=await sendRoadAction({type:"upgrade_segment",segment_id:road.segmentId,...roadSettings()});
 if(data?.changed)$("#editStatus").textContent="Cesta upravená; ostatné križovatky, priechody a semafory zostali zachované.";
 return !!data?.changed;
}
async function convertRoadToSlipLane(p){
 const road=nearestGraphRoad(p);if(!road){$("#editStatus").textContent="Klikni na existujúcu cestu, ktorú chceš zmeniť na voľný zjazd.";return false;}
 const data=await sendRoadAction({type:"convert_slip_lane",segment_id:road.segmentId});
 if(data?.changed)$("#editStatus").textContent="Cesta je jednosmerný voľný zjazd. Zmenu môžeš vrátiť.";
 return !!data?.changed;
}

function updateHistoryButtons(){
 $("#editUndo").disabled=!editorUndoStack.length;$("#editRedo").disabled=!editorRedoStack.length;
}
function saveEdit(){
 const next=JSON.stringify(editItems),snapshot=JSON.stringify({network:roadCoreGraph,items:editItems});
 const changed=editorSavedSnapshot!==null&&editorSavedSnapshot!==snapshot;
 if(!replayingEditHistory&&changed){editorUndoStack.push(editorSavedSnapshot);if(editorUndoStack.length>100)editorUndoStack.shift();editorRedoStack=[];}
 editorSavedSnapshot=snapshot;localStorage.setItem("road-editor-items",next);updateHistoryButtons();
 if(changed){editorRevision++;networkDirty=true;staticDirty=true;rebuildSnapIndex();scheduleNetworkApply();}return changed;
}
async function restoreEditorHistory(source,destination){
 await roadCoreQueue;if(!source.length||replayingEditHistory)return;
 const current=editorSavedSnapshot,target=source.pop(),snapshot=JSON.parse(target),previousItems=editItems;
 replayingEditHistory=true;editItems=snapshot.items;
 try{
  const data=await sendRoadAction({type:"load_graph",network:snapshot.network,items:editItems});
  if(data){destination.push(current);selectedRoadNode=null;selectedLaneStart=null;$("#editStatus").textContent="Mapa obnovená vrátane križovatiek, semaforov a priechodov.";}
  else{source.push(target);editItems=previousItems;}
 }finally{replayingEditHistory=false;updateHistoryButtons();}
}
function drawLaneArrow(points,forward,lanesForward=1,lanesReverse=1,laneWidth=3.2){
 const forwardCount=Math.max(0,Number(lanesForward)||0),reverseCount=Math.max(0,Number(lanesReverse)||0),total=forwardCount+reverseCount;
 if(points.length<2||!(forward?forwardCount:reverseCount)||!total)return;
 // Match right-hand traffic: forward lanes occupy the negative-normal side,
 // reverse lanes the positive side. Put the arrow in the lane beside the
 // centre divider rather than shifting it along the road axis.
 const dividerOffset=-total*laneWidth/2+forwardCount*laneWidth;
 const laneOffset=dividerOffset+(forward?-1:1)*laneWidth/2;
 const lanePath=offsetRoadPath(points,laneOffset),i=Math.max(0,Math.floor((lanePath.length-2)/2)),a=lanePath[i],b=lanePath[i+1];
 if(!a||!b)return;
 const p=[(a[0]+b[0])/2,(a[1]+b[1])/2],angle=Math.atan2(b[1]-a[1],b[0]-a[0])+(forward?0:Math.PI),[x,y]=W2S(...p),size=Math.max(4,px(1.35));
 ctx.save();ctx.translate(x,y);ctx.rotate(-angle);ctx.beginPath();ctx.moveTo(size,0);ctx.lineTo(-size*.65,-size*.55);ctx.lineTo(-size*.4,0);ctx.lineTo(-size*.65,size*.55);ctx.closePath();ctx.fillStyle="#e8edf2";ctx.fill();ctx.restore();
}
function roadLaneMarkings(forward,reverse,laneWidth=3.2){const total=forward+reverse,marks=[];for(let boundary=1;boundary<total;boundary++){marks.push({offset:-total*laneWidth/2+boundary*laneWidth,style:forward>0&&reverse>0&&boundary===forward?"solid":"dashed"});}return marks;}
function trimPolyline(points,startDistance,endDistance){
 if(points.length<2)return[];
 const lengths=points.slice(1).map((p,i)=>Math.hypot(p[0]-points[i][0],p[1]-points[i][1]));
 const total=lengths.reduce((a,b)=>a+b,0);
 if(total<=startDistance+endDistance+.1)return[];
 const at=distance=>{let walked=0;for(let i=0;i<lengths.length;i++){const length=lengths[i];if(walked+length>=distance){const t=length?(distance-walked)/length:0;return[points[i][0]+(points[i+1][0]-points[i][0])*t,points[i][1]+(points[i+1][1]-points[i][1])*t];}walked+=length;}return points.at(-1);};
 const result=[at(startDistance)];let walked=0;
 for(let i=1;i<points.length-1;i++){walked+=lengths[i-1];if(startDistance<walked&&walked<total-endDistance)result.push(points[i]);}
 result.push(at(total-endDistance));return result;
}
function drawRoadLaneMarkings(points,forward,reverse,laneWidth=3.2){
 if(points.length<2)return;
 const isJunction=p=>roadCoreJunctions.some(j=>j.center&&Math.hypot(j.center[0]-p[0],j.center[1]-p[1])<1);
 for(const mark of roadLaneMarkings(forward,reverse,laneWidth)){
  let shifted=offsetRoadPath(points,mark.offset);
  if(mark.style==="solid")shifted=trimPolyline(shifted,isJunction(points[0])?7:0,isJunction(points.at(-1))?7:0);
  if(shifted.length<2)continue;
  ctx.beginPath();for(const [index,p] of shifted.entries()){const q=W2S(...p);if(index)ctx.lineTo(...q);else ctx.moveTo(...q);}
  ctx.strokeStyle="#e4e8ec";ctx.lineWidth=Math.max(1.5,px(mark.style==="solid"?.2:.16));
  const dash=Math.max(3,px(2.2));ctx.setLineDash(mark.style==="dashed"?[dash,dash]:[]);ctx.stroke();
 }
 ctx.setLineDash([]);
}
function drawDedicatedLaneMarkings(points,forwardKinds=[],reverseKinds=[]){
 for(const [direction,kinds] of [["forward",forwardKinds],["backward",reverseKinds]])for(let index=0;index<kinds.length;index++){
  const kind=kinds[index];if(kind!=="bus"&&kind!=="bicycle")continue;
  const offset=(direction==="forward"?-1:1)*(index+.5)*3.2;
  polyline(ctx,offsetRoadPath(points,offset));ctx.strokeStyle=kind==="bus"?"#f0a343":"#48bb78";ctx.lineWidth=Math.max(1,px(.55));ctx.setLineDash([px(1.1),px(.8)]);ctx.stroke();ctx.setLineDash([]);
 }
}
function laneTurnCurve(junction,connection,index){
 const lanes=new Map((junction.lanes||[]).map(lane=>[lane.key,lane])),from=lanes.get(connection.in_lane),to=lanes.get(connection.out_lane);
 if(!from||!to||from.role!=="in"||to.role!=="out")return null;
 const center=junction.center,shrink=.68,offset=(index%3-1)*.45;
 const start=[center[0]+(from.point[0]-center[0])*shrink,center[1]+(from.point[1]-center[1])*shrink];
 const end=[center[0]+(to.point[0]-center[0])*shrink,center[1]+(to.point[1]-center[1])*shrink];
 const dx=end[0]-start[0],dy=end[1]-start[1],length=Math.hypot(dx,dy)||1;
 return{start,control:[center[0]-dy/length*offset,center[1]+dx/length*offset],end};
}
function laneTurnArrowDistance(point,junction,connection,index){
 const curve=laneTurnCurve(junction,connection,index);if(!curve)return Infinity;
 const {start,control,end}=curve;let best=Infinity,previous=start;
 for(let step=1;step<=16;step++){
  const t=step/16,u=1-t,current=[u*u*start[0]+2*u*t*control[0]+t*t*end[0],u*u*start[1]+2*u*t*control[1]+t*t*end[1]],dx=current[0]-previous[0],dy=current[1]-previous[1],length2=dx*dx+dy*dy||1;
  const fraction=Math.max(0,Math.min(1,((point[0]-previous[0])*dx+(point[1]-previous[1])*dy)/length2));
  best=Math.min(best,Math.hypot(point[0]-previous[0]-dx*fraction,point[1]-previous[1]-dy*fraction));previous=current;
 }
 return best;
}
function drawLaneTurnArrow(junction,connection,enabled,index){
 const curve=laneTurnCurve(junction,connection,index);if(!curve)return;
 const a=W2S(...curve.start),b=W2S(...curve.control),c=W2S(...curve.end);
 ctx.beginPath();ctx.moveTo(...a);ctx.quadraticCurveTo(...b,...c);ctx.strokeStyle=enabled?"#16a34a":"#ef4444";ctx.lineWidth=Math.max(2,px(.32));ctx.setLineDash(enabled?[]:[px(.55),px(.4)]);ctx.stroke();ctx.setLineDash([]);
 const angle=Math.atan2(c[1]-b[1],c[0]-b[0]),size=Math.max(4,px(.72)),back=[c[0]-Math.cos(angle)*size,c[1]-Math.sin(angle)*size],side=size*.55;
 ctx.beginPath();ctx.moveTo(...c);ctx.lineTo(back[0]-Math.sin(angle)*side,back[1]+Math.cos(angle)*side);ctx.lineTo(back[0]+Math.sin(angle)*side,back[1]-Math.cos(angle)*side);ctx.closePath();ctx.fillStyle=enabled?"#16a34a":"#ef4444";ctx.fill();
}
function offsetRoadPath(points,offset){return points.map((p,i)=>{const normals=[];for(const j of [i-1,i]){if(j<0||j>=points.length-1)continue;const a=points[j],b=points[j+1],dx=b[0]-a[0],dy=b[1]-a[1],length=Math.hypot(dx,dy)||1;normals.push([-dy/length,dx/length]);}let nx=normals.reduce((sum,n)=>sum+n[0],0),ny=normals.reduce((sum,n)=>sum+n[1],0),length=Math.hypot(nx,ny);if(length<1e-8){[nx,ny]=normals.at(-1)||[0,1];length=1;}const last=normals.at(-1)||[0,1],projection=Math.max(.35,(nx*last[0]+ny*last[1])/length);let scale=offset/projection;const limit=Math.max(Math.abs(offset),.1)*3;scale=Math.max(-limit,Math.min(limit,scale));return[p[0]+nx/length*scale,p[1]+ny/length*scale];});}
function drawCrosswalkMarking(item, context=ctx){
 if(!item.points||item.points.length<2)return;
 const first=item.points[0],last=item.points.at(-1),dx=last[0]-first[0],dy=last[1]-first[1],span=Math.hypot(dx,dy);
 if(span<.1)return;
 const across=[dx/span,dy/span],axis=item.axis||[-across[1],across[0]],half=item.halfWidth||1.5;
 context.save();context.lineCap="butt";context.strokeStyle=COLORS.zebra;context.lineWidth=Math.min(px(.45),px(span));
 for(let distance=.3;distance<span-.2;distance+=.8){
  const x=first[0]+across[0]*distance,y=first[1]+across[1]*distance;
  const a=W2S(x-axis[0]*half,y-axis[1]*half),b=W2S(x+axis[0]*half,y+axis[1]*half);
  context.beginPath();context.moveTo(...a);context.lineTo(...b);context.stroke();
 }
 context.restore();
}
function drawTrafficLamp(point,color,pedestrian=false){
 const [x,y]=W2S(...point),r=Math.max(pedestrian?2.5:3,px(pedestrian?.4:.5));
 ctx.save();ctx.fillStyle="#26313a";ctx.fillRect(x-r*.85,y-r*1.45,r*1.7,r*2.9);
 ctx.beginPath();ctx.arc(x,y,r*.58,0,Math.PI*2);ctx.fillStyle=color;ctx.fill();ctx.restore();
}
function drawGraphSignalPreview(){
 for(const junction of roadCoreJunctions){
  if(junction.type!=="traffic_light")continue;
  for(const signal of junction.signals||[])drawTrafficLamp(signal.point,COLORS.r);
  for(const crossing of junction.pedSignals||[])for(const point of crossing.points)drawTrafficLamp(point,COLORS.r,true);
 }
}
function drawYieldSigns(signs){
 for(const sign of signs){
  const [x,y]=W2S(...sign.point),size=Math.max(4,px(1));
  ctx.save();ctx.beginPath();ctx.moveTo(x-size,y-size*.7);ctx.lineTo(x+size,y-size*.7);ctx.lineTo(x,y+size);ctx.closePath();
  ctx.fillStyle="#fff";ctx.fill();ctx.strokeStyle="#dc2626";ctx.lineWidth=Math.max(1.5,px(.25));ctx.stroke();ctx.restore();
 }
}
function drawEditItems(){
 if(networkDirty&&roadCoreSurfaces)drawRoadSurfaces(ctx,roadCoreSurfaces,true);
 const showRoadOverlay=(!networkIncludesEdits||networkDirty)&&!roadCoreSurfaces;
 const roads=(showRoadOverlay?editItems.filter(o=>o.kind==="road"||o.kind==="rail"):[]).sort((a,b)=>((a.elevationStart??0)+(a.elevationEnd??0))-((b.elevationStart??0)+(b.elevationEnd??0))),structureRoads=editItems.filter(o=>o.kind==="road"&&o.structure&&o.structure!=="ground"),nodes=showRoadOverlay?editItems.filter(o=>o.kind==="intersection"):[],showObjectOverlay=!networkIncludesEdits||networkDirty,crossings=showObjectOverlay?editItems.filter(o=>o.kind==="crossing"):[],symbols=showObjectOverlay?editItems.filter(o=>o.kind==="signal"||o.kind==="ped_signal"):[];
 const laneConnections=editItems.filter(o=>o.kind==="lane_connection");
 if(editMode&&$("#roadGridSnap")?.checked){const dpr=window.devicePixelRatio||1,size=Number($("#roadGridSize").value)||16,step=px(size);if(step>=12){const halfW=canvas.width/(2*dpr*view.scale),halfH=canvas.height/(2*dpr*view.scale),x0=Math.ceil((view.cx-halfW)/size)*size,x1=view.cx+halfW,y0=Math.ceil((view.cy-halfH)/size)*size,y1=view.cy+halfH;ctx.fillStyle="#64748b55";for(let x=x0;x<=x1;x+=size)for(let y=y0;y<=y1;y+=size){const point=W2S(x,y);ctx.beginPath();ctx.arc(point[0],point[1],1.2*dpr,0,Math.PI*2);ctx.fill();}}}
 if(showRoadOverlay)for(const junction of roadCoreJunctions){if(junction.bend&&junction.sidewalkSurface?.length>2){polyline(ctx,junction.sidewalkSurface);ctx.closePath();ctx.fillStyle=COLORS.sidewalk;ctx.fill();}}
 if(showRoadOverlay)for(const o of roads){if(o.kind!=="road")continue;const points=o.points||[],forward=o.lanesForward??o.lanes??1,reverse=o.lanesReverse??o.lanes??1,lanes=forward+reverse,roadWidth=Math.max(1,lanes)*3.2,sidewalk=o.sidewalkWidth==null?2.5:Math.max(0,+o.sidewalkWidth||0);if(points.length<2||sidewalk<=0)continue;strokeLaneShape(ctx,{shape:points,round_start:o.roundStart,round_end:o.roundEnd},COLORS.sidewalk,roadWidth+2*sidewalk);}
 if(showRoadOverlay){
  // Paint every road edge first. If each road paints its own edge and asphalt
  // together, a later perpendicular road can put its gray edge back over the
  // earlier road's carriageway at their shared node.
  for(const o of roads){
   const points=o.points||[];if(points.length<2)continue;
   const forward=o.lanesForward??o.lanes??1,reverse=o.lanesReverse??o.lanes??1;
   const width=Math.max(1,(o.kind==="road"?forward+reverse:1))*3.2;
   strokeLaneShape(ctx,{shape:points,round_start:o.roundStart,round_end:o.roundEnd},
    o.structure==="bridge"?"#aeb6bf":o.structure==="tunnel"?"#252a30":"#c5cbd0",
    width+(o.structure==="bridge"?3:2));
  }
  // Then lay down all carriageways over those edges before drawing any lane
  // marks. This leaves no sidewalk-colored strip where roads cross.
  for(const o of roads){
   const points=o.points||[];if(points.length<2)continue;
   const forward=o.lanesForward??o.lanes??1,reverse=o.lanesReverse??o.lanes??1;
   const width=Math.max(1,(o.kind==="road"?forward+reverse:1))*3.2;
   const color=o.kind!=="road"?"#343a40":o.structure==="tunnel"?"#383e45":COLORS.asphalt;
   strokeLaneShape(ctx,{shape:points,round_start:o.roundStart,round_end:o.roundEnd},color,width);
  }
  for(const o of roads){
   if(o.kind!=="road")continue;
   const points=o.points||[];if(points.length<2)continue;
   const forward=o.lanesForward??o.lanes??1,reverse=o.lanesReverse??o.lanes??1;
   drawRoadLaneMarkings(points,forward,reverse);
   drawDedicatedLaneMarkings(points,o.laneKindsForward,o.laneKindsReverse);
   if(forward)drawLaneArrow(points,true,forward,reverse);
   if(reverse)drawLaneArrow(points,false,forward,reverse);
  }
 }
 // Draw the asphalt hub after road shoulders so sidewalk strokes cannot paint
 // gray wedges across the junction or leave triangular gaps at road joins.
 if(!roadCoreSurfaces&&(showRoadOverlay||editMode))for(const junction of roadCoreJunctions){if(junction.surface?.length>2){polyline(ctx,junction.surface);ctx.closePath();ctx.fillStyle=COLORS.asphalt;ctx.fill();}}
 if(!showRoadOverlay)for(const road of structureRoads){const points=road.points||[],forward=road.lanesForward??road.lanes??1,reverse=road.lanesReverse??road.lanes??1,width=Math.max(1,forward+reverse)*3.2;if(points.length<2)continue;ctx.save();ctx.lineCap="round";ctx.setLineDash(road.structure==="tunnel"?[px(2),px(1.5)]:[]);for(const side of [-1,1]){polyline(ctx,offsetRoadPath(points,side*(width/2+.5)));ctx.strokeStyle=road.structure==="bridge"?"#aeb6bf":"#252a30";ctx.lineWidth=Math.max(1.5,px(.55));ctx.stroke();}ctx.setLineDash([]);ctx.restore();}
 for(const item of laneConnections){const points=item.points||[];if(points.length<2)continue;const a=W2S(...points[0]),b=W2S(...points[1]),angle=Math.atan2(b[1]-a[1],b[0]-a[0]);ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.strokeStyle="#0284c7";ctx.lineWidth=Math.max(2,px(.38));ctx.stroke();ctx.beginPath();ctx.moveTo(b[0],b[1]);ctx.lineTo(b[0]-8*Math.cos(angle-.45),b[1]-8*Math.sin(angle-.45));ctx.lineTo(b[0]-8*Math.cos(angle+.45),b[1]-8*Math.sin(angle+.45));ctx.closePath();ctx.fillStyle="#0284c7";ctx.fill();}
 if(editMode&&$("#editKind").value==="move_node"){for(const node of roadCoreNodes){const[x,y]=W2S(...node.point);ctx.beginPath();ctx.arc(x,y,Math.max(5,px(.9)),0,Math.PI*2);ctx.fillStyle="#f59e0b";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.stroke();}if(roadNodeDrag){const[x,y]=W2S(...roadNodeDrag.point);ctx.beginPath();ctx.arc(x,y,Math.max(7,px(1.2)),0,Math.PI*2);ctx.fillStyle="#16a34a";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=2;ctx.stroke();}}
 if(editMode&&$("#editKind").value==="lane_connection"){
  for(const junction of roadCoreJunctions){
   if(selectedLaneStart?.node.nodeId!==junction.nodeId)continue;
   const candidates=junction.automaticConnections||junction.connections||[],enabled=new Set((junction.connections||[]).map(item=>`${item.in_lane}>${item.out_lane}`));
   candidates.filter(item=>item.in_lane===selectedLaneStart.lane.key).forEach((item,index)=>drawLaneTurnArrow(junction,item,enabled.has(`${item.in_lane}>${item.out_lane}`),index));
  }
  for(const junction of roadCoreJunctions)for(const lane of junction.lanes||[]){const[x,y]=W2S(...lane.point);ctx.beginPath();ctx.arc(x,y,Math.max(4,px(.85)),0,Math.PI*2);ctx.fillStyle=lane.role==="in"?"#16a34a":"#2563eb";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=1;ctx.stroke();ctx.fillStyle="#fff";ctx.font=`${Math.max(8,px(2))}px sans-serif`;ctx.textAlign="center";ctx.textBaseline="middle";ctx.fillText(lane.role==="in"?"↓":"↑",x,y);}
 }
 if(editMode&&selectedRoadNode){const node=roadCoreJunctions.find(item=>item.nodeId===selectedRoadNode);if(node){const[x,y]=W2S(...node.center);ctx.beginPath();ctx.arc(x,y,Math.max(8,px(2)),0,Math.PI*2);ctx.strokeStyle="#f59e0b";ctx.lineWidth=2;ctx.stroke();}}
 // Junction corner curves define the asphalt hub polygon. Stroking them in
 // sidewalk gray here paints a false curb across the middle of the junction.
 if(editMode&&roadStart&&editHover&&["road","slip_lane"].includes($("#editKind").value)&&$("#roadCircleGuide")?.checked){const center=W2S(...roadStart),cursor=W2S(...editHover),radius=Math.hypot(cursor[0]-center[0],cursor[1]-center[1]);if(radius>8){ctx.beginPath();ctx.arc(center[0],center[1],radius,0,Math.PI*2);ctx.strokeStyle="#2563eb66";ctx.lineWidth=1;ctx.setLineDash([5,5]);ctx.stroke();ctx.setLineDash([]);}}
 if(editMode&&editHover){const p=W2S(...editHover);ctx.beginPath();ctx.arc(p[0],p[1],lastSnap?7:4,0,Math.PI*2);ctx.fillStyle=lastSnap?"#16a34a":"#2563eb";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=2;ctx.stroke();if(editPending){const target=editControl||editHover;polyline(ctx,[editPending,target]);ctx.strokeStyle="#2563ebaa";ctx.lineWidth=px(1.2);ctx.setLineDash([px(2),px(1.5)]);ctx.stroke();ctx.setLineDash([]);}}
 if(editMode&&editHover&&$("#editKind").value==="roundabout"){
  const [x,y]=W2S(...editHover),radius=px(Number($("#roundaboutRadius").value)),width=px(Number($("#roundaboutLanes").value)*3.2);
  ctx.save();ctx.globalAlpha=.6;ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.strokeStyle="#16a34a";ctx.lineWidth=width;ctx.stroke();ctx.restore();
 }
 if(editMode&&roadCorePreview?.points?.length>1){polyline(ctx,roadCorePreview.points);ctx.strokeStyle=roadCorePreview.color;ctx.lineWidth=px(Math.max(1,($("#editKind").value==="slip_lane"?1:(+$("#editLanes")?.value||1))*3.2));ctx.lineCap="round";ctx.setLineDash([px(2),px(1.5)]);ctx.stroke();ctx.setLineDash([]);}
 // Round asphalt islands cover segment ends and turn seams; curved guides show vehicle turns inside junction.
 for(const o of nodes){const [x,y]=W2S(...o.point);ctx.beginPath();ctx.arc(x,y,Math.max(3,px(.5)),0,Math.PI*2);ctx.fillStyle="#f59e0b";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.stroke();}
 if(editMode&&networkDirty)drawGraphSignalPreview();
 if(networkDirty)for(const crossing of roadCoreCrossings)drawCrosswalkMarking(crossing);
 for(const crossing of crossings)drawCrosswalkMarking(crossing);
 drawYieldSigns(networkDirty?roadCoreJunctions.flatMap(junction=>junction.yieldSigns||[]):net.yield_signs||[]);
 for(const o of symbols){const [sx,sy]=W2S(...o.point),r=Math.max(4,px(o.kind==="signal"?1.4:.85));ctx.fillStyle="#26313a";ctx.fillRect(sx-r*.7,sy-r*1.6,r*1.4,r*3.2);ctx.beginPath();ctx.arc(sx,sy,r*.48,0,Math.PI*2);ctx.fillStyle=o.kind==="signal"?"#ef4444":"#a855f7";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=1;ctx.stroke();}
}

// --------------------------------------------------------------- spravy
function onMessage(m) {
  if (m.type === "network") {
    net = m.geometry;
    rebuildBaseSnapIndex();
    networkIncludesEdits = !!m.editor;
    networkDirty = Number(m.edit_revision ?? editorRevision) < editorRevision;
    resize(); if(!networkAutoApplying)resetView(); networkAutoApplying=networkDirty;
    if(networkDirty&&editMode)scheduleNetworkApply();
    staticDirty = true;
    $("#editStatus").textContent = networkIncludesEdits
      ? "Mapa je zostavená. Doprava už môže jazdiť po pridaných cestách."
      : "Používa sa základná mapa.";
  } else if (m.type === "frame") {
    const now = performance.now();
    if (lastFrameAt) frameInterval = Math.min(400, Math.max(30, 0.7 * frameInterval + 0.3 * (now - lastFrameAt)));
    lastFrameAt = now;
    prev = cur;
    cur = indexFrame(m);
    updatePanel(m);
  } else if (m.type === "started") {
    started = true; running = true;
    stages = m.stages;
    plan = m.plan;
    $("#ctrlName").textContent = cfg.controllers[m.controller];
    renderStages(0);
  } else if (m.type === "error") {
    networkAutoApplying = false;
    alert(m.msg);
  }
}

function indexFrame(m) {
  const veh = new Map(), per = new Map();
  for (const v of m.vehicles) veh.set(v[0], v);
  for (const p of m.persons) per.set(p[0], p);
  return { t: m.t, seed: m.seed, veh, per, tls: m.tls, tls_states: m.tls_states || {}, metrics: m.metrics };
}

// ------------------------------------------------------------- panel
function fmtTime(t) {
  const h = Math.floor(t / 3600), mnt = Math.floor((t % 3600) / 60), s = Math.floor(t % 60);
  return (h ? h + ":" + String(mnt).padStart(2, "0") : mnt) + ":" + String(s).padStart(2, "0");
}

function renderStages(active, transition) {
  const ol = $("#stages");
  ol.innerHTML = "";
  stages.forEach((s, i) => {
    const li = document.createElement("li");
    li.textContent = `${i + 1}. ${s.label}`;
    if (i === active) li.classList.add(transition ? "next" : "on");
    ol.appendChild(li);
  });
}

function updatePanel(m) {
  $("#clock").textContent = fmtTime(m.t);
  if (Number.isSafeInteger(m.seed)) $("#seedActive").textContent = `Semeno posledného behu: ${m.seed}`;
  latestSeed = Number.isSafeInteger(m.seed) ? m.seed : latestSeed;
  latestSeries = Array.isArray(m.series) ? m.series.slice(-60) : latestSeries;
  const c = m.ctrl;
  renderStages(c.stage, c.transition);
  $("#phaseTime").textContent = c.uncontrolled ? "bez semaforov" : c.transition ? "prechod (žltá / červená)" : c.elapsed.toFixed(0) + " s";
  if (c.plan && c.plan.cycle) {
    $("#plan").textContent = `cyklus ${c.plan.cycle} s, zelené ${c.plan.green.join(" / ")} s`;
  } else if (c.plan && c.plan.green_planned !== undefined) {
    $("#plan").textContent = `plánovaná zelená ${c.plan.green_planned} s`;
  } else {
    $("#plan").textContent = c.uncontrolled ? "prednosť podľa značiek" : "podľa detektorov";
  }

  const junctionMetrics = m.junction_metrics || {};
  $("#junctionMetrics").innerHTML = Object.entries(junctionMetrics).map(([id, value]) => {
    const queue = Object.values(value.queues || {}).reduce((sum, count) => sum + count, 0);
    return `<div class="junction-metric"><b>${id}</b><span>Kolóna ${queue} voz · chodci čakajú ${value.waiting_pedestrians}</span></div>`;
  }).join("") || "V sieti nie sú svetelné križovatky.";

  const k = m.metrics;
  $("#mWait").textContent = k.avg_wait_veh.toFixed(1) + " s";
  $("#mWaitRecent").textContent = `posl. 100 voz.: ${k.avg_wait_recent.toFixed(1)} s`;
  $("#mPedWait").textContent = k.avg_wait_ped.toFixed(1) + " s";
  $("#mThr").textContent = Math.round(k.throughput_veh_h) + " voz/h";
  $("#mPassed").textContent = `prešlo ${k.passed} vozidiel`;
  $("#mMaxQ").textContent = k.max_queue_veh + " voz";
  $("#mMaxQm").textContent = `≈ ${Math.round(k.max_queue_m)} m`;
  $("#mIn").textContent = k.in_network;
  $("#mPend").textContent = k.pending ? `+${k.pending} čaká mimo mapy` : "";
  $("#mPed").textContent = k.persons;
  $("#mTeleports").textContent = k.teleports ?? 0;

  const q = $("#queues");
  const maxQ = Math.max(10, ...Object.values(k.queue_now));
  q.innerHTML = Object.entries(k.queue_now).map(([a, n]) =>
    `<div class="q"><span>${a}</span><div class="bar"><i style="width:${(100 * n / maxQ).toFixed(0)}%"></i></div><b>${n}</b></div>`
  ).join("");

  drawChart(m.series || []);
}

function downloadMetricsCsv() {
  if (!latestSeries.length) {
    alert("Najprv spusti simuláciu, aby sa nazbierali údaje.");
    return;
  }
  const quote = (value) => `"${String(value ?? "").replaceAll('"', '""')}"`;
  const rows = [
    ["# seed", latestSeed ?? ""],
    ["# controller", $("#controller").value],
    ["# intensity_vehicles", $("#vehLevel").value],
    ["# intensity_pedestrians", $("#pedLevel").value],
    ["time_s", "queue_vehicles", "avg_vehicle_wait_s"],
    ...latestSeries.map((point) => [Math.round(point.t), point.queue, point.avg_wait]),
  ];
  const csv = "\uFEFF" + rows.map((row) => row.map(quote).join(";")).join("\r\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `traffic-seed-${latestSeed ?? "unknown"}-${new Date().toISOString().replaceAll(":", "-")}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function drawChart(series) {
  const c = $("#chart");
  const w = c.clientWidth, h = 120;
  if (c.width !== w * devicePixelRatio) { c.width = w * devicePixelRatio; c.height = h * devicePixelRatio; }
  const g = c.getContext("2d");
  g.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
  g.clearRect(0, 0, w, h);
  g.strokeStyle = "#e5e7eb"; g.lineWidth = 1;
  for (let i = 0; i <= 4; i++) { g.beginPath(); g.moveTo(0, 8 + i * 26); g.lineTo(w, 8 + i * 26); g.stroke(); }
  if (series.length < 2) return;
  const line = (key, color) => {
    const vals = series.map((s) => s[key]);
    const mx = Math.max(5, ...vals);
    g.strokeStyle = color; g.lineWidth = 2; g.beginPath();
    vals.forEach((v, i) => {
      const x = (i / (series.length - 1)) * (w - 4) + 2, y = 112 - (v / mx) * 100;
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    });
    g.stroke();
    g.fillStyle = color; g.font = "11px sans-serif";
    g.fillText(Math.round(mx), key === "queue" ? 4 : w - 26, 18);
  };
  line("queue", "#f59e0b");
  line("avg_wait", "#2563eb");
}

// ------------------------------------------------------------- kreslenie
function resize() {
  const r = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = r.width * dpr; canvas.height = r.height * dpr;
  staticLayer.width = canvas.width; staticLayer.height = canvas.height;
  staticDirty = true;
}
window.addEventListener("resize", resize);

function resetView() {
  const r = canvas.getBoundingClientRect();
  let bbox=net?.bbox;
  if(roadCoreSurfaces?.roads?.length){
    const points=roadCoreSurfaces.roads.flatMap(road=>road.shape);
    const margin=Math.max(...roadCoreSurfaces.roads.map(road=>road.width/2+road.sidewalkWidth));
    bbox=[Math.min(...points.map(p=>p[0]))-margin,Math.min(...points.map(p=>p[1]))-margin,
          Math.max(...points.map(p=>p[0]))+margin,Math.max(...points.map(p=>p[1]))+margin];
  }
  const [xmin,ymin,xmax,ymax]=bbox||[-75,-75,75,75];
  const width=Math.max(50,xmax-xmin),height=Math.max(50,ymax-ymin);
  view.cx=(xmin+xmax)/2;view.cy=(ymin+ymax)/2;
  view.scale=Math.max(.05,Math.min(8,(r.width-56)/width,(r.height-56)/height));
  staticDirty = true;
}

function W2S(x, y) {
  const dpr = window.devicePixelRatio || 1;
  return [(x - view.cx) * view.scale * dpr + canvas.width / 2,
          canvas.height / 2 - (y - view.cy) * view.scale * dpr];
}
const px = (m) => m * view.scale * (window.devicePixelRatio || 1);

function polyline(g, shape) {
  g.beginPath();
  shape.forEach(([x, y], i) => { const [sx, sy] = W2S(x, y); i ? g.lineTo(sx, sy) : g.moveTo(sx, sy); });
}

function distanceToPolyline(point, shape) {
  if (!Array.isArray(shape) || !shape.length) return Infinity;
  if (shape.length === 1) return Math.hypot(point[0] - shape[0][0], point[1] - shape[0][1]);
  let closest = Infinity;
  for (let index = 1; index < shape.length; index++) {
    const [ax, ay] = shape[index - 1], [bx, by] = shape[index];
    const dx = bx - ax, dy = by - ay;
    const lengthSquared = dx * dx + dy * dy;
    const t = lengthSquared ? Math.max(0, Math.min(1,
      ((point[0] - ax) * dx + (point[1] - ay) * dy) / lengthSquared)) : 0;
    closest = Math.min(closest, Math.hypot(point[0] - (ax + dx * t), point[1] - (ay + dy * t)));
  }
  return closest;
}

function strokeLaneShape(g, lane, color, width) {
  const shape = lane.shape || [];
  if (shape.length < 2) return;
  polyline(g, shape);
  g.strokeStyle = color;
  g.lineWidth = Math.max(1, px(width));
  g.lineCap = "butt";
  g.stroke();
  // Keep intersections flush; only true network dead ends receive rounded caps.
  g.fillStyle = color;
  for (const [point, enabled] of [[shape[0], lane.round_start], [shape.at(-1), lane.round_end]]) {
    if (!enabled) continue;
    const [x, y] = W2S(...point);
    g.beginPath();
    g.arc(x, y, g.lineWidth / 2, 0, Math.PI * 2);
    g.fill();
  }
}

function drawRoadSurfaces(g,surfaces,preview=false){
 for(const road of surfaces.roads)if(road.sidewalkWidth>0)strokeLaneShape(g,road,COLORS.sidewalk,road.width+2*road.sidewalkWidth);
 for(const junction of surfaces.junctions){polyline(g,junction.sidewalkSurface);g.closePath();g.fillStyle=COLORS.sidewalk;g.fill();}
 for(const road of surfaces.roads)strokeLaneShape(g,road,COLORS.asphalt,road.width);
 for(const junction of surfaces.junctions){polyline(g,junction.surface);g.closePath();g.fillStyle=COLORS.asphalt;g.fill();}
 for(const island of surfaces.islands||[]){
  polyline(g,island.curb);g.closePath();g.fillStyle=COLORS.sidewalk;g.fill();
  polyline(g,island.grass);g.closePath();g.fillStyle=COLORS.grass;g.fill();
 }
 // Lane markings stop at the same road mouths as the asphalt surfaces.
 for(const road of surfaces.roads){
  const forward=road.lanesForward,reverse=road.lanesReverse;
  for(const mark of roadLaneMarkings(forward,reverse)){
   polyline(g,offsetRoadPath(road.shape,mark.offset));g.strokeStyle=COLORS.marking;g.lineWidth=Math.max(.7,px(.16));g.lineCap="butt";
   const dash=px(2.2);g.setLineDash(mark.style==="dashed"?[dash,dash]:[]);g.stroke();
  }
  g.setLineDash([]);
  for(const lane of road.specialLanes||[]){
   polyline(g,offsetRoadPath(road.shape,lane.offset));g.strokeStyle=lane.kind==="bus"?"#f0a343":"#48bb78";
   g.lineWidth=Math.max(.8,px(.55));g.setLineDash([px(1.1),px(.8)]);g.stroke();
  }
  g.setLineDash([]);
  if(preview){if(forward)drawLaneArrow(road.shape,true,forward,reverse);if(reverse)drawLaneArrow(road.shape,false,forward,reverse);}
 }
}

function drawStatic() {
  const g = staticLayer.getContext("2d");
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.fillStyle = COLORS.grass;
  g.fillRect(0, 0, staticLayer.width, staticLayer.height);
  g.lineJoin = "round";
  if(networkDirty&&roadCoreSurfaces){staticDirty=false;return;}
  if(net.surfaces){
    drawRoadSurfaces(g,net.surfaces);
    for(const lane of net.lanes){
      if(lane.kind==="crossing"&&lane.shape?.length>1)drawCrosswalkMarking({points:[lane.shape[0],lane.shape.at(-1)],halfWidth:lane.width/2},g);
    }
    staticDirty=false;return;
  }

  // Edge sidewalks sit under roads so their inner edge cannot cover asphalt.
  for (const l of net.lanes) {
    if (l.kind === "sidewalk") {
      strokeLaneShape(g, l, COLORS.sidewalk, l.width);
    }
  }

  const roads = net.lanes.filter((l) => ["road","bus_lane","bicycle_lane"].includes(l.kind) && !l.internal);
  for (const l of roads) {
    strokeLaneShape(g, l, COLORS.marking, l.width + 0.4);
  }
  for (const l of roads) {
    strokeLaneShape(g, l, COLORS.asphalt, l.width + 0.1);
  }
  // plocha krizovatky
  for (const j of net.junctions) {
    polyline(g, j.shape); g.closePath(); g.fillStyle = COLORS.asphalt; g.fill();
  }
  // Fill pedestrian corners after the junction asphalt. Drawing them first
  // hid them under the junction polygon and left bare green gaps.
  for (const l of net.lanes) {
    if (l.kind !== "walkingarea") continue;
    polyline(g, l.shape); g.closePath(); g.fillStyle = COLORS.sidewalk; g.fill();
  }
  // Fill the complete outside curb footprint at graph-built junctions. This
  // replaces mismatched SUMO sidewalk tips at joins to imported base roads;
  // keep it above walkingarea fills so they cannot reintroduce ragged seams.
  for (const j of (net.graph_junctions || [])) {
    if (j.sidewalk_surface?.length < 3) continue;
    polyline(g, j.sidewalk_surface); g.closePath(); g.fillStyle = COLORS.sidewalk; g.fill();
  }
  // SUMO walkingarea polygons can extend across the carriageway at editor
  // joins. Repaint the actual lane footprints above every sidewalk polygon so
  // the road always wins where those shapes overlap.
  for (const l of roads) strokeLaneShape(g, l, COLORS.asphalt, l.width + 0.1);
  // Internal vehicle paths belong to the carriageway too. Skew junctions
  // otherwise leave walking-area tips across the turning lanes.
  for (const l of net.lanes) {
    if (l.internal && ["road","bus_lane","bicycle_lane"].includes(l.kind))
      strokeLaneShape(g, l, COLORS.asphalt, l.width + 0.1);
  }
  // Restore the graph-derived junction asphalt after the lane mask. This also
  // keeps the center of a custom junction connected between lane endpoints.
  for (const j of (net.graph_junctions || [])) {
    if (j.surface?.length < 3) continue;
    polyline(g, j.surface); g.closePath(); g.fillStyle = COLORS.asphalt; g.fill();
  }
  for (const l of roads) {
    if(l.kind==="bus_lane"||l.kind==="bicycle_lane")strokeLaneShape(g,l,l.kind==="bus_lane"?"#f0a343":"#48bb78",Math.max(.45,l.width*.16));
  }
  for (const mark of (net.road_markings || [])) {
    if (mark.shape?.length < 2) continue;
    polyline(g, mark.shape);
    g.strokeStyle = COLORS.marking;
    g.lineWidth = Math.max(1.5, px(0.18));
    g.lineCap = "butt";
    const dash = Math.max(3, px(2.2));
    g.setLineDash(mark.style === "dashed" ? [dash, dash] : []);
    g.stroke();
  }
  g.setLineDash([]);
  // Paint narrow zebra bars inside the crossing band; lane.width is the full
  // crossing depth and must not be used as the thickness of every bar.
  for (const l of net.lanes) {
    if (l.kind !== "crossing" || (editMode && networkDirty)) continue;
    const shape = l.shape || [];
    if (shape.length < 2) continue;
    const first = shape[0], last = shape[shape.length - 1];
    const dx = last[0] - first[0], dy = last[1] - first[1];
    const across = Math.hypot(dx, dy);
    if (across < 0.1) continue;
    const depth = Math.max(0.8, Math.min(Number(l.width) || 3, 5));
    drawCrosswalkMarking({points:[first,last],halfWidth:depth/2},g);
  }
  staticDirty = false;
}

function lerp(a, b, t) { return a + (b - a) * t; }
function lerpAngle(a, b, t) {
  let d = ((b - a + 540) % 360) - 180;
  return a + d * t;
}

function render() {
  try {
    if (net) {
      if (staticDirty) drawStatic();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(staticLayer, 0, 0);
      // Editing geometry is a translucent overlay; draw it before moving traffic so
      // a newly rebuilt road can never paint over a vehicle at an intersection.
      drawEditItems();

      if (cur) {
        const a = prev ? Math.min(1, (performance.now() - lastFrameAt) / frameInterval) : 1;
        drawSignals(cur.tls_states || { [net.tls]: cur.tls });
        drawVehicles(a);
        drawPersons(a);
        drawApproachLabels();
      }
    }
  } catch (err) {
    console.error("Kreslenie mapy zlyhalo", err);
    const badge = $("#conn");
    badge.textContent = `chyba mapy: ${err.message}`;
    badge.classList.remove("ok");
    $("#editStatus").textContent = `Mapu sa nepodarilo vykresliť: ${err.message}`;
  }
  requestAnimationFrame(render);
}

function stateColor(ch) { return COLORS[ch] || COLORS.r; }

function drawSignals(tlsStates) {
  if (!tlsStates || (editMode && networkDirty)) return;
  ctx.lineCap = "butt";
  for (const s of net.signals) {
    const [x1, y1] = W2S(...s.p1), [x2, y2] = W2S(...s.p2);
    const tls = tlsStates[s.tls || net.tls] || cur?.tls || "";
    ctx.strokeStyle = stateColor(tls[s.idx]);
    ctx.lineWidth = Math.max(3, px(0.8));
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    if(s.point){
      const states=(s.indices||[s.idx]).map(index=>tls[index]);
      const color=states.some(ch=>ch==="G"||ch==="g")?COLORS.G:states.includes("y")?COLORS.y:COLORS.r;
      drawTrafficLamp(s.point,color);
    }
  }
  // semafory pre chodcov na oboch koncoch priechodu
  for (const s of net.ped_signals) {
    const tls = tlsStates[s.tls || net.tls] || cur?.tls || "";
    const col = stateColor(tls[s.idx]);
    for (const p of (s.points||[s.shape[0], s.shape[s.shape.length - 1]])) drawTrafficLamp(p,col,true);
  }
}

function drawVehicles(a) {
  for (const [id, v] of cur.veh) {
    let x = v[1], y = v[2], ang = v[3];
    const p = prev && prev.veh.get(id);
    if (p) { x = lerp(p[1], x, a); y = lerp(p[2], y, a); ang = lerpAngle(p[3], ang, a); }
    const [len, wid] = VEH_SIZE[v[4]] || VEH_SIZE[0];
    const rad = (ang * Math.PI) / 180;
    const hx = Math.sin(rad), hy = Math.cos(rad);          // smer jazdy (SUMO: 0 = sever)
    const [sx, sy] = W2S(x - hx * len / 2, y - hy * len / 2);  // poloha = predny narazník
    ctx.save();
    ctx.translate(sx, sy);
    ctx.rotate(Math.atan2(-hy, hx));
    const L = px(len), Wd = Math.max(2, px(wid));
    ctx.fillStyle = COLORS.veh[v[4]] || COLORS.veh[0];
    ctx.fillRect(-L / 2, -Wd / 2, L, Wd);
    ctx.fillStyle = "rgba(255,255,255,.55)";                   // celne sklo
    ctx.fillRect(L / 2 - Math.max(1.5, px(1.4)), -Wd / 2 + 1, Math.max(1, px(0.5)), Wd - 2);
    if (v[5]) { ctx.strokeStyle = COLORS.r; ctx.lineWidth = Math.max(1.5, px(0.3)); ctx.strokeRect(-L / 2, -Wd / 2, L, Wd); }
    ctx.restore();
  }
}

function drawPersons(a) {
  for (const [id, p] of cur.per) {
    let x = p[1], y = p[2];
    const q = prev && prev.per.get(id);
    if (q) { x = lerp(q[1], x, a); y = lerp(q[2], y, a); }
    const [sx, sy] = W2S(x, y);
    ctx.beginPath(); ctx.arc(sx, sy, Math.max(2.5, px(0.4)), 0, 2 * Math.PI);
    ctx.fillStyle = p[3] ? COLORS.pedWait : COLORS.ped; ctx.fill();
  }
}

function drawApproachLabels() {
  const q = cur.metrics.queue_now || {};
  ctx.font = `600 ${Math.round(12 * (window.devicePixelRatio || 1))}px sans-serif`;
  for (const ap of net.approaches) {
    const [sx, sy] = W2S(...ap.label);
    const txt = `${ap.name}: ${q[ap.name] ?? 0} voz`;
    const w = ctx.measureText(txt).width + 12;
    const h = 20 * (window.devicePixelRatio || 1);
    ctx.fillStyle = "rgba(255,255,255,.88)";
    ctx.fillRect(sx - w / 2, sy - h / 2, w, h);
    ctx.fillStyle = "#1f2933";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(txt, sx, sy);
  }
}

// ------------------------------------------------------------- zoom / posun
let drag = null;
canvas.addEventListener("mousedown", (e) => {
  if (e.button !== 0 || (editMode && !overviewMode)) return;
  canvas.focus({ preventScroll: true });
  drag = { x: e.clientX, y: e.clientY, cx: view.cx, cy: view.cy };
});
window.addEventListener("mouseup", () => { drag = null; });
window.addEventListener("mousemove", (e) => {
  if (!drag) return;
  view.cx = drag.cx - (e.clientX - drag.x) / view.scale;
  view.cy = drag.cy + (e.clientY - drag.y) / view.scale;
  staticDirty = true;
});
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  const r = canvas.getBoundingClientRect();
  const mx = e.clientX - r.left - r.width / 2, my = e.clientY - r.top - r.height / 2;
  const wx = view.cx + mx / view.scale, wy = view.cy - my / view.scale;
  view.scale = Math.min(40, Math.max(0.5, view.scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
  view.cx = wx - mx / view.scale; view.cy = wy + my / view.scale;
  staticDirty = true;
}, { passive: false });
canvas.addEventListener("dblclick", resetView);

// ------------------------------------------------------------- vysledky
const LABEL_LEVEL = { nizka: "nízka", stredna: "stredná", vysoka: "vysoká", extremna: "extrémna" };

async function loadResults() {
  const box = $("#resultsTable");
  try {
  const response = await fetch("/api/results");
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const res = await response.json();
  if (!res.rows.length) {
    box.innerHTML = "<p>Zatiaľ nie sú výsledky. Spustite <code>python experiments/run_experiments.py</code> a potom <code>python experiments/plot_results.py</code>.</p>";
    $("#resultsImages").innerHTML = "";
    return;
  }
  const f = (r, k, d = 1) => `${(+r[k]).toFixed(d)} <span class="muted">± ${(+r[k + "_std"]).toFixed(d)}</span>`;
  let html = `<table><tr><th>Úroveň</th><th>Algoritmus</th><th>Čakanie vozidiel [s]</th><th>Čakanie chodcov [s]</th>
    <th>Priepustnosť [voz/h]</th><th>Dopyt [voz/h]</th><th>Max. kolóna [voz]</th><th>Max. kolóna [m]</th></tr>`;
  const levels = [...new Set(res.rows.map((r) => r.level_name))];
  for (const lv of levels) {
    const rows = res.rows.filter((r) => r.level_name === lv);
    const best = Math.min(...rows.map((r) => +r.avg_wait_veh));
    for (const r of rows) {
      html += `<tr class="${+r.avg_wait_veh === best ? "best" : ""}"><td>${LABEL_LEVEL[lv] || lv} (${r.level}×)</td>
        <td>${cfg?.controllers?.[r.controller] || r.controller}</td>
        <td>${f(r, "avg_wait_veh")}</td><td>${f(r, "avg_wait_ped")}</td><td>${f(r, "throughput_veh_h", 0)}</td>
        <td>${(+r.demand_veh_h).toFixed(0)}</td><td>${f(r, "max_queue_veh", 1)}</td><td>${f(r, "max_queue_m", 0)}</td></tr>`;
    }
  }
  box.innerHTML = html + "</table>";
  $("#resultsImages").innerHTML = res.images.map((i) => `<img src="/results/${i}" alt="${i}">`).join("");
  } catch (err) {
    console.error("Načítanie výsledkov zlyhalo", err);
    box.innerHTML = `<p class="error">Výsledky sa nepodarilo načítať: ${err.message}</p>`;
    $("#resultsImages").innerHTML = "";
  }
}

init().catch(showInitError);
