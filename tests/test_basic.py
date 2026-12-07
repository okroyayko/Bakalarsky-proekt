"""Zakladne testy: python -m pytest -q"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("USE_LIBSUMO", "1")

from sim.config import load_config, path  # noqa: E402
from sim.controllers.base import BaseController  # noqa: E402
from sim.intersection import Intersection  # noqa: E402
from sim.simulation import Simulation  # noqa: E402

CFG = load_config()
NET = path(CFG["network"]["net_file"])


def test_intersection_structure():
    inter = Intersection(NET)
    assert {a.name for a in inter.approaches} == {"sever", "juh", "vychod", "zapad"}
    assert len(inter.movements) == 12               # 4 ramena x (vlavo, rovno, vpravo)
    assert len(inter.crossings) == 4
    assert all(c.arm != "?" for c in inter.crossings)


def test_transition_has_yellow_and_all_red():
    c = BaseController.__new__(BaseController)
    c.p = {"yellow": 3.0, "all_red": 1.0, "ped_speed": 1.2}
    c.veh_idx, c.ped_idx = [0, 1], [2]
    c.link_crossing = [None, None, "x"]

    class Cr:
        length = 6.0
    c.inter = type("I", (), {"crossing_by_id": {"x": Cr()}})()
    seq = c.transition("GrG", "rGr")
    states = [s for s, _ in seq]
    assert states[0] == "Grr"          # najprv cervena pre chodcov
    assert states[1] == "yrr"          # zlta pre vozidla
    assert states[2] == "rrr"          # vsetko cervene
    assert states[-1] == "rGr"
    assert seq[0][1] == 5              # 6 m / 1.2 m/s


@pytest.mark.parametrize("controller", ["fixed", "actuated", "adaptive"])
def test_short_run(controller):
    sim = Simulation(CFG, controller, level=1.0, seed=1, warmup=60, duration=600)
    res = sim.run()
    assert res["throughput_veh_h"] > 0
    assert res["unfinished_veh"] == 0
    assert res["teleports"] == 0
    assert 0 < res["avg_wait_veh"] < 120


def test_fixed_seed_replays_the_same_generated_traffic_and_new_seed_changes_it():
    def demand_trace(seed):
        sim = Simulation(CFG, "fixed", level=1.0, seed=seed, warmup=0,
                         duration=180, step_length=0.5)
        sim.run()
        return list(sim.demand.vehicle_info.items())

    first = demand_trace(117)
    replay = demand_trace(117)
    alternate = demand_trace(118)

    assert first
    assert first == replay
    assert first != alternate
