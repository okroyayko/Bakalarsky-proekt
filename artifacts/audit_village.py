"""Longer village regressions; no visible browser or SUMO GUI is opened."""
import copy
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from roads.editor import Editor
from roads.examples import village_network
from roads.sumo_export import export_network
from roads.surfaces import network_surfaces, _contains
from roads.geometry import project_to_line
from sim.config import load_config, path
from sim.simulation import Simulation
from sim.sumo_api import tc, traci


def main():
    out = ROOT / "artifacts/village_audit"
    network = village_network()
    output = export_network(network, out)
    surfaces = network_surfaces(Editor(network))
    polygons = [p["surface"] for p in surfaces["junctions"]]
    islands = [p["grass"] for p in surfaces["islands"]]
    road_rows = [(r["shape"], r["width"] / 2 + .25) for r in surfaces["roads"]]

    def paved(point):
        if any(_contains(p, point) for p in islands):
            return False
        return any(_contains(p, point) for p in polygons) or any(
            min(project_to_line(point, a, b)[2] for a, b in zip(shape, shape[1:])) <= half
            for shape, half in road_rows)

    reports = []
    for controller in ("fixed", "actuated", "adaptive"):
        cfg = copy.deepcopy(load_config())
        cfg["network"].update(net_file=output["net"], tls_id=None,
                               additional=[path("network/vtypes.add.xml")])
        sim = Simulation(cfg, controller, seed=37, level=.3, ped_level=.3,
                         duration=900, warmup=0, step_length=.5)
        counts = Counter()
        offroad = []
        started = time.monotonic()
        sim.start()
        print(controller, "setup", round(time.monotonic()-started, 2), flush=True)
        try:
            while not sim.finished():
                sim.step()
                counts["collisions"] += traci.simulation.getCollidingVehiclesNumber()
                counts["arrived"] += len(traci.simulation.getArrivedIDList())
                counts["ped_arrived"] += len(traci.simulation.getArrivedPersonIDList())
                if int(sim.t * 2) % 20 == 0:
                    for vehicle, data in sim.veh.items():
                        edge = data[tc.VAR_ROAD_ID]
                        counts["positions"] += 1
                        counts[edge] += 1
                        point = data[tc.VAR_POSITION]
                        if not paved(point) and len(offroad) < 30:
                            offroad.append({"time":sim.t,"vehicle":vehicle,"edge":edge,"point":point})
                if int(sim.t * 2) % 600 == 0:
                    print(controller, sim.t, "vehicles",len(sim.veh),"persons",len(sim.per), flush=True)
            sim.metrics.finish(sim.t)
            report = {"controller":controller,"seconds":round(time.monotonic()-started,2),
                      "summary":sim.metrics.summary(),"counts":dict(counts),"offroad":offroad,
                      "switches":{key:c.switches for key,c in sim.controllers.items()},
                      "remaining_pedestrians":[{"id":pid,"edge":traci.person.getRoadID(pid),"position":traci.person.getPosition(pid),"waiting":traci.person.getWaitingTime(pid),"stage":traci.person.getStage(pid).edges} for pid in traci.person.getIDList()]}
            reports.append(report)
            (out / "report.json").write_text(json.dumps(reports,indent=2),encoding="utf-8")
            print(json.dumps({k:v for k,v in report.items() if k != "counts"}), flush=True)
        finally:
            sim.close()


if __name__ == "__main__":
    main()
