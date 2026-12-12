"""Whole-network regression: a village, rather than a single isolated road."""
import copy
import math

import pytest

from roads.editor import Editor
from roads.constants import EDITOR_EDGE_PREFIX
from roads.examples import village_network
from roads.input import dispatch_editor
from roads.model import Network
from roads.roundabout import roundabout_loops
from roads.sumo_export import export_network
from sim.config import load_config, path
from sim.simulation import Simulation
from sim.sumo_api import tc, traci


def test_example_village_is_connected_flat_and_editable_with_undo():
    editor = Editor()
    editor.click((-50, 0))
    editor.click((50, 0))
    original = copy.deepcopy(editor.network.to_dict())
    result = dispatch_editor(editor, {"type": "load_example", "name": "village"})
    graph = editor.network
    assert result["changed"]
    assert len(roundabout_loops(graph)) == 2
    assert sum(node.type == "traffic_light" for node in graph.nodes.values()) == 4
    reached, pending = set(), [next(iter(graph.nodes))]
    while pending:
        node_id = pending.pop()
        if node_id in reached:
            continue
        reached.add(node_id)
        for key in graph.nodes[node_id].segment_ids:
            segment = graph.segments[key]
            pending.extend([segment.start_node, segment.end_node])
    assert reached == set(graph.nodes)
    assert all(node.elevation == 0 for node in graph.nodes.values())
    assert all(segment.structure == "ground" for segment in graph.segments.values())
    village = copy.deepcopy(graph.to_dict())
    assert editor.undo() and graph.to_dict() == original
    assert editor.redo() and graph.to_dict() == village
    assert Network.from_dict(village).to_dict() == village


def test_loading_a_saved_map_keeps_its_profiles_and_controls_exactly():
    village = village_network().to_dict()
    editor = Editor()
    dispatch_editor(editor, {"type": "load_graph", "network": village})
    assert editor.network.to_dict() == village


@pytest.mark.parametrize("action", ["upgrade_segment", "remove_segment", "convert_slip_lane"])
def test_road_edits_preserve_unrelated_village_signals_and_crossings(action):
    editor = Editor(village_network())
    before = copy.deepcopy(editor.network.to_dict())
    segment = next(s for s in editor.network.segments.values() if s.role == "road"
                   and all(abs(editor.network.nodes[key].y + 130) < .1 for key in (s.start_node, s.end_node)))
    signal_state = {n.id: n.to_dict() for n in editor.network.nodes.values() if n.type == "traffic_light"}
    assert dispatch_editor(editor, {"type": action, "segment_id": segment.id,
                                    "lanes_forward": 2, "lanes_reverse": 1})["changed"]
    for key, state in signal_state.items():
        assert editor.network.nodes[key].to_dict() == state
    assert editor.undo() and editor.network.to_dict() == before


def test_upgrading_a_ring_changes_the_complete_circle_and_preserves_centered_lanes():
    editor = Editor(village_network())
    first = roundabout_loops(editor.network)[0]
    dispatch_editor(editor, {"type": "upgrade_segment", "segment_id": first[0],
                             "lanes_forward": 2, "lanes_reverse": 0})
    for key in first:
        road = editor.network.road_types[editor.network.segments[key].road_type]
        assert len(road.lanes) == 2
        assert sum(lane.offset for lane in road.lanes) == pytest.approx(0)
    assert len(roundabout_loops(editor.network)) == 2


@pytest.mark.parametrize("controller", ["fixed", "actuated", "adaptive"])
def test_village_traffic_uses_boundary_trips_and_all_signals(tmp_path, controller):
    output = export_network(village_network(), tmp_path)
    cfg = copy.deepcopy(load_config())
    cfg["network"].update(net_file=output["net"], tls_id=None,
                           additional=[path("network/vtypes.add.xml")])
    sim = Simulation(cfg, controller, seed=37, level=.3, ped_level=.3,
                     duration=300, warmup=0, step_length=.5)
    arrivals, pedestrians, collisions, ring_visits = 0, 0, 0, set()
    sim.start()
    try:
        sources, sinks = sim.demand._boundary_edges()
        source_ids, sink_ids = {e.getID() for e in sources}, {e.getID() for e in sinks}
        for arm in sim.demand.arms:
            for movement in arm["moves"]:
                for route_id in sim.demand.route_variants.get(movement.id, [movement.id]):
                    route = traci.route.getEdges(route_id)
                    assert route[0] in source_ids, (route_id, route)
                    assert route[-1] in sink_ids, (route_id, route)
        assert len(sim.controllers) == 4
        ring_nodes = [set(loop) for loop in roundabout_loops(village_network())]
        while not sim.finished():
            sim.step()
            arrivals += len(traci.simulation.getArrivedIDList())
            pedestrians += len(traci.simulation.getArrivedPersonIDList())
            collisions += traci.simulation.getCollidingVehiclesNumber()
            for vehicle in sim.veh.values():
                assert all(math.isfinite(value) for value in vehicle[tc.VAR_POSITION])
                edge = vehicle[tc.VAR_ROAD_ID]
                for index, keys in enumerate(ring_nodes):
                    if any(edge == f"{EDITOR_EDGE_PREFIX}{key}_f" for key in keys):
                        ring_visits.add(index)
        assert arrivals > 10 and pedestrians > 0
        assert ring_visits == {0, 1}
        assert collisions == sim.metrics.teleports == 0
        assert all(controller.switches > 0 for controller in sim.controllers.values())
    finally:
        sim.close()
