"""Graph-native editor roads must compile to SUMO and carry traffic."""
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
from web.editor_network import build_editor_network  # noqa: E402


def test_slip_lane_export_is_one_way_and_reports_merge_coordinates():
    item = {"kind": "road", "points": [[300, 240], [340, 250]],
            "bezier": [[300, 240], [312, 240], [328, 250], [340, 250]],
            "lanesForward": 1, "lanesReverse": 0, "sidewalkWidth": 0,
            "slipLane": True}
    workspace = build_editor_network([item], path(load_config()["network"]["net_file"]))
    try:
        assert len(workspace["slip_lane_nodes"]) == 2
        coordinates = sorted(workspace["slip_lane_nodes"])
        assert coordinates[0] == pytest.approx((300, 240))
        assert coordinates[1] == pytest.approx((340, 250))
        root = ET.parse(workspace["net_file"]).getroot()
        custom = [edge for edge in root.findall("edge") if edge.get("id") in workspace["custom_edges"]]
        assert sum(len(edge.findall("lane")) for edge in custom) == 1
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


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


def test_angled_tee_junction_gets_crosswalks_outside_the_junction():
    workspace = build_editor_network([{
        "kind": "road", "points": [[260, 250], [360, 250]],
        "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5,
    }, {
        "kind": "road", "points": [[280, 220], [340, 250]],
        "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5,
    }, {"kind": "signal", "point": [340, 250]}],
        path(load_config()["network"]["net_file"]))
    try:
        from roads.model import Network
        from sim.sumo_api import sumolib

        graph = Network.from_dict(workspace["graph"])
        junction = min((node for node in graph.nodes.values() if len(node.segment_ids) == 3),
                       key=lambda node: (node.x - 340) ** 2 + (node.y - 250) ** 2)
        assert junction.point == pytest.approx((340, 250))
        compiled = sumolib.net.readNet(workspace["net_file"], withInternal=True)
        sumo_junction = compiled.getNode(junction.id)
        incoming = [edge for edge in sumo_junction.getIncoming()
                    if edge.getID() in workspace["custom_edges"]]
        outgoing = [edge for edge in sumo_junction.getOutgoing()
                    if edge.getID() in workspace["custom_edges"]]
        assert any(compiled.getShortestPath(source, target)[0]
                   for source in incoming for target in outgoing)

        root = ET.parse(workspace["net_file"]).getroot()
        graph_crossings = [crossing for crossing in ET.parse(
            os.path.join(workspace["directory"], "roads.con.xml")).getroot().findall("crossing")
                           if crossing.get("node") == junction.id]
        crossings = [edge for edge in root.findall("edge")
                     if edge.get("function") == "crossing"
                     and set(edge.get("crossingEdges", "").split()).intersection(workspace["custom_edges"])]
        assert len(graph_crossings) >= 3
        assert crossings
        for crossing in crossings:
            lane = crossing.find("lane")
            coords = [tuple(map(float, point.split(",")[:2]))
                      for point in lane.get("shape", "").split()]
            midpoint = ((coords[0][0] + coords[-1][0]) / 2,
                        (coords[0][1] + coords[-1][1]) / 2)
            assert math.dist(midpoint, junction.point) > 5
        custom = [edge for edge in root.findall("edge")
                  if edge.get("id") in workspace["custom_edges"]]
        assert custom and all(edge.findall("lane") for edge in custom)
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_static_map_drops_sumo_dead_end_wedges_and_keeps_real_junction(tmp_path):
    from roads.model import Network, RoadType
    from roads.sumo_export import export_network
    from sim.intersection import Intersection
    from sim.sumo_api import sumolib
    from web.geometry import network_geometry

    graph = Network()
    road = RoadType.standard(2, "both", sidewalk_width=2.5)
    graph.road_types[road.id] = road
    center = graph.add_node((0, 0), node_id="signalized-tee")
    for index, point in enumerate(((-100, -45), (100, 45), (0, 100))):
        end = graph.add_node(point, node_id=f"dead-end-{index}")
        tangent = (point[0] / 3, point[1] / 3)
        graph.add_segment(center.id, end.id, tangent, tangent, road.id)
    graph.set_node_type(center.id, "traffic_light")
    workspace = export_network(graph, tmp_path)
    compiled = sumolib.net.readNet(workspace["net"], withInternal=True)
    terminal_ids = {node.getID() for node in compiled.getNodes()
                    if node.getID().startswith("dead-end-")}
    assert terminal_ids
    assert all(compiled.getNode(node_id).getType() == "dead_end" for node_id in terminal_ids)

    geometry = network_geometry(Intersection(workspace["net"], center.id))
    junction_ids = {item["id"] for item in geometry["junctions"]}
    assert center.id in junction_ids
    assert not terminal_ids.intersection(junction_ids)
    assert any(lane["round_start"] or lane["round_end"] for lane in geometry["lanes"]
               if lane["kind"] in ("road", "sidewalk"))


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
        crossings = [crossing for crossing in ET.parse(
            os.path.join(workspace["directory"], "roads.con.xml")).getroot().findall("crossing")
                     if set(crossing.get("edges", "").split()).intersection(workspace["custom_edges"])]
        compiled_crossings = [edge for edge in root.findall("edge") if edge.get("function") == "crossing"
                              and set(edge.get("crossingEdges", "").split()).intersection(workspace["custom_edges"])]
        assert len(crossings) == 2 and all(len(crossing.get("edges", "").split()) == 2
                                           for crossing in crossings)
        assert all(float(crossing.get("width")) == pytest.approx(3.0) for crossing in crossings)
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
        graph_crossings = [crossing for crossing in ET.parse(
            os.path.join(workspace["directory"], "roads.con.xml")).getroot().findall("crossing")
                           if set(crossing.get("edges", "").split()).intersection(workspace["custom_edges"])]
        crossings = [edge for edge in root.findall("edge")
                     if edge.get("function") == "crossing"
                     and set(edge.get("crossingEdges", "").split()).intersection(workspace["custom_edges"])]
        assert len(graph_crossings) >= 2 and len(crossings) >= 2
        assert all(len(crossing.get("edges", "").split()) == 2 for crossing in graph_crossings)
        for crossing in crossings:
            lane = crossing.find("lane")
            points = [tuple(map(float, point.split(","))) for point in lane.get("shape").split()]
            length = math.dist(points[0], points[-1])
            # Four lanes in each direction plus sidewalks on either side.
            assert length >= 25.0
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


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


def test_edited_intersections_stay_unsignalized_until_a_user_sets_a_signal():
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
        generated_ids = set(workspace["tls_ids"])
        assert {light.getID() for light in tls} == generated_ids
        assert len(tls) == len(generated_ids) == 1
        root = ET.parse(workspace["net_file"]).getroot()
        programs = {logic.get("id"): [phase.get("state", "") for phase in logic.findall("phase")]
                    for logic in root.findall("tlLogic")}
        assert all(any("y" in state for state in programs[light.getID()]) for light in tls)
        assert all(any("G" in state for state in programs[light.getID()]) for light in tls)
        geometry = network_geometry(Intersection(workspace["net_file"], workspace["tls_id"]))
        assert {signal["tls"] for signal in geometry["signals"]} == generated_ids
        assert {signal["tls"] for signal in geometry["ped_signals"]} <= generated_ids
        assert any(lane["kind"] == "sidewalk" for lane in geometry["lanes"])
        assert any(lane["kind"] == "walkingarea" for lane in geometry["lanes"])
        assert all(lane["width"] <= 3.0 for lane in geometry["lanes"]
                   if lane["kind"] == "crossing")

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


def test_editor_geometry_exports_sidewalk_halos_at_base_road_joins():
    from roads.input import create_editor
    from roads.model import Network, RoadType
    from sim.simulation import Intersection
    from web.geometry import network_geometry

    base = path(load_config()["network"]["net_file"])
    editor = create_editor(base)
    editor.set_road_type(RoadType.from_lane_counts(2, 2, sidewalk_width=2.5))
    shared = (414.8350775476612, 375.1649224523389)
    for start, end in (((540, 250), shared), (shared, (300, 450))):
        assert not editor.click(start)["committed"]
        assert editor.click(end)["committed"]

    workspace = build_editor_network([], base, graph=editor.network.to_dict())
    try:
        graph = Network.from_dict(workspace["graph"])
        data = network_geometry(Intersection(workspace["net_file"], workspace["tls_id"]),
                                editor_graph=workspace["graph"])
        patches = {item["nodeId"]: item for item in data["graph_junctions"]}
        for expected in ((540, 250), (300, 450)):
            node = next(node for node in graph.nodes.values()
                        if math.dist(node.point, expected) < 1.0)
            patch = patches[node.id]
            assert len(patch["surface"]) >= 3
            assert len(patch["sidewalk_surface"]) >= 3
        shared_node = next(node for node in graph.nodes.values()
                           if math.dist(node.point, shared) < 1.0)
        assert shared_node.id in patches
        assert patches[shared_node.id]["sidewalk_surface"]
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


def test_sidewalks_and_forward_backward_lanes_are_on_the_correct_sides(tmp_path):
    from roads.model import Network, RoadType
    from roads.sumo_export import export_network
    from sim.sumo_api import sumolib

    graph = Network()
    road = RoadType.from_lane_counts(2, 2, sidewalk_width=2.5)
    graph.road_types[road.id] = road
    start, end = graph.add_node((-50, 0)), graph.add_node((50, 0))
    graph.add_segment(start.id, end.id, (33, 0), (33, 0), road.id)
    output = export_network(graph, tmp_path)
    compiled = sumolib.net.readNet(output["net"])
    for edge_id in output["custom_edges"]:
        edge = compiled.getEdge(edge_id)
        lanes = edge.getLanes()
        pedestrian = [lane for lane in lanes if lane.allows("pedestrian")]
        vehicles = [lane for lane in lanes if lane.allows("passenger")]
        assert len(pedestrian) == 1
        sidewalk_y = pedestrian[0].getShape()[len(pedestrian[0].getShape()) // 2][1]
        vehicle_y = [lane.getShape()[len(lane.getShape()) // 2][1] for lane in vehicles]
        assert abs(sidewalk_y) > max(abs(value) for value in vehicle_y)
        if edge_id.endswith("_f"):
            assert all(value < 0 for value in vehicle_y)
        else:
            assert all(value > 0 for value in vehicle_y)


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
        from roads.constants import EDITOR_EDGE_PREFIX

        assert all(edge_id.startswith(EDITOR_EDGE_PREFIX) for edge_id in workspace["custom_edges"])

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

        # A newly signalized side junction may wait for its first fixed cycle.
        for _ in range(300):
            sim.step()
        vehicle_roads = {data[tc.VAR_ROAD_ID] for data in sim.veh.values()}
        assert vehicle_roads.intersection(workspace["custom_edges"])
    finally:
        if sim is not None:
            sim.close()
        shutil.rmtree(workspace["directory"], ignore_errors=True)


def test_controlled_trips_get_random_destinations_on_editor_side_streets():
    config = copy.deepcopy(load_config())
    workspace = build_editor_network([{
        "kind": "road", "points": [[540, 250], [540, 340]],
        "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5,
    }], path(config["network"]["net_file"]))
    config["network"]["net_file"] = workspace["net_file"]
    config["network"]["additional"] = [path("network/vtypes.add.xml"), workspace["detectors"]]
    config["network"]["tls_id"] = workspace["tls_id"]
    sim = Simulation(config, "fixed", level=2.0, seed=23, warmup=0,
                     duration=150, step_length=0.5)
    try:
        sim.start()
        from sim.sumo_api import traci

        random_route_ids = [route_id for route_ids in sim.demand.route_variants.values()
                            for route_id in route_ids if "-random-" in route_id]
        assert random_route_ids, "controlled trips never get destinations on editor roads"
        assert any(set(traci.route.getEdges(route_id)).intersection(workspace["custom_edges"])
                   for route_id in random_route_ids)
        visited_custom = set()
        for _ in range(300):
            sim.step()
            visited_custom.update(vehicle_id for vehicle_id in traci.vehicle.getIDList()
                                  if traci.vehicle.getRoadID(vehicle_id) in workspace["custom_edges"])
        assert visited_custom, "no generated vehicle visited a side street during the run"
    finally:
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
        assert set(runner.sim.controllers) == set(workspace["tls_ids"])
        runner.advance(1)
        frame = runner.frame()
        assert frame["seed"] == 17
        assert isinstance(frame["series"], list)
        assert set(frame["junction_metrics"]) == set(workspace["tls_ids"])
        assert all(controller.state is not None
                   for controller in runner.sim.controllers.values())
    finally:
        runner.stop()


def test_manual_signal_plan_uses_editor_green_durations_in_live_simulation(tmp_path):
    from roads.input import create_editor
    from roads.model import SignalPlan
    from roads.sumo_export import export_network
    from web.server import Runner

    config = copy.deepcopy(load_config())
    editor = create_editor(path(config["network"]["net_file"]), [
        {"kind": "road", "points": [[420, 250], [480, 250]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "road", "points": [[450, 220], [450, 280]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
    ])
    junction = min(editor.network.nodes.values(),
                   key=lambda node: (node.x - 450) ** 2 + (node.y - 250) ** 2)
    editor.network.set_node_type(junction.id, "traffic_light")
    connections = editor.network.connections_for_node(junction.id)
    assert len(connections) >= 2
    planned = connections[:2]
    editor.network.nodes[junction.id].signal_plan = SignalPlan(
        [[f"{planned[0].in_lane}>{planned[0].out_lane}"],
         [f"{planned[1].in_lane}>{planned[1].out_lane}"]], [9, 13])

    workspace = export_network(editor.network, tmp_path)
    config["network"]["net_file"] = workspace["net"]
    config["network"]["tls_id"] = junction.id
    config["network"]["additional"] = [path("network/vtypes.add.xml")]
    runner = Runner(config, workspace)
    runner.controller = "manual"
    try:
        runner.start()
        controller = runner.sim.controllers[junction.id]
        plan = controller.info()["plan"]
        assert plan["source"] == "map"
        assert 9 in plan["green"] and 13 in plan["green"]
        initial = controller.cur
        # A completed phase change includes yellow, all-red and any required
        # pedestrian clearance. Test the change, not one wall-clock snapshot.
        for _ in range(180):
            runner.advance(1)
            if controller.cur != initial:
                break
        assert controller.switches > 0
        assert controller.cur != initial
    finally:
        runner.stop()
