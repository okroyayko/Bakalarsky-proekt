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
const view = { cx: 0, cy: 0, scale: 3 };
let staticDirty = true;

// ------------------------------------------------------------------ init
async function init() {
  cfg = await (await fetch("/api/config")).json();
  net = await (await fetch("/api/network")).json();
  buildControls();
  resize();
  resetView();
  connect();
  requestAnimationFrame(render);
  loadResults();
  initEditor();
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => setConn(true);
  ws.onclose = () => { setConn(false); running = false; };
  ws.onmessage = (e) => onMessage(JSON.parse(e.data));
}

function setConn(ok) {
  const b = $("#conn");
  b.textContent = ok ? "pripojené" : "odpojené";
  b.classList.toggle("ok", ok);
}

function send(obj) {
  if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj));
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
    if (!started) restart();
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

// Editor kresli priamo nad mapou simulácie; body sú v súradniciach SUMO.
let editItems = JSON.parse(localStorage.getItem("road-editor-items") || "[]"), editPending = null, editMode = false;
function initEditor(){
 $("#editToggle").onclick=()=>{editMode=!editMode;$("#roadEditor").classList.toggle("open",editMode);$("#editToggle").textContent=editMode?"Zavrieť editor":"✎ Editor";canvas.style.cursor=editMode?"crosshair":"grab";};
 $("#editUndo").onclick=()=>{editItems.pop();saveEdit();};
 $("#editSave").onclick=()=>{const a=document.createElement("a"),u=URL.createObjectURL(new Blob([JSON.stringify({format:"krizovatka-editor-v1",items:editItems},null,2)],{type:"application/json"}));a.href=u;a.download="mapa-ulic.json";a.click();URL.revokeObjectURL(u);};
 $("#editLoad").onclick=()=>$("#editFile").click();$("#editFile").onchange=async e=>{try{const d=JSON.parse(await e.target.files[0].text());if(d.format!=="krizovatka-editor-v1")throw Error();editItems=d.items;saveEdit();}catch{alert("Neplatný súbor mapy.");}};
 canvas.addEventListener("click",e=>{if(!editMode)return;const r=canvas.getBoundingClientRect(),x=(e.clientX-r.left-r.width/2)/view.scale+view.cx,y=view.cy-(e.clientY-r.top-r.height/2)/view.scale,k=$("#editKind").value;if(["road","crossing","rail"].includes(k)){if(!editPending){editPending=[x,y];$("#editStatus").textContent="Klikni na koniec úseku.";}else{editItems.push({kind:k,points:[editPending,[x,y]],lanes:+$("#editLanes").value});editPending=null;$("#editStatus").textContent="Pridané. Kresli ďalší úsek.";saveEdit();}}else{editItems.push({kind:k,point:[x,y]});saveEdit();}});
}
function saveEdit(){localStorage.setItem("road-editor-items",JSON.stringify(editItems));}
function drawEditItems(){for(const o of editItems){ctx.save();if(o.points){polyline(ctx,o.points);ctx.lineCap="round";ctx.lineWidth=px(o.kind==="crossing"?3:Math.max(3,o.lanes*3));ctx.strokeStyle=o.kind==="road"?"#68717b":o.kind==="rail"?"#303943":"#fff";ctx.stroke();}else{const [x,y]=W2S(...o.point);ctx.beginPath();ctx.arc(x,y,px(o.kind==="intersection"?3:1.5),0,Math.PI*2);ctx.fillStyle=o.kind==="signal"?"#ef4444":"#f59e0b";ctx.fill();}ctx.restore();}}

// --------------------------------------------------------------- spravy
function onMessage(m) {
  if (m.type === "frame") {
    const now = performance.now();
    if (lastFrameAt) frameInterval = Math.min(400, Math.max(30, 0.7 * frameInterval + 0.3 * (now - lastFrameAt)));
    lastFrameAt = now;
    prev = cur;
    cur = indexFrame(m);
    updatePanel(m);
  } else if (m.type === "started") {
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
  view.cx = net.center[0]; view.cy = net.center[1];
  const r = canvas.getBoundingClientRect();
  view.scale = Math.min(r.width, r.height) / 150;     // cca 150 m okolo krizovatky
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
  if (!net) { requestAnimationFrame(render); return; }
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
  const res = await (await fetch("/api/results")).json();
  const box = $("#resultsTable");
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
        <td>${cfg.controllers[r.controller] || r.controller}</td>
        <td>${f(r, "avg_wait_veh")}</td><td>${f(r, "avg_wait_ped")}</td><td>${f(r, "throughput_veh_h", 0)}</td>
        <td>${(+r.demand_veh_h).toFixed(0)}</td><td>${f(r, "max_queue_veh", 1)}</td><td>${f(r, "max_queue_m", 0)}</td></tr>`;
    }
  }
  box.innerHTML = html + "</table>";
  $("#resultsImages").innerHTML = res.images.map((i) => `<img src="/results/${i}" alt="${i}">`).join("");
}

init();
