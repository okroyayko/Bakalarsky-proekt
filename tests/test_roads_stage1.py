"""Stage 1 checks for pure road geometry, graph editing and history."""
import math

import pytest

from roads import config
from roads.editor import Editor
from roads.geometry import (bezier_intersections, bezier_length, bezier_tangent,
                            nearest_point_on_bezier, polyline_offset)
from roads.model import Network, RoadType
from roads.input import create_editor, dispatch, dispatch_editor
from sim.config import load_config, path


def draw_straight(editor: Editor, start, end):
    editor.click(start)
    result = editor.click(end)
    return result


def test_bezier_length_and_tangent_for_straight_curve():
    curve = ((0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (30.0, 0.0))
    assert bezier_length(curve) == pytest.approx(30.0)
    assert bezier_tangent(curve, 0) == pytest.approx((30.0, 0.0))
    assert bezier_tangent(curve, 1) == pytest.approx((30.0, 0.0))
    t, point, distance = nearest_point_on_bezier((15, 5), curve)
    assert t == pytest.approx(0.5, abs=0.02)
    assert point == pytest.approx((15, 0), abs=0.1)
    assert distance == pytest.approx(5, abs=0.1)


def test_polyline_offset_tracks_corner_and_straight_sections():
    shifted = polyline_offset([(0, 0), (10, 0), (10, 10)], 2)
    assert shifted[0] == pytest.approx((0, 2))
    assert shifted[-1] == pytest.approx((8, 10))


def test_cubic_intersection_reports_parameters_for_crossing_lines():
    horizontal = ((0, 0), (30, 0), (70, 0), (100, 0))
    vertical = ((50, -50), (50, -20), (50, 20), (50, 50))
    hits = bezier_intersections(horizontal, vertical, samples=24)
    assert len(hits) == 1
    assert hits[0][0] == pytest.approx(0.5, abs=0.01)
    assert hits[0][1] == pytest.approx(0.5, abs=0.01)
    assert hits[0][2] == pytest.approx((50, 0), abs=0.1)


def test_snap_prefers_the_closest_road_projection_over_a_distant_nearby_node():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    node = editor.network.add_node((50, 5))
    result = editor.snap((50, 0))
    assert result.kind == "segment"
    assert result.segment_id == next(iter(editor.network.segments))


def test_snap_keeps_node_priority_when_node_and_road_are_equally_close():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    node = editor.network.add_node((50, 0.5))
    result = editor.snap((50, 0))
    assert result.kind == "node"
    assert result.node_id == node.id


def test_zoom_aware_snap_radius_can_join_a_road_beyond_default_and_is_bounded():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    assert editor.snap((50, 20)).kind == "free"
    assert editor.snap((50, 20), radius=21).kind == "segment"
    assert editor.snap((50, 1), radius=0).kind == "free"
    assert editor.snap((50, 20), radius=config.MAX_SNAP_RADIUS + 1).kind == "segment"
    with pytest.raises(ValueError, match="Polomer prichytenia"):
        editor.snap((50, 20), radius=-1)


def test_zoom_aware_editor_click_splits_and_connects_existing_road():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    editor.click((50, -50))
    result = editor.click((50, 20), snap_radius=21)
    assert result["committed"]
    assert len([node for node in editor.network.nodes.values()
                if math.dist(node.point, (50, 0)) < 0.1 and len(node.segment_ids) == 3]) == 1


@pytest.mark.parametrize("forward,reverse", [(1, 0), (4, 0), (3, 1), (1, 3)])
def test_zoomed_click_on_visible_asymmetric_carriageway_connects_to_graph(forward, reverse):
    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(forward, reverse))
    assert draw_straight(editor, (0, -80), (0, 80))["committed"]
    # Northbound road: its visible centre is to the right of the graph axis
    # when there are more forward lanes. A zoomed snap radius is only .75m.
    visible_x = (forward - reverse) * 1.6
    target = editor.snap((visible_x, 20), radius=.75)
    assert target.kind == "segment"
    assert target.point == pytest.approx((0, 20), abs=.02)
    editor.click((-80, 20), snap_radius=.75)
    result = editor.click((visible_x, 20), snap_radius=.75)
    assert result["committed"], result
    assert any(node.point == pytest.approx((0, 20), abs=.02) and len(node.segment_ids) == 3
               for node in editor.network.nodes.values())


def test_long_straight_road_is_split_under_maximum_length():
    editor = Editor()
    draw_straight(editor, (0, 0), (600, 0))
    lengths = [bezier_length(editor._curve(segment)) for segment in editor.network.segments.values()]
    assert len(lengths) == 3
    assert max(lengths) <= config.MAX_SEGMENT_LENGTH


def test_endpoint_snapped_to_middle_creates_one_undoable_t_junction():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    result = draw_straight(editor, (50, -50), (50, 4))
    assert result["committed"]
    junctions = [node for node in editor.network.nodes.values() if len(node.segment_ids) == 3]
    assert len(junctions) == 1
    assert junctions[0].point == pytest.approx((50, 0), abs=0.1)
    assert editor.undo()
    assert len(editor.network.segments) == 1
    assert editor.redo()
    assert len([node for node in editor.network.nodes.values() if len(node.segment_ids) == 3]) == 1


def test_crossing_roads_create_shared_node_and_undo_as_one_command():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    result = draw_straight(editor, (50, -50), (50, 50))
    assert result["committed"]
    assert any(node.point == pytest.approx((50, 0), abs=0.1) and len(node.segment_ids) == 4
               for node in editor.network.nodes.values())
    assert editor.undo()
    assert len(editor.network.segments) == 1


@pytest.mark.parametrize("angle,length,offset", [(30, 290, .3), (90, 600, 0), (30, 220, 0)])
def test_crossing_at_automatic_road_subdivision_connects_one_shared_node(angle, length, offset):
    editor = Editor()
    assert draw_straight(editor, (-300, 0), (300, 0))["committed"]
    # The long main road has subdivision nodes at x=-100 and x=100.
    radians = math.radians(angle)
    half = length / 2
    origin = (100 + offset, 0)
    result = draw_straight(editor,
        (origin[0] - half * math.cos(radians), -half * math.sin(radians)),
        (origin[0] + half * math.cos(radians), half * math.sin(radians)))
    assert result["committed"], result
    intersections = [node for node in editor.network.nodes.values() if len(node.segment_ids) >= 3]
    assert len(intersections) == 1
    assert len(intersections[0].segment_ids) == 4
    assert math.dist(intersections[0].point, origin) < 1
    assert all(bezier_length(editor.curve_for(segment)) >= config.MIN_SEGMENT_LENGTH
               for segment in editor.network.segments.values())
    assert editor.undo()
    assert not any(len(node.segment_ids) > 2 for node in editor.network.nodes.values())
    assert editor.redo()
    assert sum(len(node.segment_ids) == 4 for node in editor.network.nodes.values()) == 1


def test_roads_at_different_heights_cross_without_connecting():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    editor.click((50, -50), elevation=8)
    result = editor.click((50, 50), elevation=8)
    assert result["committed"]
    center_nodes = [node for node in editor.network.nodes.values()
                    if math.dist(node.point, (50, 0)) < 0.1]
    assert len(center_nodes) == 0


def test_moving_a_junction_node_moves_all_attached_roads_and_is_undoable():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    draw_straight(editor, (50, -50), (50, 50))
    node = next(node for node in editor.network.nodes.values()
                if math.dist(node.point, (50, 0)) < 0.1)
    connected = set(node.segment_ids)
    assert editor.move_node(node.id, (52, 0))
    assert editor.network.nodes[node.id].point == pytest.approx((52, 0))
    assert all(editor.network.segments[segment_id].start_node == node.id
               or editor.network.segments[segment_id].end_node == node.id
               for segment_id in connected)
    assert editor.undo()
    assert editor.network.nodes[node.id].point == pytest.approx((50, 0))
    assert editor.redo()
    assert editor.network.nodes[node.id].point == pytest.approx((52, 0))


def test_bulldozing_junction_removes_connected_roads_and_is_undoable():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    draw_straight(editor, (50, -50), (50, 50))
    junction = next(node for node in editor.network.nodes.values()
                    if math.dist(node.point, (50, 0)) < 0.1)

    assert editor.remove_node(junction.id)
    assert not editor.network.nodes and not editor.network.segments
    assert editor.undo()
    assert len(editor.network.segments) == 4
    assert any(node.point == pytest.approx((50, 0), abs=0.1) and len(node.segment_ids) == 4
               for node in editor.network.nodes.values())
    assert editor.redo()
    assert not editor.network.nodes and not editor.network.segments


def test_asymmetric_lane_layout_is_centered_and_carries_speed_limit():
    road = RoadType.from_lane_counts(3, 1, speed_limit=19.44)
    forward = [lane for lane in road.lanes if lane.direction == "forward"]
    backward = [lane for lane in road.lanes if lane.direction == "backward"]
    assert [lane.offset for lane in forward] == pytest.approx([-1.6, -4.8, -8.0])
    assert [lane.offset for lane in backward] == pytest.approx([1.6])
    assert all(lane.speed_limit == pytest.approx(19.44) for lane in road.lanes)
    with pytest.raises(ValueError, match="aspoň jeden"):
        RoadType.from_lane_counts(0, 0)


def test_road_presets_support_eight_lanes_per_direction(tmp_path):
    import xml.etree.ElementTree as ET

    from roads.sumo_export import write_plain_files

    road = RoadType.from_lane_counts(8, 8, sidewalk_width=3.0)
    assert sum(lane.direction == "forward" for lane in road.lanes) == 8
    assert sum(lane.direction == "backward" for lane in road.lanes) == 8
    assert max(abs(lane.offset) for lane in road.lanes) == pytest.approx(24.0)
    assert len(RoadType.standard(12, "forward").lanes) == 8

    network = Network()
    network.road_types[road.id] = road
    start = network.add_node((0, 0), node_id="motorway-start")
    end = network.add_node((200, 0), node_id="motorway-end")
    network.add_segment(start.id, end.id, (200 / 3, 0), (200 / 3, 0), road.id)
    files = write_plain_files(network, tmp_path)
    edges = ET.parse(files["edges"]).getroot().findall("edge")
    assert sorted(edge.get("numLanes") for edge in edges) == ["8", "8"]
    assert sum(len(edge.findall("lane")) for edge in edges) == 16


def test_dedicated_bus_and_bicycle_lanes_survive_graph_export_and_rendering(tmp_path):
    import xml.etree.ElementTree as ET
    from types import SimpleNamespace

    from roads.sumo_export import export_network, write_plain_files
    from roads.constants import EDITOR_EDGE_PREFIX
    from web.geometry import network_geometry

    road = RoadType.from_lane_counts(
        2, 2, forward_outer_kind="bus", backward_outer_kind="bicycle")
    for direction, dedicated in (("forward", "bus"), ("backward", "bicycle")):
        lanes = [lane for lane in road.lanes if lane.direction == direction]
        assert [lane.kind for lane in lanes] == ["car", dedicated]
        expected = ("bus",) if dedicated == "bus" else ("bicycle",)
        assert lanes[-1].allowed_vehicles == expected

    restored = RoadType.from_dict(road.to_dict())
    assert [(lane.direction, lane.kind) for lane in restored.lanes] == [
        (lane.direction, lane.kind) for lane in road.lanes]

    network = Network()
    network.road_types[road.id] = road
    start = network.add_node((0, 0), node_id="dedicated-start")
    end = network.add_node((100, 0), node_id="dedicated-end")
    segment = network.add_segment(start.id, end.id, (100 / 3, 0), (100 / 3, 0), road.id)
    plain = write_plain_files(network, tmp_path / "plain")
    edges = ET.parse(plain["edges"]).getroot().findall("edge")
    forward_edge = next(edge for edge in edges
                        if edge.get("id") == f"{EDITOR_EDGE_PREFIX}{segment.id}_f")
    backward_edge = next(edge for edge in edges
                         if edge.get("id") == f"{EDITOR_EDGE_PREFIX}{segment.id}_b")
    assert forward_edge.findall("lane")[0].get("allow") == "bus"
    assert backward_edge.findall("lane")[0].get("allow") == "bicycle"

    compiled = export_network(network, tmp_path / "compiled")
    from sim.sumo_api import sumolib

    net = sumolib.net.readNet(compiled["net"], withInternal=True)
    rendered = network_geometry(SimpleNamespace(
        net=net, approaches=[], tls_id=None, center=(50, 0)))
    bus_lanes = [lane for lane in rendered["lanes"] if lane["kind"] == "bus_lane"]
    bicycle_lanes = [lane for lane in rendered["lanes"] if lane["kind"] == "bicycle_lane"]
    assert bus_lanes and bicycle_lanes
    assert all(not net.getLane(lane["id"]).allows("passenger") for lane in bus_lanes)
    assert all(not net.getLane(lane["id"]).allows("passenger") for lane in bicycle_lanes)


def test_legacy_canvas_import_defaults_unknown_lane_kinds_to_car():
    from roads.input import import_road_items
    from roads.render import road_items

    editor = Editor()
    import_road_items(editor, [{
        "kind": "road", "points": [[0, 0], [100, 0]],
        "lanesForward": 2, "lanesReverse": 1,
        "laneKindsForward": ["car", "obsolete-kind"],
        "laneKindsReverse": ["car"],
    }])
    road = road_items(editor)[0]
    assert road["laneKindsForward"] == ["car", "car"]
    assert road["laneKindsReverse"] == ["car"]


def test_web_editor_settings_create_asymmetric_road_with_speed():
    editor = Editor()
    settings = {"lanes_forward": 3, "lanes_reverse": 1,
                "sidewalk_width": 4, "speed_limit": 19.44}
    dispatch_editor(editor, {"type": "click", "point": [0, 0], **settings})
    result = dispatch_editor(editor, {"type": "click", "point": [40, 0], **settings})
    road = result["items"][0]
    assert result["event"]["committed"]
    assert (road["lanesForward"], road["lanesReverse"]) == (3, 1)
    assert road["sidewalkWidth"] == 4
    assert road["speed"] == pytest.approx(19.44)


def test_web_editor_settings_create_exclusive_outer_lane():
    editor = Editor()
    settings = {"lanes_forward": 2, "lanes_reverse": 2,
                "forward_outer_kind": "bus", "backward_outer_kind": "bicycle"}
    dispatch_editor(editor, {"type": "click", "point": [0, 0], **settings})
    result = dispatch_editor(editor, {"type": "click", "point": [100, 0], **settings})
    assert result["event"]["committed"]
    assert result["items"][0]["laneKindsForward"] == ["car", "bus"]
    assert result["items"][0]["laneKindsReverse"] == ["car", "bicycle"]


def test_web_crosswalk_action_is_graph_native_reversible_and_rendered():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    segment = next(iter(editor.network.segments.values()))

    added = dispatch_editor(editor, {"type": "toggle_crosswalk_at",
                                     "segment_id": segment.id, "point": [50, 0]})
    assert added["changed"] and added["enabled"] is True
    assert len(added["crossings"]) == 2
    assert sum(item["crosswalkStart"] is True or item["crosswalkEnd"] is True
               for item in added["items"]) == 2

    removed = dispatch_editor(editor, {"type": "toggle_crosswalk_at",
                                       "segment_id": added["items"][0]["segmentId"],
                                       "point": [50, 0]})
    assert removed["changed"] and removed["enabled"] is False
    assert removed["crossings"] == []

    restored = dispatch_editor(editor, {"type": "undo"})
    assert len(restored["crossings"]) == 2


def test_committed_road_returns_connected_junctions_before_leaving_editor():
    editor = create_editor(path(load_config()["network"]["net_file"]))
    settings = {"mode": "straight", "lanes_forward": 1, "lanes_reverse": 1}
    # Use large world coordinates: endpoint intersections are most prone to
    # tiny floating-point errors there, and must still connect immediately.
    dispatch_editor(editor, {"type": "click", "point": [-50, 8000], **settings})
    dispatch_editor(editor, {"type": "click", "point": [50, 8000], **settings})
    dispatch_editor(editor, {"type": "click", "point": [0, 7950], **settings})
    result = dispatch_editor(editor, {"type": "click", "point": [0, 8050], **settings})
    assert result["event"]["committed"]
    assert len(result["junctions"]) == 1
    assert any(node["point"] == [0.0, 8000.0] and node["degree"] == 4
               for node in result["nodes"])


def test_free_right_slip_lane_is_one_way_and_keeps_its_role():
    editor = Editor()
    settings = {"mode": "curve", "role": "slip_lane", "lanes_forward": 1,
                "lanes_reverse": 0, "sidewalk_width": 0}
    dispatch_editor(editor, {"type": "click", "point": [0, 0], **settings})
    dispatch_editor(editor, {"type": "click", "point": [12, 0], **settings})
    result = dispatch_editor(editor, {"type": "click", "point": [24, 24], **settings})
    assert result["event"]["committed"]
    road = result["items"][0]
    assert road["slipLane"] is True
    assert (road["lanesForward"], road["lanesReverse"]) == (1, 0)
    restored = Editor.from_dict(editor.to_dict())
    assert next(iter(restored.network.segments.values())).role == "slip_lane"


def test_server_editor_bulldoze_action_returns_updated_graph_for_canvas():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    draw_straight(editor, (50, -50), (50, 50))
    junction = next(node for node in editor.network.nodes.values()
                    if math.dist(node.point, (50, 0)) < 0.1)
    result = dispatch_editor(editor, {"type": "remove_node", "node_id": junction.id})
    assert result["changed"] and result["items"] == [] and result["nodes"] == []


def test_curve_tool_has_control_phase_preview_and_commit():
    editor = Editor(mode="curve")
    editor.click((0, 0))
    editor.click((50, 30))
    preview = editor.move((100, 0))
    assert preview and len(preview.points) > 2 and preview.valid
    result = editor.click((100, 0))
    assert result["committed"]
    segment = next(iter(editor.network.segments.values()))
    assert bezier_length(editor._curve(segment)) > 100


def test_minimum_angle_rejects_nearly_parallel_branch_without_mutation():
    editor = Editor()
    draw_straight(editor, (0, 0), (20, 0))
    before = editor.network.to_dict()
    editor.click((0, 0))
    result = editor.click((100, 1))
    assert not result["committed"]
    assert "uhol" in result["message"]
    assert editor.network.to_dict() == before


def test_invalid_preview_is_marked_red_before_confirming():
    editor = Editor()
    draw_straight(editor, (0, 0), (20, 0))
    editor.click((0, 0))
    preview = editor.move((100, 1))
    assert preview is not None and not preview.valid
    assert "uhol" in preview.message


def test_preview_rejects_ninth_segment_at_node():
    network = Network()
    road_type = RoadType.standard()
    network.road_types[road_type.id] = road_type
    center = network.add_node((0, 0))
    for index in range(config.MAX_SEGMENTS_PER_NODE):
        angle = math.tau * index / config.MAX_SEGMENTS_PER_NODE
        end = network.add_node((40 * math.cos(angle), 40 * math.sin(angle)))
        vector = (end.x / 3, end.y / 3)
        network.add_segment(center.id, end.id, vector, vector, road_type.id)
    editor = Editor(network)
    editor.click((0, 0))
    preview = editor.move((-40, 4))
    assert preview is not None and not preview.valid
    assert "najviac 8" in preview.message


def test_max_slope_rejects_and_does_not_change_network():
    network = Network()
    road_type = RoadType.standard()
    network.road_types[road_type.id] = road_type
    high = network.add_node((100, 0), 30)
    editor = Editor(network)
    editor.click((0, 0))
    result = editor.click(high.point, elevation=high.elevation)
    assert not result["committed"]
    assert "sklon" in result["message"]
    assert len(editor.network.segments) == 0


def test_editor_state_round_trip_preserves_history_and_pending_click():
    editor = Editor()
    editor.click((0, 0))
    restored = Editor.from_dict(editor.to_dict())
    assert restored.phase == "end"
    assert restored.start_snap == editor.start_snap
    assert restored.click((20, 0))["committed"]


def test_cancel_pending_road_clears_state_without_changing_network():
    editor = Editor()
    editor.click((0, 0))
    before = editor.network.to_dict()
    editor.cancel_pending()
    assert editor.phase == "start" and editor.start_snap is None
    assert editor.network.to_dict() == before


def test_web_editor_events_use_core_and_return_canvas_items():
    config_data = load_config()
    editor = create_editor(path(config_data["network"]["net_file"]))
    assert any(node.flags.intersection({"base"}) for node in editor.network.nodes.values())
    first = dispatch(editor.to_dict(), {"type": "click", "point": [5000, 5000],
                                        "lane_count": 1, "direction": "forward", "sidewalk_width": 0})
    second = dispatch(first["state"], {"type": "click", "point": [5100, 5000],
                                       "lane_count": 1, "direction": "forward", "sidewalk_width": 0})
    assert second["event"]["committed"]
    assert len(second["items"]) == 1
    assert second["items"][0]["lanesForward"] == 1
    assert second["items"][0]["lanesReverse"] == 0
    undone = dispatch(second["state"], {"type": "undo"})
    assert undone["changed"] and undone["items"] == []
    redone = dispatch(undone["state"], {"type": "redo"})
    assert redone["changed"] and len(redone["items"]) == 1


def test_server_owned_editor_keeps_state_and_history_between_actions():
    config_data = load_config()
    editor = create_editor(path(config_data["network"]["net_file"]))
    first = dispatch_editor(editor, {"type": "click", "point": [5000, 5000],
                                     "lane_count": 1, "direction": "forward", "sidewalk_width": 0})
    second = dispatch_editor(editor, {"type": "click", "point": [5100, 5000],
                                      "lane_count": 1, "direction": "forward", "sidewalk_width": 0})
    assert first["event"]["message"] == "Začiatok vybraný"
    assert first["phase"] == "end" and first["start_snap"]["point"] == [5000.0, 5000.0]
    assert second["event"]["committed"] and len(second["items"]) == 1
    assert second["phase"] == "start" and second["start_snap"] is None
    assert "state" not in second
    undone = dispatch_editor(editor, {"type": "undo"})
    assert undone["changed"] and undone["items"] == []


def test_road_editor_api_keeps_independent_sessions():
    import uuid

    from web import server

    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    initial = server.api_road_editor(first_id)
    assert initial["created"] and initial["session_id"] == first_id and initial["phase"] == "start"
    assert initial["snap_radius"] == config.SNAP_RADIUS
    assert initial["snap_radius_max"] == config.MAX_SNAP_RADIUS
    assert initial["network"]["segments"]
    assert "state" not in initial
    server.api_road_editor(second_id)
    started = server.api_road_editor_event({"session_id": first_id, "action": {
        "type": "click", "point": [5000, 5000], "lane_count": 1,
        "direction": "forward", "sidewalk_width": 0}})
    assert started["snap_radius"] == config.SNAP_RADIUS
    resumed = server.api_road_editor(first_id)
    finished = server.api_road_editor_event({"session_id": first_id, "action": {
        "type": "click", "point": [5100, 5000], "lane_count": 1,
        "direction": "forward", "sidewalk_width": 0}})
    other = server.api_road_editor(first_id)
    untouched = server.api_road_editor(second_id)
    assert started["event"]["message"] == "Začiatok vybraný"
    assert resumed["phase"] == "end" and resumed["start_snap"]["point"] == [5000.0, 5000.0]
    assert finished["event"]["committed"] and len(finished["items"]) == 1
    assert len(other["items"]) == 1 and untouched["items"] == []
    with server.road_editor_lock:
        server.road_editors.pop(first_id, None)
        server.road_editor_access.pop(first_id, None)
        server.road_editors.pop(second_id, None)
        server.road_editor_access.pop(second_id, None)


def test_missing_editor_session_is_reported_for_browser_recovery():
    import uuid

    from web import server

    session_id = str(uuid.uuid4())
    response = server.api_road_editor_event({"session_id": session_id, "action": {"type": "sync"}})
    assert response["session_created"]
    assert "state" not in response
    with server.road_editor_lock:
        server.road_editors.pop(session_id, None)
        server.road_editor_access.pop(session_id, None)

