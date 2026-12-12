"""Traffic chooses legal turns with a bounded random share."""
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sim.demand import (TURN_RANDOMNESS, load_counts, turn_probabilities,
                        vehicle_type_probabilities)  # noqa: E402


def test_random_turn_share_keeps_rare_legal_turns_active():
    probabilities = turn_probabilities([0.75, 0.15, 0.10])
    assert np.isclose(probabilities.sum(), 1)
    assert probabilities[0] < 0.75
    assert probabilities[1] > 0.15
    assert probabilities[2] > 0.10
    assert np.all(probabilities >= TURN_RANDOMNESS / 3)


def test_turn_probabilities_handle_missing_counts_and_single_route():
    assert np.allclose(turn_probabilities([0, 0]), [0.5, 0.5])
    assert np.allclose(turn_probabilities([1]), [1])


def test_invalid_turn_counts_never_create_invalid_sampling_probabilities():
    probabilities = turn_probabilities([1e308, 1e308, -0.3, np.nan, np.inf])
    assert np.all(np.isfinite(probabilities))
    assert np.all(probabilities >= 0)
    assert np.isclose(probabilities.sum(), 1.0)


def test_vehicle_type_shares_are_normalized_even_when_source_data_is_invalid():
    probabilities = vehicle_type_probabilities(0.8, 0.8)
    assert np.allclose(probabilities, [0.0, 0.5, 0.5])
    assert np.all(vehicle_type_probabilities(np.nan, -0.1) >= 0)
    assert np.isclose(vehicle_type_probabilities(np.nan, -0.1).sum(), 1.0)


@pytest.mark.parametrize("flow", ["-1", "nan", "inf", "not-a-number"])
def test_count_loader_rejects_invalid_flow_data_with_a_clear_error(tmp_path, flow):
    counts = tmp_path / "counts.csv"
    counts.write_text(
        "hodina,rameno,vozidla_h,chodci_h,vlavo,rovno,vpravo,nakladne,autobusy\n"
        f"10,zapad,{flow},12,0.2,0.6,0.2,0.05,0.02\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="vozidla_h"):
        load_counts(counts, 10)


def test_count_loader_rejects_duplicate_approaches_in_the_selected_hour(tmp_path):
    counts = tmp_path / "counts.csv"
    row = "10,zapad,100,10,0.2,0.6,0.2,0.05,0.02\n"
    counts.write_text(
        "hodina,rameno,vozidla_h,chodci_h,vlavo,rovno,vpravo,nakladne,autobusy\n" + row + row,
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicitný záznam"):
        load_counts(counts, 10)


def test_bus_only_street_generates_buses_instead_of_crashing_with_a_car(tmp_path):
    import copy
    from roads.editor import Editor
    from roads.model import RoadType
    from roads.sumo_export import export_network
    from sim.config import load_config, path
    from sim.simulation import Simulation
    from sim.sumo_api import traci

    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(
        1, 1, forward_outer_kind="bus", backward_outer_kind="bus"))
    editor.click((-80, 0))
    assert editor.click((80, 0))["committed"]
    output = export_network(editor.network, tmp_path)
    cfg = copy.deepcopy(load_config())
    cfg["network"].update(net_file=output["net"], tls_id=None,
                           additional=[path("network/vtypes.add.xml")])
    sim = Simulation(cfg, "fixed", level=.3, ped_level=0, seed=5,
                     duration=120, warmup=0, step_length=.5)
    seen, arrived = set(), 0
    sim.start()
    try:
        while not sim.finished():
            sim.step()
            arrived += len(traci.simulation.getArrivedIDList())
            for vehicle in traci.vehicle.getIDList():
                seen.add(traci.vehicle.getTypeID(vehicle))
        assert seen == {"autobus"}
        assert arrived > 0 and sim.metrics.teleports == 0
    finally:
        sim.close()

