"""Live metrics remain useful while the simulation is running."""
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sim.config import load_config, path  # noqa: E402
from sim.intersection import Intersection  # noqa: E402
from sim.metrics import Metrics  # noqa: E402


def test_live_metrics_report_teleported_vehicles_immediately():
    config = load_config()
    network = path(config["network"]["net_file"])
    metrics = Metrics(Intersection(network), demand=object(), warmup=0,
                      gen_end=100, step_length=1)

    metrics.step(1, {}, {}, [], [], [], teleports=2)

    assert metrics.live()["teleports"] == 2


def test_chart_wait_average_uses_the_rolling_ten_minute_window():
    config = load_config()
    metrics = Metrics(
        Intersection(path(config["network"]["net_file"])),
        demand=SimpleNamespace(vehicle_info={"v1": (5, "zapad")}),
        warmup=0, gen_end=1000, step_length=1,
    )
    metrics.veh_wait["v1"] = 30

    metrics.step(10, {}, {}, ["v1"], [], [])
    assert metrics.series[-1]["avg_wait"] == 30

    # The completed trip remains in the overall experiment average, but falls
    # out of the rolling graph after its 10-minute window expires.
    metrics.step(620, {}, {}, [], [], [])
    assert metrics.avg(metrics.done_veh) == 30
    assert metrics.series[-1]["avg_wait"] == 0


def test_live_chart_history_is_bounded_to_ten_minutes():
    config = load_config()
    metrics = Metrics(Intersection(path(config["network"]["net_file"])), demand=object(),
                      warmup=0, gen_end=1000, step_length=1)

    for second in range(10, 710, 10):
        metrics.step(second, {}, {}, [], [], [])

    assert len(metrics.series) == 60
    assert metrics.series[0]["t"] == 110
    assert metrics.series[-1]["t"] == 700


def test_chart_sampling_does_not_duplicate_points_inside_the_same_ten_seconds():
    config = load_config()
    metrics = Metrics(Intersection(path(config["network"]["net_file"])), demand=object(),
                      warmup=0, gen_end=100, step_length=0.5)

    metrics.step(0, {}, {}, [], [], [])
    metrics.step(0.5, {}, {}, [], [], [])
    assert not metrics.series
    metrics.step(10, {}, {}, [], [], [])
    metrics.step(10.5, {}, {}, [], [], [])
    assert len(metrics.series) == 1
    metrics.step(20, {}, {}, [], [], [])
    assert len(metrics.series) == 2
