"""Intersection controls belong to the editable road graph."""
import math

import pytest

from roads.model import Connection, Lane, Network, RoadType, SignalPlan
from roads.input import migrate_legacy_map
from roads.sumo_export import export_network


def four_way_graph():
    network = Network()
    road = RoadType.from_lane_counts(1, 1, sidewalk_width=2.5)
    network.road_types[road.id] = road
    center = network.add_node((0, 0), node_id="center")
    for node_id, point in (("west", (-50, 0)), ("east", (50, 0)),
                           ("south", (0, -50)), ("north", (0, 50))):
        node = network.add_node(point, node_id=node_id)
        start, end = (node, center) if point[0] < 0 or point[1] < 0 else (center, node)
        delta = ((end.x - start.x) / 3, (end.y - start.y) / 3)
        network.add_segment(start.id, end.id, delta, delta, road.id)
    return network, center


def test_node_controls_default_to_priority_and_autogenerate_lane_connections():
    network, center = four_way_graph()
    assert center.type == "priority"
    connections = network.connections_for_node(center.id)
    assert connections
    assert {connection.turn for connection in connections} >= {"left", "straight", "right"}
    assert all(connection.in_lane != connection.out_lane for connection in connections)


def test_junction_render_data_exposes_active_and_available_turns_for_lane_arrows():
    from roads.editor import Editor
    from roads.render import junction_items

    network, center = four_way_graph()
    editor = Editor(network)
    available = network.auto_connections(center.id)
    active = available[:1]
    network.set_node_connections(center.id, active)
    junction = next(item for item in junction_items(editor) if item["nodeId"] == center.id)
    assert junction["manualConnections"] is True
    assert junction["connections"] == [connection.to_dict() for connection in active]
    assert junction["automaticConnections"] == [connection.to_dict() for connection in available]


def test_manual_connections_override_auto_generated_connections():
    network, center = four_way_graph()
    override = Connection("s1:forward-0", "s2:backward-0", "right")
    network.set_node_connections(center.id, [override])
    assert network.connections_for_node(center.id) == [override]
    network.set_node_connections(center.id, None)
    assert network.connections_for_node(center.id) != [override]


def test_manual_lane_choices_survive_graph_extension_and_v4_migration():
    network, center = four_way_graph()
    automatic_before = network.auto_connections(center.id)
    blocked = automatic_before[-1]
    allowed = automatic_before[:-1]
    network.set_node_connections(center.id, allowed)

    old_graph = network.to_dict()
    old_graph["version"] = 4
    for node in old_graph["nodes"]:
        node.pop("manual_connection_keys", None)
    migrated = Network.from_dict(old_graph)
    new_end = migrated.add_node((0, 100), node_id="new-arm")
    migrated.add_segment(center.id, new_end.id, (0, 100 / 3), (0, 100 / 3),
                         next(iter(migrated.road_types)))

    active = migrated.connections_for_node(center.id)
    automatic_after = migrated.auto_connections(center.id)
    new_connections = set(automatic_after) - set(automatic_before)
    assert new_connections
    assert blocked not in active
    assert set(allowed).issubset(active)
    assert new_connections.issubset(set(active))

    round_trip = Network.from_dict(migrated.to_dict())
    assert set(round_trip.connections_for_node(center.id)) == set(active)


def test_crosswalk_flags_and_signal_plan_round_trip_in_json_v5():
    network, center = four_way_graph()
    segment = next(iter(network.segments.values()))
    network.set_crosswalk(segment.id, at_start=True)
    network.set_node_type(center.id, "traffic_light")
    center.signal_plan = SignalPlan([["s1:forward-0>s2:backward-0"]], [24])
    saved = network.to_dict()
    assert saved["version"] == 5
    loaded = Network.from_dict(saved)
    assert loaded.nodes[center.id].type == "traffic_light"
    assert loaded.nodes[center.id].signal_plan.durations == [24]
    assert loaded.segments[segment.id].crosswalk_start


def test_v3_false_crosswalk_flags_migrate_to_junction_defaults():
    network, _ = four_way_graph()
    old = network.to_dict()
    old["version"] = 3
    loaded = Network.from_dict(old)
    assert all(segment.crosswalk_start is None and segment.crosswalk_end is None
               for segment in loaded.segments.values())


def test_base_map_import_keeps_signal_junction_crosswalk_defaults(monkeypatch):
    from roads.input import create_editor
    from roads.render import crosswalk_items
    from roads.sumo_import import BaseSegment

    center = (0.0, 0.0)
    arms = [(-50.0, 0.0), (50.0, 0.0), (0.0, -50.0), (0.0, 50.0)]
    nodes = {center: ("center", "traffic_light", 0.0)}
    nodes.update({point: (f"arm-{index}", "priority", 0.0)
                  for index, point in enumerate(arms)})
    segments = [BaseSegment(center, point, 1, 1) for point in arms]
    monkeypatch.setattr("roads.sumo_import.read_base_map", lambda _path: (nodes, segments))

    editor = create_editor("synthetic.net.xml")
    assert len(crosswalk_items(editor)) == 4
    assert all(segment.crosswalk_start is None and segment.crosswalk_end is None
               for segment in editor.network.segments.values())


def test_crosswalk_placement_splits_graph_and_undoes_redoes_as_one_action():
    from roads.editor import Editor
    from roads.render import crosswalk_items

    network = Network()
    road = RoadType.from_lane_counts(2, 2, sidewalk_width=2.5)
    network.road_types[road.id] = road
    start = network.add_node((0, 0), node_id="crosswalk-start")
    end = network.add_node((100, 0), node_id="crosswalk-end")
    segment = network.add_segment(start.id, end.id, (100 / 3, 0), (100 / 3, 0), road.id)
    editor = Editor(network)

    result = editor.toggle_crosswalk_at(segment.id, (48, 1))
    assert result["enabled"] is True
    assert len(network.segments) == 2
    crossing_node = network.nodes[result["node_id"]]
    assert len(crossing_node.segment_ids) == 2
    assert len(crosswalk_items(editor)) == 2
    assert all((candidate.crosswalk_start if candidate.start_node == result["node_id"]
                else candidate.crosswalk_end) is True
               for candidate in network.segments.values()
               if result["node_id"] in (candidate.start_node, candidate.end_node))

    assert editor.undo()
    assert len(network.segments) == 1
    assert all(value is None for candidate in network.segments.values()
               for value in (candidate.crosswalk_start, candidate.crosswalk_end))
    assert editor.redo()
    assert len(network.segments) == 2 and len(crosswalk_items(editor)) == 2


def test_crosswalk_can_override_automatic_signalized_junction_marking():
    from roads.editor import Editor
    from roads.render import crosswalk_items

    network, center = four_way_graph()
    network.set_node_type(center.id, "traffic_light")
    editor = Editor(network)
    assert len(crosswalk_items(editor)) == 4
    segment = next(item for item in network.segments.values()
                   if center.id in (item.start_node, item.end_node))
    result = editor.toggle_crosswalk_at(segment.id, center.point)
    assert result["enabled"] is False
    assert len(crosswalk_items(editor)) == 3
    assert editor.undo()
    assert len(crosswalk_items(editor)) == 4


def test_old_graph_json_migrates_with_default_node_and_segment_properties():
    network, _ = four_way_graph()
    old = network.to_dict()
    old.pop("format")
    old.pop("version")
    for node in old["nodes"]:
        for key in ("type", "connections", "manual_connections", "signal_plan"):
            node.pop(key, None)
    for segment in old["segments"]:
        segment.pop("crosswalk_start", None)
        segment.pop("crosswalk_end", None)
    loaded = Network.from_dict(old)
    assert all(node.type == "priority" and not node.manual_connections for node in loaded.nodes.values())
    assert all(not segment.crosswalk_start and not segment.crosswalk_end
               for segment in loaded.segments.values())


def test_v2_lane_positions_migrate_to_right_hand_direction_layout():
    network, _ = four_way_graph()
    old = network.to_dict()
    old["version"] = 2
    road = old["road_types"][0]
    # Version 2 layout for a 1+1 road: forward north, backward south.
    for lane in road["lanes"]:
        lane["offset"] = 1.6 if lane["direction"] == "forward" else -1.6
    migrated = Network.from_dict(old)
    lanes = migrated.road_types[road["id"]].lanes
    assert next(lane for lane in lanes if lane.direction == "forward").offset == -1.6
    assert next(lane for lane in lanes if lane.direction == "backward").offset == 1.6


def test_current_items_json_migrates_roads_crossings_signals_and_lane_links():
    legacy = {"format": "krizovatka-editor", "version": 2, "items": [
        {"kind": "road", "points": [[0, 0], [100, 0]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "road", "points": [[50, -50], [50, 50]],
         "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "crossing", "points": [[50, -8], [50, 8]], "axis": [1, 0]},
        {"kind": "signal", "point": [52, 1]},
        {"kind": "ped_signal", "point": [49, 3]},
        {"kind": "lane_connection", "points": [[50, -2], [50, 2]]},
    ]}
    network = migrate_legacy_map(legacy)
    center = min(network.nodes.values(), key=lambda node: (node.x - 50) ** 2 + node.y ** 2)
    assert center.type == "traffic_light"
    assert "pedestrian_signal" in center.flags
    assert any(segment.crosswalk_start or segment.crosswalk_end
               for segment in network.segments.values())
    assert center.manual_connections and center.connections
    assert all(segment_id in network.segments for segment_id in center.segment_ids)


def test_server_editor_import_migrates_old_canvas_controls_into_graph():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    items = [
        {"kind": "road", "points": [[0, 0], [100, 0]], "lanesForward": 1,
         "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "road", "points": [[50, -50], [50, 50]], "lanesForward": 1,
         "lanesReverse": 1, "sidewalkWidth": 2.5},
        {"kind": "crossing", "points": [[50, -8], [50, 8]], "axis": [1, 0]},
        {"kind": "signal", "point": [50, 0]},
        {"kind": "ped_signal", "point": [50, 0]},
    ]
    result = dispatch_editor(Editor(), {"type": "import", "items": items})
    graph = Network.from_dict(result["network"])
    center = min(graph.nodes.values(), key=lambda node: math.dist(node.point, (50, 0)))
    assert center.type == "traffic_light"
    assert "pedestrian_signal" in center.flags
    assert len(result["crossings"]) == 4
    assert all("crosswalkStart" in item and "crosswalkEnd" in item for item in result["items"])


def test_loading_saved_graph_also_migrates_older_canvas_control_markers():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    network, center = four_way_graph()
    result = dispatch_editor(Editor(), {"type": "load_graph", "network": network.to_dict(),
                                        "items": [{"kind": "signal", "point": list(center.point)}]})
    loaded = Network.from_dict(result["network"])
    assert loaded.nodes[center.id].type == "traffic_light"


def test_json_with_graph_and_legacy_items_migrates_controls_together():
    network, center = four_way_graph()
    migrated = migrate_legacy_map({"format": "krizovatka-editor", "version": 3,
                                   "network": network.to_dict(), "items": [
                                       {"kind": "signal", "point": list(center.point)},
                                   ]})
    assert migrated.nodes[center.id].type == "traffic_light"


def test_legacy_pedestrian_signal_marker_promotes_its_junction():
    migrated = migrate_legacy_map({"format": "krizovatka-editor", "version": 2,
                                   "items": [{"kind": "road", "points": [
                                       [-50, 0], [50, 0]], "lanesForward": 1,
                                       "lanesReverse": 1},
                                       {"kind": "road", "points": [
                                           [0, -50], [0, 50]], "lanesForward": 1,
                                        "lanesReverse": 1},
                                       {"kind": "ped_signal", "point": [0, 0]}]})
    node = min(migrated.nodes.values(), key=lambda item: math.dist(item.point, (0, 0)))
    assert node.type == "traffic_light" and "pedestrian_signal" in node.flags


def test_invalid_node_type_and_signal_plan_are_rejected():
    with pytest.raises(ValueError, match="typ križovatky"):
        Network.from_dict({"nodes": [{"id": "x", "x": 0, "y": 0, "type": "automatic"}]})
    with pytest.raises(ValueError, match="vlastnú dĺžku"):
        SignalPlan([["a"], ["b"]], [20])


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf"), -float("inf")])
def test_signal_plan_rejects_non_positive_or_non_finite_phase_durations(duration):
    with pytest.raises(ValueError, match="konečná a kladná"):
        SignalPlan([["connection"]], [duration])


@pytest.mark.parametrize("kwargs", [
    {"width": 0}, {"width": float("nan")},
    {"speed_limit": 0}, {"speed_limit": float("inf")},
    {"offset": float("nan")}, {"direction": "sideways"},
])
def test_lane_model_rejects_values_that_would_make_invalid_sumo_geometry(kwargs):
    values = {"id": "lane-0", "offset": 0.0, "width": 3.2,
              "direction": "forward", "speed_limit": 13.89}
    values.update(kwargs)
    with pytest.raises(ValueError):
        Lane(**values)


def test_network_rejects_non_finite_coordinates_before_export():
    network = Network()
    with pytest.raises(ValueError, match="konečné čísla"):
        network.add_node((float("nan"), 0))


def test_auto_turns_do_not_connect_regular_lanes_to_bicycle_only_lanes():
    network = Network()
    car = RoadType.from_lane_counts(1, 0)
    bicycle = RoadType.from_lane_counts(1, 0, forward_outer_kind="bicycle")
    network.road_types.update({car.id: car, bicycle.id: bicycle})
    center = network.add_node((0, 0), node_id="junction")
    west = network.add_node((-40, 0), node_id="west")
    north = network.add_node((0, 40), node_id="north")
    east = network.add_node((40, 0), node_id="east")
    south = network.add_node((0, -40), node_id="south")
    network.add_segment(west.id, center.id, (40 / 3, 0), (40 / 3, 0), car.id,
                        segment_id="in-car")
    network.add_segment(north.id, center.id, (0, -40 / 3), (0, -40 / 3), bicycle.id,
                        segment_id="in-bicycle")
    network.add_segment(center.id, east.id, (40 / 3, 0), (40 / 3, 0), car.id,
                        segment_id="out-car")
    network.add_segment(center.id, south.id, (0, -40 / 3), (0, -40 / 3), bicycle.id,
                        segment_id="out-bicycle")

    pairs = {(connection.in_lane, connection.out_lane)
             for connection in network.auto_connections(center.id)}
    assert ("in-car:forward-0", "out-car:forward-0") in pairs
    assert ("in-bicycle:forward-0", "out-bicycle:forward-0") in pairs
    assert all(not incoming.startswith("in-car:") or not outgoing.startswith("out-bicycle:")
               for incoming, outgoing in pairs)
    assert all(not incoming.startswith("in-bicycle:") or not outgoing.startswith("out-car:")
               for incoming, outgoing in pairs)


def test_sumo_export_uses_graph_connections_controls_and_crosswalks(tmp_path):
    from sim.sumo_api import sumolib

    network, center = four_way_graph()
    connections = network.auto_connections(center.id)
    network.set_node_type(center.id, "traffic_light")
    center.signal_plan = SignalPlan(
        [[f"{item.in_lane}>{item.out_lane}" for item in connections]], [18])
    segment = next(segment for segment in network.segments.values()
                   if segment.end_node == center.id)
    network.set_crosswalk(segment.id, at_start=False)
    output = export_network(network, tmp_path)
    compiled = sumolib.net.readNet(output["net"], withInternal=True,
                                   withPedestrianConnections=True)
    assert compiled.getTLS(center.id) is not None
    assert compiled.getNode(center.id).getType() == "traffic_light"
    assert any(edge.getFunction() == "crossing" for edge in compiled.getEdges(withInternal=True))
    assert sum(len(tls.getConnections()) for tls in compiled.getTrafficLights()) >= len(connections)


def test_custom_signal_plan_exports_yellow_and_all_red_clearance_between_green_phases(tmp_path):
    import xml.etree.ElementTree as ET
    from roads.sumo_export import write_plain_files

    network, center = four_way_graph()
    network.set_node_type(center.id, "traffic_light")
    connections = network.auto_connections(center.id)
    network.nodes[center.id].signal_plan = SignalPlan(
        [[f"{item.in_lane}>{item.out_lane}" for item in connections[:len(connections) // 2]],
         [f"{item.in_lane}>{item.out_lane}" for item in connections[len(connections) // 2:]]],
        [20, 25],
    )

    output = write_plain_files(network, tmp_path)
    program = ET.parse(output["tls"]).getroot().find("tlLogic")
    phases = program.findall("phase")
    states = [phase.get("state") for phase in phases]
    durations = [float(phase.get("duration")) for phase in phases]

    assert 20 in durations and 25 in durations
    assert any("y" in state for state in states)
    assert any(set(state) == {"r"} for state in states)
    assert all(len(state) == len(connections) for state in states)


def test_base_map_is_imported_into_graph_and_exported_without_geometry_rebuild(tmp_path):
    from roads.input import create_editor
    from sim.config import load_config, path
    from sim.sumo_api import sumolib

    editor = create_editor(path(load_config()["network"]["net_file"]), [{
        "kind": "road", "points": [[300, 250], [400, 350]],
        "lanesForward": 1, "lanesReverse": 1, "sidewalkWidth": 2.5,
    }])
    assert any(node.id == "base-node-C" and node.type == "traffic_light"
               for node in editor.network.nodes.values())
    base_center = editor.network.nodes["base-node-C"]
    base_crosswalks = [segment for segment_id in base_center.segment_ids
                       if ((segment := editor.network.segments[segment_id]).start_node == base_center.id
                           and segment.crosswalk_start)
                       or (segment.end_node == base_center.id and segment.crosswalk_end)]
    assert len(base_crosswalks) == 4
    output = export_network(editor.network, tmp_path)
    compiled = sumolib.net.readNet(output["net"], withInternal=True,
                                   withPedestrianConnections=True)
    assert output["custom_edges"]
    assert {light.getID() for light in compiled.getTrafficLights()} == {"base-node-C"}
    assert any(edge.getFunction() == "walkingarea"
               for edge in compiled.getEdges(withInternal=True))
    compiled_crossings = [edge for edge in compiled.getEdges(withInternal=True)
                          if edge.getFunction() == "crossing"]
    assert len(compiled_crossings) >= 5


def test_editor_created_three_arm_junction_stays_priority_until_user_adds_signal(tmp_path):
    from roads.editor import Editor
    from roads.input import dispatch_editor
    from sim.sumo_api import sumolib

    network = Network()
    road = RoadType.from_lane_counts(1, 1, sidewalk_width=0)
    network.road_types[road.id] = road
    center = network.add_node((0, 0), node_id="junction")
    for index, point in enumerate(((-60, 0), (30, 50), (30, -50))):
        end = network.add_node(point, node_id=f"end-{index}")
        delta = (point[0] / 3, point[1] / 3)
        network.add_segment(center.id, end.id, delta, delta, road.id)
    editor = Editor(network)
    assert center.type == "priority"
    output = export_network(network, tmp_path)
    compiled = sumolib.net.readNet(output["net"], withInternal=True)
    assert compiled.getTrafficLights() == []
    dispatch_editor(editor, {"type": "set_node_type", "node_id": center.id,
                             "node_type": "traffic_light"})
    assert center.type == "traffic_light"
    output = export_network(network, tmp_path / "signalized")
    compiled = sumolib.net.readNet(output["net"], withInternal=True)
    assert [light.getID() for light in compiled.getTrafficLights()] == [center.id]
    assert compiled.getNode(center.id).getType() == "traffic_light"


def test_editor_actions_update_junction_type_and_manual_lane_pair():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    network, center = four_way_graph()
    editor = Editor(network)
    choices = network.auto_connections(center.id)
    chosen = choices[0]
    result = dispatch_editor(editor, {"type": "connect_lanes", "node_id": center.id,
                                      "in_lane": chosen.in_lane, "out_lane": chosen.out_lane})
    assert result["changed"]
    assert editor.network.nodes[center.id].manual_connections
    assert chosen not in editor.network.connections_for_node(center.id)
    result = dispatch_editor(editor, {"type": "set_node_type", "node_id": center.id,
                                      "node_type": "traffic_light"})
    assert result["changed"]
    serialized = {node["id"]: node for node in result["network"]["nodes"]}
    assert serialized[center.id]["type"] == "traffic_light"
    assert editor.network.nodes[center.id].type == "traffic_light"
    assert dispatch_editor(editor, {"type": "undo"})["changed"]
    assert editor.network.nodes[center.id].type == "priority"
    assert dispatch_editor(editor, {"type": "redo"})["changed"]
    assert editor.network.nodes[center.id].type == "traffic_light"


def test_pedestrian_signal_tool_promotes_node_to_signalized_junction_and_is_undoable():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    network, center = four_way_graph()
    editor = Editor(network)
    result = dispatch_editor(editor, {"type": "toggle_ped_signal", "node_id": center.id})
    assert result["changed"] and result["enabled"]
    assert editor.network.nodes[center.id].type == "traffic_light"
    assert "pedestrian_signal" in editor.network.nodes[center.id].flags
    dispatch_editor(editor, {"type": "undo"})
    assert editor.network.nodes[center.id].type == "priority"
    assert "pedestrian_signal" not in editor.network.nodes[center.id].flags


def test_signal_plan_rejects_unknown_lane_pairs_before_overwriting_the_existing_plan():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    network, center = four_way_graph()
    editor = Editor(network)
    editor.network.set_node_type(center.id, "traffic_light")
    valid = editor.network.auto_connections(center.id)
    valid_key = f"{valid[0].in_lane}>{valid[0].out_lane}"
    good = dispatch_editor(editor, {"type": "set_signal_plan", "node_id": center.id,
                                    "phases": [[valid_key]], "durations": [20]})
    assert good["changed"]
    previous_plan = editor.network.nodes[center.id].signal_plan.to_dict()

    with pytest.raises(ValueError, match="neznáme spojenia"):
        dispatch_editor(editor, {"type": "set_signal_plan", "node_id": center.id,
                                 "phases": [["missing:in>missing:out"]], "durations": [20]})

    assert editor.network.nodes[center.id].signal_plan.to_dict() == previous_plan


def test_junction_preview_exposes_legal_lane_pairs_for_signal_phase_editor():
    from roads.editor import Editor
    from roads.render import junction_items

    network, center = four_way_graph()
    editor = Editor(network)
    view = next(item for item in junction_items(editor) if item["nodeId"] == center.id)
    actual = {(item["in_lane"], item["out_lane"]) for item in view["connections"]}
    expected = {(item.in_lane, item.out_lane) for item in network.auto_connections(center.id)}
    assert actual == expected
    assert view["lanes"]
    for lane in view["lanes"]:
        assert len(lane["path"]) >= 2
        assert math.dist(center.point, lane["path"][0]) < 8
        assert math.dist(center.point, lane["point"]) < 16
        length = sum(math.dist(start, end) for start, end in zip(lane["path"], lane["path"][1:]))
        assert length == pytest.approx(24)


def test_bridge_ramp_keeps_z_profile_in_sumo_plainxml(tmp_path):
    from roads.editor import Editor
    import xml.etree.ElementTree as ET

    editor = Editor()
    editor.click((0, 0), 0, start_elevation=0, structure="bridge")
    result = editor.click((100, 0), 5, start_elevation=0, structure="bridge")
    assert result["committed"]
    segment = next(iter(editor.network.segments.values()))
    assert segment.structure == "bridge"
    assert editor.network.nodes[segment.start_node].elevation == 0
    assert editor.network.nodes[segment.end_node].elevation == 5
    output = export_network(editor.network, tmp_path)
    root = ET.parse(output["edges"]).getroot()
    shape = root.find("edge").get("shape").split()
    assert float(shape[0].split(",")[2]) == 0
    assert float(shape[-1].split(",")[2]) == 5


def test_crossing_roads_at_different_elevations_remain_disconnected():
    from roads.editor import Editor

    editor = Editor()
    editor.click((-50, 0), 0)
    editor.click((50, 0), 0)
    editor.click((0, -50), 5, start_elevation=5)
    editor.click((0, 50), 5, start_elevation=5, structure="bridge")
    assert len(editor.network.nodes) == 4
    assert len(editor.network.segments) == 2
    assert not any(len(node.segment_ids) > 1 for node in editor.network.nodes.values())


def test_elevation_tool_rejects_an_impossible_ramp_without_mutating_the_graph():
    from roads.editor import Editor

    editor = Editor()
    editor.click((0, 0), 0)
    editor.click((50, 0), 0)
    end = next(node for node in editor.network.nodes.values() if node.x == 50)
    before = editor.network.to_dict()
    with pytest.raises(ValueError, match="Maximálny sklon"):
        editor.set_node_elevation(end.id, 20)
    assert editor.network.to_dict() == before


def test_editor_flattens_saved_bridge_nodes_and_reconnects_them():
    from roads.input import flatten_network

    network = Network()
    road = RoadType.from_lane_counts(1, 1, sidewalk_width=0)
    network.road_types[road.id] = road
    left = network.add_node((-50, 0), 0, node_id="left")
    junction_ground = network.add_node((0, 0), 0, node_id="junction-ground")
    junction_bridge = network.add_node((0, 0), 5, node_id="junction-bridge")
    right = network.add_node((50, 0), 5, node_id="right")
    first = network.add_segment(left.id, junction_ground.id, (50 / 3, 0), (50 / 3, 0), road.id)
    second = network.add_segment(junction_bridge.id, right.id, (50 / 3, 0), (50 / 3, 0), road.id)
    second.structure = "bridge"

    flattened = flatten_network(network)

    assert len(flattened.nodes) == 3
    center = next(node for node in flattened.nodes.values() if node.x == 0)
    assert len(center.segment_ids) == 2
    assert all(node.elevation == 0 for node in flattened.nodes.values())
    assert all(segment.structure == "ground" for segment in flattened.segments.values())
    assert flattened.segments[first.id].end_node == flattened.segments[second.id].start_node


def test_editor_api_rejects_height_changes_in_single_level_mode():
    from roads.editor import Editor
    from roads.input import dispatch_editor

    network, center = four_way_graph()
    with pytest.raises(ValueError, match="všetky cesty zostávajú na jednom úrovni"):
        dispatch_editor(Editor(network), {"type": "set_node_elevation",
                                          "node_id": center.id, "elevation": 5})

