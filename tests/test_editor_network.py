"""Web editor roads must become real SUMO roads and carry simulated traffic."""
import copy
import math
import os
import shutil
import xml.etree.ElementTree as ET

import pytest

os.environ.setdefault("USE_LIBSUMO", "1")

from sim.config import load_config, path  # noqa: E402
from sim.simulation import Simulation  # noqa: E402
from sim.sumo_api import tc  # noqa: E402
from web.editor_network import (_apply_lane_connection_overrides, _build_graph, _editor_segments, _lane_connections,
                                build_editor_network)  # noqa: E402


def test_editor_road_settings_keep_direction_and_sidewalk_width():
    segments = _editor_segments([{
        "kind": "road", "points": [[0, 0], [20, 0]], "lanes": 2,
        "lanesForward": 2, "lanesReverse": 0, "sidewalkWidth": 4,
    }])
    assert len(segments) == 1
    assert (segments[0].ab, segments[0].ba, segments[0].sidewalk_width) == (2, 0, 4)

    nodes, edges, _, _, connections, _ = _build_graph({}, segments, [], base_count=0)
    edge = edges.find("edge")
    assert edge is not None
    assert edge.get("numLanes") == "2"
    assert edge.get("sidewalkWidth") == "4.00"
    assert len(edges.findall("edge")) == 1
    assert connections == []


def test_slip_lane_export_is_one_way_and_reports_merge_coordinates():
    item = {"kind": "road", "points": [[300, 240], [340, 250]],
            "bezier": [[300, 240], [312, 240], [328, 250], [340, 250]],
            "lanesForward": 1, "lanesReverse": 0, "sidewalkWidth": 0,
            "slipLane": True}
    segments = _editor_segments([item])
    assert len(segments) == 1 and segments[0].slip_lane
    assert (segments[0].ab, segments[0].ba, segments[0].sidewalk_width) == (1, 0, 0)
    workspace = build_editor_network([item], path(load_config()["network"]["net_file"]))
    try:
        assert len(workspace["slip_lane_nodes"]) == 1
        assert workspace["slip_lane_nodes"][0] == pytest.approx(segments[0].b)
        root = ET.parse(workspace["net_file"]).getroot()
        custom = [edge for edge in root.findall("edge") if edge.get("id") in workspace["custom_edges"]]
        assert sum(len(edge.findall("lane")) for edge in custom) == 1
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_free_turn_slip_lane_connects_inbound_to_outbound_as_a_separate_route():
    items = [
        {"kind": "road", "points": [[0, 100], [0, -100]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 0},
        {"kind": "road", "points": [[30, 0], [100, 0]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 0},
        {"kind": "road", "points": [[0, 30], [30, 0]],
         "bezier": [[0, 30], [2, 8], [16, 0], [30, 0]],
         "lanesForward": 1, "lanesReverse": 0, "sidewalkWidth": 0, "slipLane": True},
    ]
    segments = _editor_segments(items)
    _nodes, edges, _custom, _no_sidewalk, connections, _crossings = _build_graph(
        {}, segments, items, base_count=0)
    slip = next(segment for segment in segments if segment.slip_lane)
    slip_edge = next(edge.get("id") for edge in edges.findall("edge")
                     if len(edge.get("shape", "").split()) > 2)
    assert any(connection["to"] == slip_edge for connection in connections)
    assert any(connection["from"] == slip_edge for connection in connections)
    assert (slip.ab, slip.ba) == (1, 0)


def test_asymmetric_road_lanes_and_speed_limit_reach_sumo():
    segments = _editor_segments([{
        "kind": "road", "points": [[0, 0], [30, 0]], "lanes": 3,
        "lanesForward": 3, "lanesReverse": 1, "sidewalkWidth": 0,
        "speed": 19.44,
    }])
    assert len(segments) == 1
    assert (segments[0].ab, segments[0].ba, segments[0].speed) == pytest.approx((3, 1, 19.44))
    _nodes, edges, *_ = _build_graph({}, segments, [], base_count=0)
    actual = sorted((int(edge.get("numLanes")), float(edge.get("speed")))
                    for edge in edges.findall("edge"))
    assert [lanes for lanes, _speed in actual] == [1, 3]
    assert [speed for _lanes, speed in actual] == pytest.approx([19.44, 19.44])


def test_compiled_asymmetric_road_keeps_lane_counts_and_speed():
    workspace = build_editor_network([{
        "kind": "road", "points": [[300, 240], [360, 240]], "lanes": 3,
        "lanesForward": 3, "lanesReverse": 1, "sidewalkWidth": 0,
        "speed": 19.44,
    }], path(load_config()["network"]["net_file"]))
    try:
        root = ET.parse(workspace["net_file"]).getroot()
        custom = [edge for edge in root.findall("edge")
                  if edge.get("id") in workspace["custom_edges"]]
        compiled = sorted((len(edge.findall("lane")),
                           float(edge.find("lane").get("speed"))) for edge in custom)
        assert [lanes for lanes, _speed in compiled] == [1, 3]
        assert [speed for _lanes, speed in compiled] == pytest.approx([19.44, 19.44])
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_curved_item_compiles_as_one_shaped_edge_per_direction():
    curve = [[0, 0], [6, 3], [12, 6], [18, 3], [24, 0]]
    segments = _editor_segments([{"kind": "road", "points": curve, "lanes": 1}])
    assert len(segments) == 1
    nodes, edges, _, _, _, _ = _build_graph({}, segments, [], base_count=0)
    assert len(nodes.findall("node")) == 2
    assert len(edges.findall("edge")) == 2
    assert len(edges.findall("edge")[0].get("shape").split()) == len(curve)


def test_core_bezier_is_exported_as_one_edge_with_curved_shape_and_no_guessed_tls():
    bezier = [[0, 0], [15, 25], [35, 25], [50, 0]]
    segments = _editor_segments([{"kind": "road", "points": [[0, 0], [50, 0]],
                                  "bezier": bezier, "lanesForward": 1, "lanesReverse": 0}])
    nodes, edges, _, _, _, _ = _build_graph({}, segments, [], base_count=0)
    assert len(edges.findall("edge")) == 1
    shape = edges.find("edge").get("shape")
    assert len(shape.split()) > 2
    assert all(node.get("type") != "traffic_light" for node in nodes.findall("node"))


def test_t_junction_splits_shaped_edge_at_actual_curve_intersection():
    items = [
        {"kind": "road", "points": [[0, 0], [50, 0]],
         "bezier": [[0, 0], [15, 20], [35, 20], [50, 0]], "lanes": 1},
        {"kind": "road", "points": [[25, 30], [25, 10]], "lanes": 1},
    ]
    segments = _editor_segments(items)
    nodes, edges, _, _, connections, _ = _build_graph({}, segments, items, base_count=0)
    assert len([node for node in nodes.findall("node") if node.get("x") == "25.000"
                and node.get("y") == "15.000"]) == 1
    assert any(node.get("type") == "priority" for node in nodes.findall("node"))
    junction = next(node for node in nodes.findall("node")
                    if node.get("x") == "25.000" and node.get("y") == "15.000")
    assert junction.get("type") == "traffic_light"
    assert sum(edge.get("shape") is not None for edge in edges.findall("edge")) == 4
    assert connections


def test_automatic_connections_cover_all_lane_groups_for_each_turn():
    incoming = {"id": "in", "from": (-10, 0), "to": (0, 0), "lanes": 2,
                "physical": ((-10, 0), (0, 0)), "shape": [(-10, 0), (0, 0)]}
    outgoing = [
        {"id": "straight", "from": (0, 0), "to": (10, 0), "lanes": 2,
         "physical": ((0, 0), (10, 0)), "shape": [(0, 0), (10, 0)]},
        {"id": "left", "from": (0, 0), "to": (0, 10), "lanes": 1,
         "physical": ((0, 0), (0, 10)), "shape": [(0, 0), (0, 10)]},
        {"id": "right", "from": (0, 0), "to": (0, -10), "lanes": 1,
         "physical": ((0, 0), (0, -10)), "shape": [(0, 0), (0, -10)]},
    ]
    connections = _lane_connections([incoming, *outgoing])
    turns = {(connection["to"], connection["fromLane"], connection["toLane"])
             for connection in connections}
    assert ("straight", 0, 0) in turns and ("straight", 1, 1) in turns
    assert ("left", 1, 0) in turns and ("left", 0, 0) not in turns
    assert ("right", 0, 0) in turns and ("right", 1, 0) not in turns


def test_manual_lane_turn_override_replaces_auto_choice_for_that_lane():
    incoming = {"id": "in", "from": (10, 0), "to": (0, 0), "lanes": 2,
                "physical": ((0, 0), (10, 0)), "shape": [(10, 0), (0, 0)]}
    straight = {"id": "straight", "from": (0, 0), "to": (-10, 0), "lanes": 2,
                "physical": ((-10, 0), (0, 0)), "shape": [(0, 0), (-10, 0)]}
    right = {"id": "right", "from": (0, 0), "to": (0, -10), "lanes": 1,
             "physical": ((0, -10), (0, 0)), "shape": [(0, 0), (0, -10)]}
    automatic = _lane_connections([incoming, straight, right])
    result = _apply_lane_connection_overrides(automatic, [incoming, straight, right], [{
        "kind": "lane_connection", "points": [[5, 0], [0, -5]], "fromLane": 0, "toLane": 0,
    }])
    lane_choices = [connection for connection in result
                    if connection["from"] == "in" and connection["fromLane"] == 0]
    assert lane_choices == [{"from": "in", "to": "right", "fromLane": 0, "toLane": 0}]


def test_manual_lane_turn_can_be_selected_away_from_junction():
    incoming = {"id": "in", "from": (100, 0), "to": (0, 0), "lanes": 2,
                "sidewalk_lanes": 1, "physical": ((0, 0), (100, 0)),
                "shape": [(100, 0), (0, 0)]}
    outgoing = {"id": "out", "from": (0, 0), "to": (0, 100), "lanes": 2,
                "sidewalk_lanes": 1, "physical": ((0, 0), (0, 100)),
                "shape": [(0, 0), (0, 100)]}
    result = _apply_lane_connection_overrides(_lane_connections([incoming, outgoing]),
                                              [incoming, outgoing], [{
        "kind": "lane_connection", "points": [[50, 0], [0, 50]],
        "fromLane": 0, "toLane": 0,
    }])
    assert result == [{"from": "in", "to": "out", "fromLane": 1, "toLane": 1}]


def test_invalid_manual_lane_connection_is_reported_in_slovak():
    with pytest.raises(ValueError, match="Spojenie pruhov sa nenašlo"):
        _apply_lane_connection_overrides([], [], [{
            "kind": "lane_connection", "points": [[0, 0], [100, 100]],
        }])


def test_explicit_crosswalk_is_exported_as_split_sumo_crossings():
    config = load_config()
    items = [
        {"kind": "road", "points": [[200, 200], [260, 200]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "crossing", "points": [[230, 194], [230, 206]],
         "axis": [1, 0], "halfWidth": 1.6},
    ]
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    try:
        root = ET.parse(workspace["net_file"]).getroot()
        crossings = ET.parse(os.path.join(workspace["directory"], "roads.con.xml")).getroot().findall("crossing")
        compiled_crossings = [edge for edge in root.findall("edge") if edge.get("function") == "crossing"
                              and set(edge.get("crossingEdges", "").split()).intersection(workspace["custom_edges"])]
        assert len(crossings) == 2 and all(len(crossing.get("edges", "").split()) == 2
                                           for crossing in crossings)
        assert len(compiled_crossings) == 2
        center = next(node for node in root.findall("junction")
                      if node.get("id") == crossings[0].get("node"))
        assert center.get("type") != "traffic_light"
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_multilane_crosswalk_spans_all_lanes_in_both_directions():
    config = load_config()
    items = [
        {"kind": "road", "points": [[200, 200], [300, 200]],
         "lanesForward": 4, "lanesReverse": 4, "sidewalkWidth": 2.5},
        {"kind": "crossing", "points": [[250, 184], [250, 216]],
         "axis": [1, 0], "halfWidth": 2.2},
    ]
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    try:
        root = ET.parse(workspace["net_file"]).getroot()
        graph_crossings = ET.parse(os.path.join(workspace["directory"], "roads.con.xml")).getroot().findall("crossing")
        crossings = [edge for edge in root.findall("edge")
                     if edge.get("function") == "crossing"
                     and set(edge.get("crossingEdges", "").split()).intersection(workspace["custom_edges"])]
        assert len(graph_crossings) == 2 and len(crossings) == 2
        assert all(len(crossing.get("edges", "").split()) == 2 for crossing in graph_crossings)
        for crossing in crossings:
            lane = crossing.find("lane")
            points = [tuple(map(float, point.split(","))) for point in lane.get("shape").split()]
            length = math.dist(points[0], points[-1])
            # Four lanes in each direction plus sidewalks on either side.
            assert length >= 25.0
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_signal_icons_around_one_junction_do_not_create_extra_lights():
    items = [
        {"kind": "road", "points": [[-40, 0], [40, 0]], "lanes": 1},
        {"kind": "road", "points": [[0, -40], [0, 40]], "lanes": 1},
        {"kind": "intersection", "point": [0, 0]},
        *[{'kind': 'signal', 'point': point}
          for point in [[-8, -4], [8, 4], [-4, 8], [4, -8]]],
    ]
    segments = _editor_segments(items)
    nodes, _, _, _, _, _ = _build_graph({}, segments, items, base_count=0)
    lights = [node for node in nodes.findall("node") if node.get("type") == "traffic_light"]
    assert len(lights) == 1
    assert (lights[0].get("x"), lights[0].get("y")) == ("0.000", "0.000")


def test_auto_intersection_compiles_to_one_additional_traffic_light():
    config = load_config()
    items = [
        {"kind": "road", "points": [[-40, 0], [40, 0]], "lanes": 1},
        {"kind": "road", "points": [[0, -40], [0, 40]], "lanes": 1},
        {"kind": "intersection", "point": [0, 0]},
        *[{'kind': 'signal', 'point': point}
          for point in [[-8, -4], [8, 4], [-4, 8], [4, -8]]],
    ]
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    try:
        from sim.sumo_api import sumolib

        network = sumolib.net.readNet(workspace["net_file"])
        assert len(network.getTrafficLights()) == 2  # the base signal plus this junction
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_every_edited_at_grade_intersection_gets_vehicle_and_pedestrian_signals():
    from sim.intersection import Intersection
    from sim.sumo_api import sumolib
    from web.geometry import network_geometry

    items = [
        {"kind": "road", "points": [[-100, 0], [100, 0]], "lanesForward": 1, "lanesReverse": 1},
        {"kind": "road", "points": [[0, -80], [0, 80]], "lanesForward": 1, "lanesReverse": 1},
        {"kind": "road", "points": [[50, -50], [50, 50]], "lanesForward": 1, "lanesReverse": 1},
    ]
    config = load_config()
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    runner = None
    try:
        network = sumolib.net.readNet(workspace["net_file"], withInternal=True)
        tls = network.getTrafficLights()
        assert {light.getID() for light in tls} == {workspace["tls_id"]}
        assert len(tls) == 1  # only the imported main light is signalized by default
        root = ET.parse(workspace["net_file"]).getroot()
        programs = {logic.get("id"): [phase.get("state", "") for phase in logic.findall("phase")]
                    for logic in root.findall("tlLogic")}
        assert all(any("y" in state for state in programs[light.getID()]) for light in tls)
        assert all(any("G" in state for state in programs[light.getID()]) for light in tls)
        geometry = network_geometry(Intersection(workspace["net_file"], workspace["tls_id"]))
        generated_ids = {light.getID() for light in tls}
        assert {signal["tls"] for signal in geometry["signals"]} == generated_ids
        assert {signal["tls"] for signal in geometry["ped_signals"]} <= generated_ids

        from web.server import Runner

        runtime = copy.deepcopy(config)
        runtime["network"]["net_file"] = workspace["net_file"]
        runtime["network"]["additional"] = [path("network/vtypes.add.xml"), workspace["detectors"]]
        runtime["network"]["tls_id"] = workspace["tls_id"]
        runner = Runner(runtime, workspace)
        runner.start()
        runner.advance(1)
        assert set(runner.frame()["tls_states"]) == generated_ids
    finally:
        if runner is not None:
            runner.stop()
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_road_endpoint_snapped_to_existing_road_remains_connected_after_netconvert():
    from sim.sumo_api import sumolib

    workspace = build_editor_network([{
        "kind": "road", "points": [[400, 250], [400, 350]],
        "lanesForward": 1, "lanesReverse": 1,
    }], path(load_config()["network"]["net_file"]))
    try:
        network = sumolib.net.readNet(workspace["net_file"], withInternal=True)
        junction = next(node for node in network.getNodes()
                        if tuple(round(value, 2) for value in node.getCoord()) == (400.0, 250.0))
        assert junction.getType() == "priority"
        incoming_base = [edge for edge in network.getEdges()
                         if edge.getToNode() == junction and edge.getID() not in workspace["custom_edges"]]
        outgoing_custom = [edge for edge in network.getEdges()
                           if edge.getFromNode() == junction and edge.getID() in workspace["custom_edges"]]
        assert incoming_base and outgoing_custom
        assert any(network.getShortestPath(source, target)[0]
                   for source in incoming_base for target in outgoing_custom)
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


@pytest.mark.parametrize("sidewalk_width", [0, 1.5, 4])
def test_compiled_editor_sidewalk_width(sidewalk_width):
    config = load_config()
    workspace = build_editor_network([{
        "kind": "road", "points": [[200, 200], [260, 200]], "lanes": 1,
        "lanesForward": 1, "lanesReverse": 0, "sidewalkWidth": sidewalk_width,
    }], path(config["network"]["net_file"]))
    try:
        root = ET.parse(workspace["net_file"]).getroot()
        custom = [edge for edge in root.findall("edge") if edge.get("id") in workspace["custom_edges"]]
        pedestrian = [lane for edge in custom for lane in edge.findall("lane")
                      if "pedestrian" in (lane.get("allow") or "")]
        assert len(custom) == 1
        assert len(pedestrian) == (0 if sidewalk_width == 0 else 1)
        if pedestrian:
            assert float(pedestrian[0].get("width")) == sidewalk_width
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


@pytest.mark.parametrize("controller", ["fixed", "actuated", "adaptive"])
def test_drawn_road_is_built_and_used_by_traffic(controller):
    config = copy.deepcopy(load_config())
    items = [{"kind": "road", "points": [[300, 250], [450, 400]], "lanes": 2}]
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    sim = None
    try:
        assert workspace["custom_edges"]
        config["network"]["net_file"] = workspace["net_file"]
        config["network"]["additional"] = [path("network/vtypes.add.xml"), workspace["detectors"]]
        config["network"]["tls_id"] = workspace["tls_id"]

        sim = Simulation(config, controller, level=2.0, seed=5, warmup=0,
                         duration=100, step_length=0.5)
        sim.start()
        from sim.sumo_api import traci

        street_turns = [
            probability
            for arm in sim.demand.arms
            for movement, probability in zip(arm["moves"], arm["p_move"])
            if set(movement.edges).intersection(workspace["custom_edges"])
        ]
        assert street_turns and sum(street_turns) > 0, "the added street has no traffic demand"

        for arm in sim.demand.arms:
            for movement in arm["moves"]:
                if not movement.id.startswith("editor_"):
                    assert tuple(traci.route.getEdges(movement.id)) == tuple(movement.edges)
        custom_routes = [move for arm in sim.demand.arms for move in arm["moves"]
                         if set(move.edges).intersection(workspace["custom_edges"])]
        assert custom_routes
        pedestrian_routes = [route for route in sim.demand.ped_routes.values()
                             if set(route[2]).intersection(workspace["custom_edges"])]
        assert pedestrian_routes
        assert sim.demand.network_ped_routes
        assert any(set(edges).intersection(workspace["custom_edges"])
                   for _origin, (_position, destinations) in sim.demand.network_ped_routes.items()
                   for _dest, edges, _pos in destinations)

        for _ in range(150):
            sim.step()
        vehicle_roads = {data[tc.VAR_ROAD_ID] for data in sim.veh.values()}
        assert vehicle_roads.intersection(workspace["custom_edges"])
    finally:
        if sim is not None:
            sim.close()
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_simulation_controls_each_user_signal_and_reports_its_queues(tmp_path):
    from roads.input import create_editor
    from roads.sumo_export import export_network

    config = copy.deepcopy(load_config())
    editor = create_editor(path(config["network"]["net_file"]), [
        {"kind": "road", "points": [[420, 250], [480, 250]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "road", "points": [[450, 220], [450, 280]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
    ])
    added_junction = min(editor.network.nodes.values(),
                         key=lambda node: (node.x - 450) ** 2 + (node.y - 250) ** 2)
    editor.network.set_node_type(added_junction.id, "traffic_light")
    workspace = export_network(editor.network, tmp_path)
    config["network"]["net_file"] = workspace["net"]
    config["network"]["tls_id"] = "base-node-C"
    config["network"]["additional"] = [path("network/vtypes.add.xml")]
    from web.server import Runner

    runner = Runner(config, workspace)
    runner.seed = 17
    try:
        runner.start()
        assert set(runner.sim.controllers) == {"base-node-C", added_junction.id}
        runner.advance(1)
        frame = runner.frame()
        assert set(frame["junction_metrics"]) == {"base-node-C", added_junction.id}
        assert all(controller.state is not None
                   for controller in runner.sim.controllers.values())
    finally:
        runner.stop()
