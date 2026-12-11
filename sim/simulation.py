"""
Jeden beh simulacie: SUMO + generator dopytu + riadenie semafora + metriky.

Cyklus jedneho kroku:
    1. generator prida nove vozidla a chodcov
    2. traci.simulationStep()  - SUMO posunie cas o step_length
    3. nacitaju sa udaje o vozidlach (subscriptions) a detektoroch
    4. riadiaci algoritmus rozhodne o signaloch na dalsi krok
    5. metriky sa aktualizuju
"""
import os

from .config import controller_params, path
from .controllers import CONTROLLERS
from .demand import TrafficDemand
from .intersection import Intersection
from .metrics import Metrics
from .sumo_api import USE_LIBSUMO, sumolib, tc, traci

VEH_VARS = [tc.VAR_SPEED, tc.VAR_ROAD_ID, tc.VAR_POSITION, tc.VAR_ANGLE, tc.VAR_TYPE]
PER_VARS = [tc.VAR_SPEED, tc.VAR_POSITION, tc.VAR_ANGLE, tc.VAR_ROAD_ID]

_INTERSECTIONS = {}


class UncontrolledController:
    """Status for networks whose right-of-way is handled entirely by SUMO."""
    state = ""
    stages = ()
    switches = 0

    def info(self):
        return {"stage": -1, "stage_label": "Prednosť v jazde", "elapsed": 0,
                "transition": False, "state": "", "switches": 0, "uncontrolled": True}


def get_intersection(net_file, tls_id=None):
    key = (net_file, tls_id)
    if key not in _INTERSECTIONS:
        _INTERSECTIONS[key] = Intersection(net_file, tls_id)
    return _INTERSECTIONS[key]


class Simulation:
    def __init__(self, cfg, controller="adaptive", level=1.0, ped_level=None, seed=1,
                 gui=False, duration=None, warmup=None, step_length=None, endless=False):
        self.cfg = cfg
        sc = cfg["simulation"]
        self.dt = step_length or sc["step_length"]
        self.warmup = sc["warmup"] if warmup is None else warmup
        self.duration = sc["duration"] if duration is None else duration
        self.gen_end = float("inf") if endless else self.warmup + self.duration
        self.drain_max = sc.get("drain_max", 900)
        self.seed = seed
        self.gui = gui
        self.controller_name = controller

        net = path(cfg["network"]["net_file"])
        self.inter = get_intersection(net, cfg["network"].get("tls_id"))
        dc = cfg["demand"]
        self.demand = TrafficDemand(self.inter, path(dc["counts_file"]), dc["hour"], dc["ped_offset"],
                                    seed=seed, veh_level=level, ped_level=ped_level)
        params = controller_params(cfg, controller)
        if params.get("design_level"):
            params["design_level_value"] = dc["levels"][params["design_level"]]
        self.controllers = {}
        for tls in self.inter.net.getTrafficLights():
            intersection = (self.inter if tls.getID() == self.inter.tls_id
                            else get_intersection(net, tls.getID()))
            demand = self.demand if tls.getID() == self.inter.tls_id else None
            self.controllers[tls.getID()] = CONTROLLERS[controller](
                intersection, params.copy(), demand, self.dt)
        self.controller = self.controllers.get(self.inter.tls_id, UncontrolledController())
        self.metrics = Metrics(self.inter, self.demand, self.warmup, self.gen_end, self.dt)
        self.veh = {}
        self.per = {}
        self.t = 0.0
        self.running = False

    def sumo_cmd(self):
        sc = self.cfg["simulation"]
        binary = sumolib.checkBinary("sumo-gui" if self.gui else "sumo")
        add = ",".join(path(a) for a in self.cfg["network"]["additional"])
        cmd = [binary,
               "-n", path(self.cfg["network"]["net_file"]),
               "-a", add,
               "--step-length", str(self.dt),
               "--seed", str(self.seed),
               "--time-to-teleport", str(sc.get("teleport", -1)),
               "--pedestrian.model", "striping",
               # proti zaseknutiu chodcov a vozidiel v krizovatke pri extremnej doprave
               "--pedestrian.striping.jamtime.crossing", "5",
               "--ignore-junction-blocker", str(sc.get("ignore_junction_blocker", 10)),
               "--no-step-log", "true",
               "--no-warnings", "true",
               "--duration-log.disable", "true"]
        if self.gui:
            cmd += ["--start", "--delay", "100"]
        return cmd

    def start(self):
        if USE_LIBSUMO and self.gui:
            raise RuntimeError("sumo-gui nefunguje s libsumo, nastavte USE_LIBSUMO=0")
        traci.start(self.sumo_cmd())
        self.running = True
        self.demand.setup()
        for controller in self.controllers.values():
            controller.setup()
        self.t = traci.simulation.getTime()

    def step(self):
        t = traci.simulation.getTime()
        if t < self.gen_end:
            self.demand.step(t, self.dt)
        traci.simulationStep()
        self.t = t = traci.simulation.getTime()

        for vid in traci.simulation.getDepartedIDList():
            traci.vehicle.subscribe(vid, VEH_VARS)
            self.metrics.on_departed(vid, t)
        for pid in traci.simulation.getDepartedPersonIDList():
            traci.person.subscribe(pid, PER_VARS)
            self.metrics.on_person_departed(pid, t)
        self.veh = traci.vehicle.getAllSubscriptionResults()
        self.per = traci.person.getAllSubscriptionResults()

        for controller in self.controllers.values():
            controller.step(t)
        self.metrics.step(t, self.veh, self.per,
                          traci.simulation.getArrivedIDList(),
                          traci.simulation.getArrivedPersonIDList(),
                          traci.simulation.getPendingVehicles(),
                          traci.simulation.getStartingTeleportNumber())
        return t

    def finished(self):
        if self.t < self.gen_end:
            return False
        if self.t >= self.gen_end + self.drain_max:
            return True
        return traci.simulation.getMinExpectedNumber() == 0

    def run(self, verbose=False):
        self.start()
        try:
            while not self.finished():
                self.step()
                if verbose and int(self.t) % 600 == 0:
                    m = self.metrics
                    print(f"  t={self.t:6.0f}s  vozidiel={len(self.veh):3d}  chodcov={len(self.per):3d}  "
                          f"kolona={sum(m.queue_now.values()):3d}")
            self.metrics.finish(self.t)
            res = self.metrics.summary()
        finally:
            self.close()
        res.update({"controller": self.controller_name, "seed": self.seed,
                    "level": self.demand.veh_level,
                    "switches": sum(controller.switches for controller in self.controllers.values()),
                    "controller_nodes": sorted(self.controllers)})
        return res

    def close(self):
        if self.running:
            traci.close()
            self.running = False
