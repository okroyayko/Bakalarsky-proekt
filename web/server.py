"""
Webovy server pre interaktivnu vizualizaciu.

  python web/server.py            -> http://localhost:8000

Simulacia bezi na serveri (SUMO + TraCI), prehliadac dostava cez WebSocket
polohy vozidiel a chodcov, stav semafora a metriky (cca 10x za sekundu)
a posiela spat prikazy (start, pauza, uroven dopravy, rychlost, ...).
"""
import asyncio
import copy
import csv
import json
import os
import shutil
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from sim.config import load_config, path  # noqa: E402
from sim.controllers import CONTROLLERS  # noqa: E402
from sim.simulation import Simulation, get_intersection  # noqa: E402
from sim.sumo_api import tc, traci  # noqa: E402
from web.geometry import network_geometry  # noqa: E402
from web.editor_network import build_editor_network  # noqa: E402
from roads.input import create_editor, dispatch_editor as dispatch_road_editor  # noqa: E402

STATIC = os.path.join(ROOT, "web", "static")
RESULTS = os.path.join(ROOT, "results")
os.makedirs(RESULTS, exist_ok=True)


class NoCacheStaticFiles(StaticFiles):
    """Serve the active frontend files after every refresh, avoiding stale JS in browsers."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response

cfg = load_config(os.environ.get("SIM_CONFIG"))
WEB_STEP = float(os.environ.get("WEB_STEP", "0.5"))     # s, jemnejsi krok kvoli plynulosti
VTYPE = {"osobne": 0, "nakladne": 1, "autobus": 2}

app = FastAPI(title="Simulácia križovatky")
app.mount("/static", NoCacheStaticFiles(directory=STATIC), name="static")
app.mount("/results", StaticFiles(directory=RESULTS), name="results")

_geometry = None
executor = ThreadPoolExecutor(max_workers=1)    # SUMO volame vzdy z jedneho vlakna
busy = asyncio.Lock()                           # naraz bezi len jedna simulacia
road_editors = {}
road_editor_access = {}
road_editor_lock = threading.RLock()
ROAD_EDITOR_SESSION_TTL = 2 * 60 * 60


def geometry(config=None, *, suppress_junctions=(), editor_graph=None):
    global _geometry
    config = config or cfg
    if config is cfg and editor_graph is None:
        if _geometry is None:
            inter = get_intersection(path(cfg["network"]["net_file"]), cfg["network"].get("tls_id"))
            _geometry = network_geometry(inter)
        return _geometry
    inter = get_intersection(path(config["network"]["net_file"]), config["network"].get("tls_id"))
    return network_geometry(inter, suppress_junctions=suppress_junctions,
                            editor_graph=editor_graph)


@app.get("/")
def index():
    response = FileResponse(os.path.join(STATIC, "index.html"))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.get("/api/network")
def api_network():
    return JSONResponse(geometry())


def _road_editor_session_id(value):
    if value is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as error:
        raise HTTPException(status_code=400, detail="Neplatné ID relácie editora ciest.") from error


def _prune_road_editor_sessions(now):
    expired = [session_id for session_id, accessed in road_editor_access.items()
               if now - accessed > ROAD_EDITOR_SESSION_TTL]
    for session_id in expired:
        road_editor_access.pop(session_id, None)
        road_editors.pop(session_id, None)


def _road_editor_payload(editor):
    from roads.surfaces import network_surfaces
    from roads.render import crosswalk_items, junction_items, preview_item, road_items, road_node_items
    from roads import config

    return {"items": road_items(editor), "preview": preview_item(editor),
            "surfaces": network_surfaces(editor),
            "junctions": junction_items(editor), "phase": editor.phase,
            "crossings": crosswalk_items(editor),
            "nodes": road_node_items(editor),
            # The browser uses this exact graph and radius for its local snap
            # preview; keeping both values canonical prevents a preview from
            # snapping somewhere the server will not connect on commit.
            "network": editor.network.to_dict(), "snap_radius": config.SNAP_RADIUS,
            "snap_radius_max": config.MAX_SNAP_RADIUS,
            "start_snap": editor.start_snap.to_dict() if editor.start_snap else None,
            "control_point": list(editor.control_point) if editor.control_point else None,
            "mode": editor.mode}


@app.get("/api/roads/editor")
def api_road_editor(session_id: str | None = None):
    session_id = _road_editor_session_id(session_id)
    now = time.monotonic()
    with road_editor_lock:
        _prune_road_editor_sessions(now)
        created = session_id not in road_editors
        if created:
            road_editors[session_id] = create_editor(path(cfg["network"]["net_file"]))
        road_editor_access[session_id] = now
        return {"session_id": session_id, "created": created,
                **_road_editor_payload(road_editors[session_id])}


@app.post("/api/roads/editor/event")
def api_road_editor_event(payload: dict):
    try:
        session_id = _road_editor_session_id(payload.get("session_id"))
        action = payload.get("action", {})
        if not isinstance(action, dict):
            raise ValueError("Akcia editora musí byť objekt.")
        now = time.monotonic()
        with road_editor_lock:
            _prune_road_editor_sessions(now)
            editor = road_editors.get(session_id)
            session_created = editor is None
            if editor is None or action.get("type") == "import":
                editor = create_editor(path(cfg["network"]["net_file"]))
            result = dispatch_road_editor(editor, action)
            road_editors[session_id] = editor
            road_editor_access[session_id] = now
            return {"session_id": session_id, "session_created": session_created, **result}
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/config")
def api_config():
    return {
        "levels": cfg["demand"]["levels"],
        "controllers": {k: c.label for k, c in CONTROLLERS.items()},
        "step": WEB_STEP,
    }


@app.get("/api/results")
def api_results():
    f = os.path.join(RESULTS, "summary.csv")
    if not os.path.exists(f):
        return {"rows": [], "images": []}
    with open(f, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    images = sorted(x for x in os.listdir(RESULTS) if x.endswith(".png"))
    return {"rows": rows, "images": images}


class Runner:
    """jedna bezaca simulacia pre jedno WebSocket spojenie"""

    def __init__(self, config=None, workspace=None):
        self.cfg = config or cfg
        self.workspace = workspace
        self.sim = None
        self.running = False
        self.speed = 1.0
        self.controller = "adaptive"
        self.level = 1.0
        self.ped_level = 1.0
        self.seed = 1
        self.recent = []

    def start(self):
        self.stop()
        self.sim = Simulation(self.cfg, self.controller, level=self.level, ped_level=self.ped_level,
                              seed=self.seed, warmup=0, step_length=WEB_STEP, endless=True)
        self.sim.start()

    def stop(self):
        if self.sim is not None:
            self.sim.close()
            self.sim = None

    def advance(self, n):
        for _ in range(n):
            self.sim.step()

    def frame(self):
        s = self.sim
        vehicles = []
        for vid, d in s.veh.items():
            x, y = d[tc.VAR_POSITION]
            vehicles.append([vid, round(x, 2), round(y, 2), round(d[tc.VAR_ANGLE], 1),
                             VTYPE.get(d[tc.VAR_TYPE], 0), 1 if d[tc.VAR_SPEED] < 0.1 else 0])
        persons = []
        for pid, d in s.per.items():
            x, y = d[tc.VAR_POSITION]
            persons.append([pid, round(x, 2), round(y, 2), 1 if d[tc.VAR_SPEED] < 0.1 else 0])
        m = s.metrics.live()
        done = s.metrics.done_veh[-100:]
        m["avg_wait_recent"] = round(sum(w for _, w in done) / len(done), 1) if done else 0.0
        m["in_network"] = len(vehicles)
        m["persons"] = len(persons)
        m["pending"] = s.metrics.pending_now if hasattr(s.metrics, "pending_now") else 0
        tls_states = {tls_id: traci.trafficlight.getRedYellowGreenState(tls_id)
                      for tls_id in traci.trafficlight.getIDList()}
        junction_metrics = {}
        for tls_id, controller in s.controllers.items():
            queues = {approach.name: sum(traci.lane.getLastStepHaltingNumber(lane)
                                         for lane in approach.lanes)
                      for approach in controller.inter.approaches}
            junction_metrics[tls_id] = {
                "queues": queues,
                "waiting_pedestrians": sum(controller.peds_waiting().values()),
                "phase": controller.info(),
            }
        return {"type": "frame", "t": s.t, "seed": s.seed,
                "vehicles": vehicles, "persons": persons,
                "tls": s.controller.state, "tls_states": tls_states,
                "ctrl": s.controller.info(), "metrics": m,
                "junction_metrics": junction_metrics,
                "series": list(s.metrics.series),
                "levels": {"veh": s.demand.veh_level, "ped": s.demand.ped_level}}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    print(f"TraCI WebSocket pripojenie z {websocket.client.host if websocket.client else 'unknown'}")
    if busy.locked():
        print("TraCI WebSocket odmietnutý: server už používa iné okno")
        await websocket.send_json({"type": "error", "msg":
                                   "Server už používa iné okno prehliadača. Zavri druhú kartu a skús znova."})
        await websocket.close()
        return
    loop = asyncio.get_running_loop()
    cmds = asyncio.Queue()

    async def reader():
        try:
            while True:
                cmds.put_nowait(json.loads(await websocket.receive_text()))
        except (WebSocketDisconnect, RuntimeError):
            cmds.put_nowait({"cmd": "_closed"})

    reader_task = asyncio.create_task(reader())
    r = Runner()
    async with busy:
        try:
            await websocket.send_json({"type": "connected"})
            last = time.perf_counter()
            debt = 0.0
            while True:
                # --- prikazy z prehliadaca
                closed = False
                while not cmds.empty():
                    msg = cmds.get_nowait()
                    cmd = msg.get("cmd")
                    if cmd == "_closed":
                        closed = True
                    elif cmd == "start":
                        await loop.run_in_executor(executor, r.stop)
                        if r.workspace:
                            shutil.rmtree(r.workspace["directory"], ignore_errors=True)
                        workspace = None
                        runtime_cfg = cfg
                        editor_items = msg.get("editor_items") or []
                        try:
                            workspace = await asyncio.to_thread(
                                build_editor_network, editor_items, path(cfg["network"]["net_file"]),
                                graph=msg.get("editor_graph"))
                            if workspace:
                                runtime_cfg = copy.deepcopy(cfg)
                                runtime_cfg["network"]["net_file"] = workspace["net_file"]
                                runtime_cfg["network"]["additional"] = [
                                    path("network/vtypes.add.xml"), workspace["detectors"]]
                                runtime_cfg["network"]["tls_id"] = workspace["tls_id"]
                            r = Runner(runtime_cfg, workspace)
                            r.controller = msg.get("controller", r.controller)
                            r.level = float(msg.get("level", r.level))
                            r.ped_level = float(msg.get("ped_level", r.ped_level))
                            r.seed = int(msg.get("seed", r.seed))
                            await websocket.send_json({"type": "network", "edit_revision": msg.get("edit_revision"), "geometry": geometry(
                                runtime_cfg, suppress_junctions=workspace.get("slip_lane_nodes", []) if workspace else [],
                                editor_graph=workspace.get("graph") if workspace else None),
                                                      "editor": bool(workspace)})
                            await loop.run_in_executor(executor, r.start)
                        except Exception as exc:
                            if workspace:
                                shutil.rmtree(workspace["directory"], ignore_errors=True)
                            r = Runner()
                            await websocket.send_json({"type": "error", "msg": f"Nepodarilo sa zostaviť/spustiť mapu: {exc}"})
                            continue
                        c = r.sim.controller
                        await websocket.send_json({
                            "type": "started", "controller": r.controller,
                            "stages": [{"label": st.label, "state": st.state} for st in c.stages],
                            "plan": c.info().get("plan")})
                        await websocket.send_json(await loop.run_in_executor(executor, r.frame))
                        r.running = True
                        debt = 0.0
                    elif cmd == "pause":
                        r.running = False
                    elif cmd == "resume":
                        r.running = r.sim is not None
                    elif cmd == "stop":
                        r.running = False
                        await loop.run_in_executor(executor, r.stop)
                    elif cmd == "speed":
                        r.speed = float(msg["value"])
                    elif cmd == "level":
                        if msg.get("veh") is not None:
                            r.level = float(msg["veh"])
                        if msg.get("ped") is not None:
                            r.ped_level = float(msg["ped"])
                        if r.sim:
                            r.sim.demand.set_level(veh_level=msg.get("veh"), ped_level=msg.get("ped"))
                if closed:
                    break

                # --- simulacia bezi v realnom case * rychlost
                now = time.perf_counter()
                if r.running and r.sim is not None:
                    debt += (now - last) * r.speed
                    n = min(int(debt / WEB_STEP), 200)
                    if n > 0:
                        debt -= n * WEB_STEP
                        await loop.run_in_executor(executor, r.advance, n)
                        await websocket.send_json(await loop.run_in_executor(executor, r.frame))
                    debt = min(debt, 4 * WEB_STEP)      # ked server nestiha, nedobiehame
                last = now
                await asyncio.sleep(0.05)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader_task.cancel()
            await loop.run_in_executor(executor, r.stop)
            if r.workspace:
                shutil.rmtree(r.workspace["directory"], ignore_errors=True)
            print("TraCI WebSocket odpojený")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Otvor v prehliadaci: http://localhost:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
