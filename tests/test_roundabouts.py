"""Roundabout geometry, right-of-way, persistence, and running traffic."""
import copy
import math
import xml.etree.ElementTree as ET

import pytest

from roads.editor import Editor
from roads.geometry import bezier_point, bezier_tangent
from roads.input import dispatch_editor, import_road_items
from roads.model import Network
from roads.render import road_items
from roads.render import crosswalk_items
from roads.roundabout import create_roundabout, roundabout_loops
from roads.sumo_export import export_network
from sim.config import load_config, path
from sim.sumo_api import sumolib


def attach_arms(editor, radius=28):
    for angle in (0, math.pi / 2, math.pi, 3 * math.pi / 2):
        editor.click((radius * math.cos(angle), radius * math.sin(angle)))
        assert editor.click(((radius + 65) * math.cos(angle), (radius + 65) * math.sin(angle)))["committed"]


@pytest.mark.parametrize("lanes", [1, 2])
def test_roundabout_is_a_counterclockwise_oneway_cycle_without_prefab_arms(lanes):
    editor = Editor()
    create_roundabout(editor, (0, 0), 28, lanes)
    loops = roundabout_loops(editor.network)
    assert len(loops) == 1 and len(loops[0]) == 8
    assert len(editor.network.nodes) == 8
    assert all(len(node.segment_ids) == 2 for node in editor.network.nodes.values())
    assert all(segment.role == "roundabout" for segment in editor.network.segments.values())
    for key in loops[0]:
        segment = editor.network.segments[key]
        road = editor.network.road_types[segment.road_type]
        assert len(road.lanes) == lanes
        assert all(lane.direction == "forward" for lane in road.lanes)
        curve = editor.curve_for(segment)
        for t in (0, .25, .5, .75, 1):
            point, tangent = bezier_point(curve, t), bezier_tangent(curve, t)
            assert math.hypot(*point) == pytest.approx(28, abs=.015)
            assert point[0] * tangent[1] - point[1] * tangent[0] > 0
        assert segment.crosswalk_start is segment.crosswalk_end is False


@pytest.mark.parametrize("radius", [8, 12, 37, 85, 200])
def test_roundabout_radius_is_free_and_never_adds_unrequested_approaches(radius):
    editor = Editor()
    create_roundabout(editor, (25, -40), radius)
    assert len(editor.network.nodes) == len(editor.network.segments) == 8
    assert all(math.dist(node.point, (25, -40)) == pytest.approx(radius)
               for node in editor.network.nodes.values())
    assert all(segment.role == "roundabout" for segment in editor.network.segments.values())


def test_tiny_ring_attachment_reuses_a_node_instead_of_making_too_short_arcs():
    editor = Editor()
    create_roundabout(editor, (0, 0), 8)
    angle = math.radians(20)
    editor.click((8 * math.cos(angle), 8 * math.sin(angle)), snap_radius=.8)
    result = editor.click((65 * math.cos(angle), 65 * math.sin(angle)), snap_radius=.8)
    assert result["committed"], result
    assert len(roundabout_loops(editor.network)) == 1
    assert sum(len(node.segment_ids) == 3 for node in editor.network.nodes.values()) == 1


def test_roundabout_replaces_existing_junction_and_undo_restores_it():
    editor = Editor()
    for start, end in (((-110, 0), (110, 0)), ((0, -110), (0, 110))):
        editor.click(start)
        assert editor.click(end)["committed"]
    center = next(node for node in editor.network.nodes.values() if len(node.segment_ids) == 4)
    editor.network.set_node_type(center.id, "traffic_light")
    before = copy.deepcopy(editor.network.to_dict())
    result = dispatch_editor(editor, {"type": "roundabout", "point": [0, 0], "radius": 28})
    assert result["changed"] and center.id not in editor.network.nodes
    assert not any(node.type == "traffic_light" for node in editor.network.nodes.values())
    assert len(roundabout_loops(editor.network)) == 1
    assert all(math.hypot(node.x, node.y) >= 27.99 for node in editor.network.nodes.values())
    assert editor.undo()
    assert editor.network.to_dict() == before
    assert editor.redo()
    assert len(roundabout_loops(editor.network)) == 1
    loaded = Network.from_dict(editor.network.to_dict())
    assert roundabout_loops(loaded) == roundabout_loops(editor.network)


def test_roundabout_can_replace_a_point_in_the_middle_of_a_road():
    editor = Editor()
    editor.click((-110, 0))
    assert editor.click((110, 0))["committed"]
    create_roundabout(editor, (0, 0), 22)
    assert len(roundabout_loops(editor.network)) == 1
    assert sum(len(node.segment_ids) == 3 for node in editor.network.nodes.values()) == 2


def test_roundabout_remains_a_cycle_after_attaching_an_extra_street():
    editor = Editor()
    create_roundabout(editor, (0, 0), 28)
    attach_arms(editor)
    angle = math.radians(22.5)
    editor.click((28 * math.cos(angle), 28 * math.sin(angle)))
    assert editor.click((95 * math.cos(angle), 95 * math.sin(angle)))["committed"]
    assert len(roundabout_loops(editor.network)) == 1
    assert len(roundabout_loops(editor.network)[0]) == 9
    assert sum(len(node.segment_ids) == 3 for node in editor.network.nodes.values()) == 5
    assert len(crosswalk_items(editor)) == 5
    approach = next(segment for segment in editor.network.segments.values()
                    if segment.role != "roundabout" and segment.crosswalk_start is None
                    and segment.crosswalk_end is None)
    endpoint = next(node for node in (editor.network.nodes[approach.start_node],
                                     editor.network.nodes[approach.end_node])
                    if len(node.segment_ids) == 3)
    assert not editor.toggle_crosswalk_at(approach.id, endpoint.point)["enabled"]
    assert len(crosswalk_items(editor)) == 4


def test_roundabout_items_keep_ring_semantics_when_reimported():
    editor = Editor()
    create_roundabout(editor, (0, 0), 28, 2)
    imported = Editor()
    import_road_items(imported, road_items(editor))
    assert len(roundabout_loops(imported.network)) == 1
    for segment in imported.network.segments.values():
        if segment.role == "roundabout":
            assert sum(lane.offset for lane in imported.network.road_types[segment.road_type].lanes) == pytest.approx(0)


@pytest.mark.parametrize("kwargs", [{"radius": 5}, {"radius": float("nan")}, {"lanes": 3}])
def test_invalid_roundabout_is_rejected_without_changing_the_map(kwargs):
    editor = Editor()
    before = copy.deepcopy(editor.network.to_dict())
    with pytest.raises(ValueError):
        create_roundabout(editor, (0, 0), **kwargs)
    assert editor.network.to_dict() == before


def test_compiled_roundabout_yields_to_circulating_traffic_and_has_all_exit_routes(tmp_path):
    editor = Editor()
    create_roundabout(editor, (0, 0), 28)
    attach_arms(editor)
    output = export_network(editor.network, tmp_path)
    root = ET.parse(output["net"]).getroot()
    assert len(root.findall("roundabout")) == 1
    network = sumolib.net.readNet(output["net"], withInternal=True)
    ring_ids = set(root.find("roundabout").get("edges").split())
    assert len(ring_ids) == 8
    sources = [edge for edge in network.getEdges(withInternal=False)
               if edge.getFromNode().getType() == "dead_end"]
    sinks = [edge for edge in network.getEdges(withInternal=False)
             if edge.getToNode().getType() == "dead_end"]
    assert len(sources) == len(sinks) == 4
    for source in sources:
        connections = [connection for choices in source.getOutgoing().values() for connection in choices
                       if connection.getTo().getID() in ring_ids]
        assert connections and all(connection.getState() in ("m", "s") for connection in connections)
        for sink in sinks:
            if source.getFromNode() == sink.getToNode():
                continue
            route, _ = network.getShortestPath(source, sink, vClass="passenger")
            assert route and any(edge.getID() in ring_ids for edge in route)


@pytest.mark.parametrize("radius,lanes", [(8, 1), (8, 2), (28, 1), (28, 2)])
def test_standalone_roundabout_runs_traffic_without_any_traffic_light(tmp_path, radius, lanes):
    from sim.simulation import Simulation
    from sim.sumo_api import tc, traci

    editor = Editor()
    create_roundabout(editor, (0, 0), radius, lanes)
    attach_arms(editor, radius)
    output = export_network(editor.network, tmp_path)
    config = copy.deepcopy(load_config())
    config["network"].update(net_file=output["net"], tls_id=None,
                             additional=[path("network/vtypes.add.xml")])
    sim = Simulation(config, "adaptive", seed=37, level=.4, ped_level=.2,
                     duration=180, warmup=0, step_length=.5)
    assert not sim.controllers and sim.controller.info()["uncontrolled"]
    ring_ids = set(ET.parse(output["net"]).getroot().find("roundabout").get("edges").split())
    steps = sim.step
    observations = []

    def checked_step():
        time = steps()
        assert traci.simulation.getCollidingVehiclesNumber() == 0
        for vehicle in sim.veh.values():
            if vehicle[tc.VAR_ROAD_ID] not in ring_ids:
                continue
            x, y = vehicle[tc.VAR_POSITION]
            angle = math.radians(vehicle[tc.VAR_ANGLE])
            # SUMO heading is clockwise from north. A CCW car's velocity
            # must have a positive angular component around the island.
            angular = x * math.cos(angle) - y * math.sin(angle)
            assert angular > 0
            observations.append(angular)
        return time

    sim.step = checked_step
    result = sim.run()
    assert observations
    assert result["throughput_veh_h"] > 0
    assert result["teleports"] == 0
    assert result["unfinished_veh"] == 0
