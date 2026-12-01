// Vizualizacia krizovatky - prehliadacova cast.
// Server posiela snimky (frame) cez WebSocket, my ich kreslime na canvas
// a medzi dvoma snimkami polohy plynulo interpolujeme.

const $ = (s) => document.querySelector(s);
const canvas = $("#map");
const ctx = canvas.getContext("2d");
const staticLayer = document.createElement("canvas");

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
  try { const nr=await fetch("/api/network"); if(!nr.ok)throw Error(`Mapa API: HTTP ${nr.status}`); net=await nr.json(); if(!net.lanes?.length||!net.center)throw Error("API nevrátilo cestnú sieť."); }
  catch(err){ net=fallbackNetwork(); showInitError(err); }
  resize(); resetView(); requestAnimationFrame(render);
}
function showInitError(err){console.error("Inicializácia aplikácie zlyhala",err);$("#conn").textContent=`chyba aplikácie: ${err.message}`;$("#conn").classList.remove("ok");$("#editStatus").textContent=`Aplikáciu sa nepodarilo inicializovať: ${err.message}`;}
function fallbackNetwork(){return {center:[0,0],lanes:[{kind:"road",internal:false,width:14,shape:[[-140,0],[140,0]]},{kind:"road",internal:false,width:14,shape:[[0,-140],[0,140]]}],junctions:[{shape:[[-9,-9],[9,-9],[9,9],[-9,9]]}],signals:[],ped_signals:[],approaches:[]};}

let reconnectTimer = null;
function connect() {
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
    serverMessage = ""; setConn(true);
    if (pendingStart) { socket.send(JSON.stringify(pendingStart)); pendingStart = null; }
  };
  socket.onclose = (e) => {
    if (ws !== socket) return;
    running = false;
    setConn(false, serverMessage || (e.code === 1006 ? `WebSocket sa odpojil (${wsHost}:${port}, kód 1006). Skontroluj, či stránka aj server používajú rovnaký port.` : `Spojenie zatvorené (${e.code}).`));
    ws = null;
    reconnectTimer = window.setTimeout(() => { reconnectTimer = null; connect(); }, 2500);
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
  const command = {
    cmd: "start",
    controller: $("#controller").value,
    level: +$("#vehLevel").value,
    ped_level: +$("#pedLevel").value,
    seed: Math.floor(Math.random() * 2147483646) + 1,
    editor_items: editItems,
  };
  started = false; running = false; prev = cur = null; lastFrameAt = 0;
  $("#clock").textContent = "0:00";
  $("#editStatus").textContent = networkDirty
    ? "Zostavujem cestnú sieť zo zmien v editore…"
    : "Spúšťam premávku…";
  if (!send(command)) { pendingStart = command; connect(); }
}

// ------------------------------------------------------------- ovladanie
function buildControls() {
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
 try {
  const stored = JSON.parse(localStorage.getItem("road-editor-items") || "[]");
  if (Array.isArray(stored)) editItems = stored;
 } catch { localStorage.removeItem("road-editor-items"); }
 let editPending = null, editControl = null, editHover = null, lastSnap = false, editMode = false;
 let networkIncludesEdits = false;
 let networkDirty = editItems.length > 0;
let roadCoreSession = localStorage.getItem("road-editor-session"), roadCorePreview = null, roadCoreJunctions = [], roadCoreReady = Promise.resolve(), roadCoreQueue = Promise.resolve();
let roadMoveTimer = null;
function newRoadEditorSession(){return crypto.randomUUID?crypto.randomUUID():"xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,c=>{const r=Math.random()*16|0;return(c==="x"?r:(r&3|8)).toString(16);});}
async function postRoadAction(action){const response=await fetch("/api/roads/editor/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({session_id:roadCoreSession,action})});if(!response.ok){const detail=await response.json().catch(()=>({}));throw Error(detail.detail||`Chyba editora ciest HTTP ${response.status}`);}return response.json();}
function applyRoadCore(data,persist=true){roadCorePreview=data.preview||null;roadCoreJunctions=data.junctions||[];if(!persist)return;const other=editItems.filter(item=>item.kind!=="road");editItems=[...other,...(data.items||[])];saveEdit();}
function initializeRoadCore(){roadCoreReady=(async()=>{try{if(!roadCoreSession){roadCoreSession=newRoadEditorSession();localStorage.setItem("road-editor-session",roadCoreSession);}const response=await fetch(`/api/roads/editor?session_id=${encodeURIComponent(roadCoreSession)}`);if(!response.ok)throw Error(`Chyba editora ciest HTTP ${response.status}`);const initial=await response.json();if(initial.created&&editItems.length){const data=await postRoadAction({type:"import",items:editItems});applyRoadCore(data);}else applyRoadCore(initial);localStorage.removeItem("road-editor-core");}catch(error){console.error("Road core init failed",error);$("#editStatus").textContent=`Editor ciest sa nepripojil: ${error.message}`;}})();return roadCoreReady;}
function roadSettings(){return{mode:$("#editCurve").value==="curve"?"curve":"straight",lane_count:+$("#editLanes").value||1,direction:$("#editDirection").value,sidewalk_width:+$("#editSidewalk").value||0};}
function sendRoadAction(action){roadCoreQueue=roadCoreQueue.then(async()=>{await roadCoreReady;if(!roadCoreSession)throw Error("Relácia editora ciest nie je pripravená");let data=await postRoadAction(action);if(data.session_created&&action.type!=="import"){await postRoadAction({type:"import",items:editItems});data=await postRoadAction(action);}applyRoadCore(data,action.type!=="move");return data;}).catch(error=>{$("#editStatus").textContent=`Editor ciest: ${error.message}`;console.error(error);return null;});return roadCoreQueue;}
function rebuildRoadCore(){return sendRoadAction({type:"import",items:editItems});}
function initEditor(){
 initializeRoadCore();
 const closeEditor=()=>{editMode=false;editPending=null;editControl=null;$("#roadEditor").classList.remove("open");$("#editToggle").textContent="✎ Editor";canvas.style.cursor="grab";restart();};
 $("#editToggle").onclick=()=>{editMode=!editMode;$("#roadEditor").classList.toggle("open",editMode);$("#editToggle").textContent=editMode?"Zavrieť editor":"✎ Editor";canvas.style.cursor=editMode?"crosshair":"grab";};
 $("#editExit").onclick=closeEditor;
 $("#editUndo").onclick=async()=>{if(editItems.length&&editItems.at(-1).kind!=="road"){editItems.pop();saveEdit();return;}const data=await sendRoadAction({type:"undo"});if(!data?.changed&&editItems.length){editItems.pop();saveEdit();}};
 $("#editRedo").onclick=()=>sendRoadAction({type:"redo"});
 $("#editClear").onclick=async()=>{if(!confirm("Odstrániť všetky vlastné objekty mapy?"))return;editItems=[];editPending=null;saveEdit();await rebuildRoadCore();$("#editStatus").textContent="Vlastné objekty mapy odstránené.";};
 $("#editAuto").onclick=async()=>{const c=worldCenter();addIntersection(c[0],c[1],40);saveEdit();await rebuildRoadCore();$("#editStatus").textContent="Pridané križovatkové jadro, 4 prístupy, priechody a signály.";};
 $("#editSave").onclick=()=>{const a=document.createElement("a"),u=URL.createObjectURL(new Blob([JSON.stringify({format:"krizovatka-editor-v1",items:editItems},null,2)],{type:"application/json"}));a.href=u;a.download="mapa-ulic.json";a.click();URL.revokeObjectURL(u);};
 $("#editLoad").onclick=()=>$("#editFile").click();$("#editFile").onchange=async e=>{try{const d=JSON.parse(await e.target.files[0].text());if(d.format!=="krizovatka-editor-v1"||!Array.isArray(d.items))throw Error();editItems=d.items;saveEdit();await rebuildRoadCore();}catch{alert("Neplatný súbor mapy.");}};
 $("#editCurve").onchange=()=>sendRoadAction({type:"mode",mode:roadSettings().mode});
 canvas.addEventListener("mousemove",e=>{if(editMode){const point=screenToWorld(e);editHover=snapRoadPoint(point);staticDirty=true;if($("#editKind").value==="road"){clearTimeout(roadMoveTimer);roadMoveTimer=setTimeout(()=>sendRoadAction({type:"move",point,...roadSettings()}),75);}}});
 canvas.addEventListener("click",e=>{if(!editMode)return;const p=screenToWorld(e),k=$("#editKind").value;if(k==="delete"){deleteAt(p);rebuildRoadCore();return;}if(k==="road"){sendRoadAction({type:"click",point:p,...roadSettings()}).then(data=>{if(data?.event?.message)$("#editStatus").textContent=data.event.message==="Začiatok vybraný"?"Začiatok označený. Posuň kurzor a klikni na koniec cesty.":data.event.message==="Bod oblúka vybraný"?"Smer oblúka označený. Posuň kurzor a potvrď koniec.":data.event.message;});return;}if(k==="lane_connection"){const point=snapRoadPoint(p);if(!editPending){editPending=point;$("#editStatus").textContent="Klikni na cieľový pruh v tej istej križovatke.";}else{const source=editPending;editPending=null;const target=snapRoadPoint(p);editItems.push({kind:"lane_connection",points:[source,target],fromLane:+$("#editFromLane").value,toLane:+$("#editToLane").value});saveEdit();rebuildRoadCore().then(()=>$("#editStatus").textContent="Smerovanie pruhu uložené; prejavuje sa po spustení mapy.");}return;}if(k==="rail"){if(!editPending){editPending=snapRoadPoint(p);$("#editStatus").textContent="Klikni na koniec prejazdu.";}else{editItems.push({kind:"rail",points:[editPending,snapRoadPoint(p)],lanes:1});editPending=null;saveEdit();rebuildRoadCore();}return;}if(k==="crossing"){const cross=makeCrossing(p);if(cross){editItems.push(cross,{kind:"ped_signal",point:cross.points[0]},{kind:"ped_signal",point:cross.points[1]});saveEdit();$("#editStatus").textContent="Prechod zarovnaný kolmo k ceste.";}else $("#editStatus").textContent="Klikni bližšie k ceste, aby sa prechod vedel zarovnať.";}else if(k==="intersection"){addIntersection(p[0],p[1],40);saveEdit();rebuildRoadCore();$("#editStatus").textContent="Križovatka uložená. Stlač Štart, aby sa vytvorila v SUMO.";}else{editItems.push({kind:k,point:snapRoadPoint(p)});saveEdit();$("#editStatus").textContent="Objekt uložený. Stlač Štart, aby sa zostavila aktualizovaná mapa.";}});
}
function worldCenter(){return net?.center||[0,0];}
function screenToWorld(e){const r=canvas.getBoundingClientRect();return [(e.clientX-r.left-r.width/2)/view.scale+view.cx,view.cy-(e.clientY-r.top-r.height/2)/view.scale];}
function snapRoadPoint(p){let best=[...p],dist=(14/Math.max(.05,view.scale)),roads=[];for(const o of editItems.filter(x=>x.kind==="road"||x.kind==="rail"))roads.push(o.points||[]);
 const byEdge=new Map();for(const lane of (net?.lanes||[]).filter(l=>l.kind==="road"&&!l.internal)){const rows=byEdge.get(lane.edge)||[];rows.push(lane.shape||[]);byEdge.set(lane.edge,rows);}for(const shapes of byEdge.values()){const len=Math.min(...shapes.map(s=>s.length));if(len>1){roads.push(Array.from({length:len},(_,i)=>[shapes.reduce((v,s)=>v+s[i][0],0)/shapes.length,shapes.reduce((v,s)=>v+s[i][1],0)/shapes.length]));}}
 for(const line of roads){for(let i=0;i<line.length-1;i++){const a=line[i],b=line[i+1],dx=b[0]-a[0],dy=b[1]-a[1],d2=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/d2)),q=[a[0]+t*dx,a[1]+t*dy],d=Math.hypot(p[0]-q[0],p[1]-q[1]);if(d<dist){best=q;dist=d;}}for(const q of [line[0],line.at(-1)])if(q){const d=Math.hypot(p[0]-q[0],p[1]-q[1]);if(d<dist){best=q;dist=d;}}}
 lastSnap=dist<14/Math.max(.05,view.scale);if(editPending&&!lastSnap){const dx=best[0]-editPending[0],dy=best[1]-editPending[1],length=Math.hypot(dx,dy);if(length>0){const step=Math.PI/12,angle=Math.round(Math.atan2(dy,dx)/step)*step;best=[editPending[0]+Math.cos(angle)*length,editPending[1]+Math.sin(angle)*length];}}return best;}
function addIntersection(x,y,arm){
 const lanes=+$("#editLanes").value||2,w=lanes*3.2;
 editItems.push({kind:"road",points:[[x-arm,y],[x+arm,y]],lanes},{kind:"road",points:[[x,y-arm],[x,y+arm]],lanes},{kind:"intersection",point:[x,y],radius:w*.82});
 const off=w/2+3, half=w*1.35, cross=(cx,cy,axis)=>{const perp=[-axis[1],axis[0]],ends=[[cx-perp[0]*half,cy-perp[1]*half],[cx+perp[0]*half,cy+perp[1]*half]];editItems.push({kind:"crossing",points:ends,axis,halfWidth:1.5},{kind:"ped_signal",point:ends[0]},{kind:"ped_signal",point:ends[1]});};
 cross(x-off,y,[1,0]);cross(x+off,y,[1,0]);cross(x,y-off,[0,1]);cross(x,y+off,[0,1]);
 for(const [sx,sy] of [[x-off-2,y-w/2-1],[x+off+2,y+w/2+1],[x+w/2+1,y-off-2],[x-w/2-1,y+off+2]])editItems.push({kind:"signal",point:[sx,sy]});
}
function nearestRoad(p){let best=null,dist=Infinity;const byEdge=new Map();for(const l of (net?.lanes||[]).filter(l=>l.kind==="road"&&!l.internal)){const ent=byEdge.get(l.edge)||{points:[l.shape[0],l.shape.at(-1)],width:0};ent.width+=l.width;byEdge.set(l.edge,ent);}const candidates=[...editItems.filter(o=>o.kind==="road").map(o=>({points:o.points,width:(o.lanes||1)*3.2})),...byEdge.values()];for(const r of candidates){const [a,b]=r.points,dx=b[0]-a[0],dy=b[1]-a[1],q=dx*dx+dy*dy||1,t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/q)),proj=[a[0]+dx*t,a[1]+dy*t],d=Math.hypot(p[0]-proj[0],p[1]-proj[1]);if(d<dist){dist=d;const len=Math.hypot(dx,dy)||1;best={proj,axis:[dx/len,dy/len],width:r.width};}}return dist<40?best:null;}
function makeCrossing(p){const r=nearestRoad(p);if(!r)return null;const perp=[-r.axis[1],r.axis[0]],half=r.width/2+0.7;return {kind:"crossing",points:[[r.proj[0]-perp[0]*half,r.proj[1]-perp[1]*half],[r.proj[0]+perp[0]*half,r.proj[1]+perp[1]*half]],axis:r.axis,halfWidth:1.6};}
function deleteAt(p){let idx=-1,best=8;editItems.forEach((o,i)=>{for(const q of o.points||[o.point]){if(!q)continue;const d=Math.hypot(p[0]-q[0],p[1]-q[1]);if(d<best){best=d;idx=i;}}});if(idx>=0){editItems.splice(idx,1);saveEdit();$("#editStatus").textContent="Objekt odstránený. Kliknutím môžeš vymazať ďalší.";}else $("#editStatus").textContent="Klikni na bod alebo čiaru objektu, ktorý chceš vymazať.";}
 function saveEdit(){localStorage.setItem("road-editor-items",JSON.stringify(editItems));networkDirty=true;}
function drawLaneArrow(points,forward){const i=Math.max(0,Math.floor((points.length-2)/2)),a=points[i],b=points[i+1];if(!a||!b)return;const p=[(a[0]+b[0])/2,(a[1]+b[1])/2],angle=Math.atan2(b[1]-a[1],b[0]-a[0])+(forward?0:Math.PI),[x,y]=W2S(...p),size=Math.max(4,px(1.35));ctx.save();ctx.translate(x+(forward?-size*1.2:size*1.2),y);ctx.rotate(-angle);ctx.beginPath();ctx.moveTo(size,0);ctx.lineTo(-size*.65,-size*.55);ctx.lineTo(-size*.4,0);ctx.lineTo(-size*.65,size*.55);ctx.closePath();ctx.fillStyle="#e8edf2";ctx.fill();ctx.restore();}
function drawEditItems(){
 const showRoadOverlay=!networkIncludesEdits||networkDirty;
 const roads=showRoadOverlay?editItems.filter(o=>o.kind==="road"||o.kind==="rail"):[],nodes=showRoadOverlay?editItems.filter(o=>o.kind==="intersection"):[],crossings=editItems.filter(o=>o.kind==="crossing"),symbols=editItems.filter(o=>o.kind==="signal"||o.kind==="ped_signal");
 const laneConnections=editItems.filter(o=>o.kind==="lane_connection");
 for(const o of roads){const points=o.points||[],[a,b]=[points[0],points.at(-1)];if(!a||!b)continue;const forward=o.lanesForward??o.lanes??1,reverse=o.lanesReverse??o.lanes??1;if(!showRoadOverlay){if(o.kind==="road"){if(forward)drawLaneArrow(points,true);if(reverse)drawLaneArrow(points,false);}continue;}const dx=b[0]-a[0],dy=b[1]-a[1],len=Math.hypot(dx,dy)||1,n=[-dy/len,dx/len],lanes=o.kind==="road"?forward+reverse:1,width=Math.max(1,lanes)*3.2;ctx.save();ctx.lineCap="round";polyline(ctx,points);ctx.lineWidth=px(width+.8);ctx.strokeStyle="#c5cbd0";ctx.stroke();ctx.lineWidth=px(width);ctx.strokeStyle=o.kind==="road"?COLORS.asphalt:"#343a40";ctx.stroke();if(o.kind==="road")for(let i=1;i<lanes;i++){const off=-width/2+i*3.2;ctx.beginPath();points.forEach((p,j)=>{const q=W2S(p[0]+n[0]*off,p[1]+n[1]*off);if(j)ctx.lineTo(...q);else ctx.moveTo(...q);});ctx.strokeStyle="#dfe3e6";ctx.lineWidth=Math.max(1,px(.13));ctx.setLineDash([px(2),px(2)]);ctx.stroke();ctx.setLineDash([]);}ctx.restore();if(o.kind==="road"){if(forward)drawLaneArrow(points,true);if(reverse)drawLaneArrow(points,false);}}
 for(const item of laneConnections){const points=item.points||[];if(points.length<2)continue;const a=W2S(...points[0]),b=W2S(...points[1]),angle=Math.atan2(b[1]-a[1],b[0]-a[0]);ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.strokeStyle="#0284c7";ctx.lineWidth=Math.max(2,px(.38));ctx.stroke();ctx.beginPath();ctx.moveTo(b[0],b[1]);ctx.lineTo(b[0]-8*Math.cos(angle-.45),b[1]-8*Math.sin(angle-.45));ctx.lineTo(b[0]-8*Math.cos(angle+.45),b[1]-8*Math.sin(angle+.45));ctx.closePath();ctx.fillStyle="#0284c7";ctx.fill();}
 if(showRoadOverlay||editMode){for(const junction of roadCoreJunctions){if(junction.surface?.length>2){polyline(ctx,junction.surface);ctx.closePath();ctx.fillStyle=COLORS.asphalt;ctx.fill();}}for(const junction of roadCoreJunctions)for(const curve of junction.corners||[]){const [a,b,c,d]=curve.map(point=>W2S(...point));ctx.beginPath();ctx.moveTo(...a);ctx.bezierCurveTo(...b,...c,...d);ctx.strokeStyle="#c5cbd0";ctx.lineWidth=Math.max(1,px(.42));ctx.lineCap="round";ctx.stroke();}}
 if(editMode&&editHover){const p=W2S(...editHover);ctx.beginPath();ctx.arc(p[0],p[1],lastSnap?7:4,0,Math.PI*2);ctx.fillStyle=lastSnap?"#16a34a":"#2563eb";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=2;ctx.stroke();if(editPending){const target=editControl||editHover;polyline(ctx,[editPending,target]);ctx.strokeStyle="#2563ebaa";ctx.lineWidth=px(1.2);ctx.setLineDash([px(2),px(1.5)]);ctx.stroke();ctx.setLineDash([]);}}
 if(editMode&&roadCorePreview?.points?.length>1){polyline(ctx,roadCorePreview.points);ctx.strokeStyle=roadCorePreview.color;ctx.lineWidth=px(Math.max(1,(+$("#editLanes")?.value||1)*3.2));ctx.lineCap="round";ctx.setLineDash([px(2),px(1.5)]);ctx.stroke();ctx.setLineDash([]);}
 // Round asphalt islands cover segment ends and turn seams; curved guides show vehicle turns inside junction.
 for(const o of nodes){const [x,y]=W2S(...o.point),r=px(o.radius||7);ctx.fillStyle=COLORS.asphalt;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();ctx.strokeStyle="#d1d5db";ctx.lineWidth=Math.max(1,px(.25));ctx.stroke();ctx.save();ctx.setLineDash([px(1.2),px(1)]);ctx.strokeStyle="#e3e5e8";ctx.lineWidth=Math.max(1,px(.13));for(const sign of [-1,1]){ctx.beginPath();ctx.moveTo(x-r*.95,y+sign*r*.48);ctx.bezierCurveTo(x-r*.3,y+sign*r*.48,x-r*.35,y-r*.25,x+r*.45,y-r*.62);ctx.stroke();ctx.beginPath();ctx.moveTo(x+r*.95,y-sign*r*.48);ctx.bezierCurveTo(x+r*.3,y-sign*r*.48,x+r*.35,y+r*.25,x-r*.45,y+r*.62);ctx.stroke();}ctx.restore();}
 for(const o of crossings){if(!o.points)continue;const axis=o.axis||[1,0],perp=[-axis[1],axis[0]],center=[(o.points[0][0]+o.points[1][0])/2,(o.points[0][1]+o.points[1][1])/2],span=Math.hypot(o.points[1][0]-o.points[0][0],o.points[1][1]-o.points[0][1]),half=o.halfWidth||1.5;for(let t=-span/2+.3;t<span/2;t+=.8){const p1=W2S(center[0]+perp[0]*t-axis[0]*half,center[1]+perp[1]*t-axis[1]*half),p2=W2S(center[0]+perp[0]*t+axis[0]*half,center[1]+perp[1]*t+axis[1]*half);ctx.beginPath();ctx.moveTo(...p1);ctx.lineTo(...p2);ctx.strokeStyle="#fff";ctx.lineWidth=Math.max(2,px(.48));ctx.stroke();}}
 for(const o of symbols){const [sx,sy]=W2S(...o.point),r=Math.max(4,px(o.kind==="signal"?1.4:.85));ctx.fillStyle="#26313a";ctx.fillRect(sx-r*.7,sy-r*1.6,r*1.4,r*3.2);ctx.beginPath();ctx.arc(sx,sy,r*.48,0,Math.PI*2);ctx.fillStyle=o.kind==="signal"?"#ef4444":"#a855f7";ctx.fill();ctx.strokeStyle="#fff";ctx.lineWidth=1;ctx.stroke();}
}

// --------------------------------------------------------------- spravy
function onMessage(m) {
  if (m.type === "network") {
    net = m.geometry;
    networkIncludesEdits = !!m.editor;
    networkDirty = false;
    resize(); resetView(); staticDirty = true;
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
    alert(m.msg);
  }
}

function indexFrame(m) {
  const veh = new Map(), per = new Map();
  for (const v of m.vehicles) veh.set(v[0], v);
  for (const p of m.persons) per.set(p[0], p);
  return { t: m.t, veh, per, tls: m.tls, metrics: m.metrics };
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
  const c = m.ctrl;
  renderStages(c.stage, c.transition);
  $("#phaseTime").textContent = c.transition ? "prechod (žltá / červená)" : c.elapsed.toFixed(0) + " s";
  if (c.plan && c.plan.cycle) {
    $("#plan").textContent = `cyklus ${c.plan.cycle} s, zelené ${c.plan.green.join(" / ")} s`;
  } else if (c.plan && c.plan.green_planned !== undefined) {
    $("#plan").textContent = `plánovaná zelená ${c.plan.green_planned} s`;
  } else {
    $("#plan").textContent = "podľa detektorov";
  }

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

  const q = $("#queues");
  const maxQ = Math.max(10, ...Object.values(k.queue_now));
  q.innerHTML = Object.entries(k.queue_now).map(([a, n]) =>
    `<div class="q"><span>${a}</span><div class="bar"><i style="width:${(100 * n / maxQ).toFixed(0)}%"></i></div><b>${n}</b></div>`
  ).join("");

  drawChart(m.series || []);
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
  const [xmin, ymin, xmax, ymax] = net.bbox || [net.center[0] - 75, net.center[1] - 75,
                                                  net.center[0] + 75, net.center[1] + 75];
  const width = Math.max(50, xmax - xmin), height = Math.max(50, ymax - ymin);
  view.cx = (xmin + xmax) / 2;
  view.cy = (ymin + ymax) / 2;
  view.scale = Math.max(0.5, Math.min(8, (r.width - 56) / width, (r.height - 56) / height));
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

function drawStatic() {
  const g = staticLayer.getContext("2d");
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.fillStyle = COLORS.grass;
  g.fillRect(0, 0, staticLayer.width, staticLayer.height);
  g.lineJoin = "round";

  // chodniky a pesie plochy
  for (const l of net.lanes) {
    if (l.kind === "walkingarea") {
      polyline(g, l.shape); g.closePath(); g.fillStyle = COLORS.sidewalk; g.fill();
    } else if (l.kind === "sidewalk") {
      polyline(g, l.shape); g.strokeStyle = COLORS.sidewalk; g.lineWidth = px(l.width); g.lineCap = "butt"; g.stroke();
    }
  }
  // vozovka: najprv sirsia svetla (vodorovne znacenie), potom asfalt
  const roads = net.lanes.filter((l) => l.kind === "road" && !l.internal);
  for (const l of roads) {
    polyline(g, l.shape); g.strokeStyle = COLORS.marking; g.lineWidth = px(l.width); g.lineCap = "butt"; g.stroke();
  }
  for (const l of roads) {
    polyline(g, l.shape); g.strokeStyle = COLORS.asphalt; g.lineWidth = Math.max(1, px(l.width - 0.25)); g.stroke();
  }
  // plocha krizovatky
  for (const j of net.junctions) {
    polyline(g, j.shape); g.closePath(); g.fillStyle = COLORS.asphalt; g.fill();
  }
  // priechody - zebra
  for (const l of net.lanes) {
    if (l.kind !== "crossing") continue;
    polyline(g, l.shape);
    g.strokeStyle = COLORS.zebra; g.lineWidth = px(l.width * 0.9); g.lineCap = "butt";
    g.setLineDash([px(0.5), px(0.5)]); g.stroke(); g.setLineDash([]);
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

      if (cur) {
        const a = prev ? Math.min(1, (performance.now() - lastFrameAt) / frameInterval) : 1;
        drawSignals(cur.tls);
        drawVehicles(a);
        drawPersons(a);
        drawApproachLabels();
      }
      drawEditItems();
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

function drawSignals(tls) {
  if (!tls) return;
  ctx.lineCap = "butt";
  for (const s of net.signals) {
    const [x1, y1] = W2S(...s.p1), [x2, y2] = W2S(...s.p2);
    ctx.strokeStyle = stateColor(tls[s.idx]);
    ctx.lineWidth = Math.max(3, px(0.8));
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  }
  // semafory pre chodcov na oboch koncoch priechodu
  for (const s of net.ped_signals) {
    const col = stateColor(tls[s.idx]);
    for (const p of [s.shape[0], s.shape[s.shape.length - 1]]) {
      const [sx, sy] = W2S(...p);
      ctx.beginPath(); ctx.arc(sx, sy, Math.max(3.5, px(0.7)), 0, 2 * Math.PI);
      ctx.fillStyle = col; ctx.fill();
      ctx.lineWidth = 1.5; ctx.strokeStyle = "#1f2933"; ctx.stroke();
    }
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
canvas.addEventListener("mousedown", (e) => { if(editMode)return; drag = { x: e.clientX, y: e.clientY, cx: view.cx, cy: view.cy }; });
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
