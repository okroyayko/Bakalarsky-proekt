"""Stage 1 checks for pure road geometry, graph editing and history."""
import math

import pytest

from roads import config
from roads.editor import Editor
from roads.geometry import (bezier_intersections, bezier_length, bezier_tangent,
                            nearest_point_on_bezier, polyline_offset)
from roads.model import Network, RoadType
from roads.input import create_editor, dispatch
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


def test_snap_prefers_existing_node_over_closer_segment_projection():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    node = editor.network.add_node((50, 5))
    result = editor.snap((50, 0))
    assert result.kind == "node"
    assert result.node_id == node.id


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
    assert "apart" in result["message"]
    assert editor.network.to_dict() == before


def test_invalid_preview_is_marked_red_before_confirming():
    editor = Editor()
    draw_straight(editor, (0, 0), (20, 0))
    editor.click((0, 0))
    preview = editor.move((100, 1))
    assert preview is not None and not preview.valid
    assert "apart" in preview.message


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
    assert "at most 8" in preview.message


def test_max_slope_rejects_and_does_not_change_network():
    network = Network()
    road_type = RoadType.standard()
    network.road_types[road_type.id] = road_type
    high = network.add_node((100, 0), 30)
    editor = Editor(network)
    editor.click((0, 0))
    result = editor.click(high.point, elevation=high.elevation)
    assert not result["committed"]
    assert "slope" in result["message"]
    assert len(editor.network.segments) == 0


def test_editor_state_round_trip_preserves_history_and_pending_click():
    editor = Editor()
    editor.click((0, 0))
    restored = Editor.from_dict(editor.to_dict())
    assert restored.phase == "end"
    assert restored.start_snap == editor.start_snap
    assert restored.click((20, 0))["committed"]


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

