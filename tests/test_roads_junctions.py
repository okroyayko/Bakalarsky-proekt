"""Derived road-junction corner geometry."""
import math

from roads.geometry import bezier_tangent, rounded_junction_corners
from roads.editor import Editor
from roads.render import junction_items, road_items
from roads.model import RoadType


def draw_straight(editor, start, end):
    editor.click(start)
    return editor.click(end)


def test_rounded_junction_corners_follow_arm_edges_and_tangents():
    arms = [((1, 0), 4, 30), ((0, 1), 4, 30), ((-1, 0), 4, 30), ((0, -1), 4, 30)]
    corners = rounded_junction_corners((0, 0), arms)
    assert len(corners) == 4
    for curve in corners:
        assert math.dist(curve[0], curve[1]) > 0
        assert math.dist(curve[2], curve[3]) > 0


def test_straight_joint_has_no_corner_and_bent_joint_has_two():
    straight = rounded_junction_corners((0, 0), [((1, 0), 3, 30), ((-1, 0), 3, 30)])
    bend = rounded_junction_corners((0, 0), [((1, 0), 3, 30), ((0, 1), 3, 30)])
    assert straight == []
    assert len(bend) == 2


def test_corner_curves_enter_and_leave_tangent_to_road_edges():
    corner = rounded_junction_corners((0, 0), [((1, 0), 4, 30), ((0, 1), 4, 30)])[0]
    start, end = bezier_tangent(corner, 0), bezier_tangent(corner, 1)
    assert start[1] == 0
    assert end[0] == 0


def test_crossing_junction_geometry_is_derived_from_connected_graph():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    draw_straight(editor, (50, -50), (50, 50))
    junctions = junction_items(editor)
    assert len(junctions) == 1
    surface = junctions[0]["surface"]
    assert len(surface) >= 24
    radii = [math.dist(point, (50, 0)) for point in surface]
    assert max(radii) - min(radii) > 0.1  # The hub follows rounded corners, not a circle.
    assert len(junctions[0]["corners"]) == 4
    assert not any("junction" in node.flags for node in editor.network.nodes.values())


def test_incomplete_tight_bend_does_not_close_a_corner_arc_into_a_spike():
    editor = Editor()
    road = RoadType.standard(1, "both", sidewalk_width=2.5)
    editor.network.road_types[road.id] = road
    center = editor.network.add_node((0, 0), node_id="bend")
    for index, angle in enumerate((0.0, math.radians(10), math.pi)):
        end = editor.network.add_node((100 * math.cos(angle), 100 * math.sin(angle)),
                                      node_id=f"end-{index}")
        tangent = (100 * math.cos(angle) / 3, 100 * math.sin(angle) / 3)
        editor.network.add_segment(center.id, end.id, tangent, tangent, road.id)

    item = next(item for item in junction_items(editor) if item["nodeId"] == center.id)
    assert len(item["corners"]) == 1  # one miter is too sharp to round safely
    assert item["surface"] == []      # never fill the missing corner with a long chord


def test_slip_lane_merge_is_rendered_as_a_merge_not_an_intersection_island():
    editor = Editor()
    road_type = RoadType.standard(1, "forward", sidewalk_width=0)
    editor.network.road_types[road_type.id] = road_type
    west = editor.network.add_node((-50, 0))
    center = editor.network.add_node((0, 0))
    east = editor.network.add_node((50, 0))
    north = editor.network.add_node((0, 50))
    editor.network.add_segment(west.id, center.id, (50, 0), (50, 0), road_type.id)
    editor.network.add_segment(center.id, east.id, (50, 0), (50, 0), road_type.id)
    editor.network.add_segment(center.id, north.id, (0, 50), (0, 50), road_type.id,
                               role="slip_lane")
    assert junction_items(editor) == []


def test_road_caps_are_round_only_at_true_dead_ends():
    editor = Editor()
    road = RoadType.standard(1, "both", sidewalk_width=2.5)
    editor.network.road_types[road.id] = road
    center = editor.network.add_node((0, 0), node_id="junction")
    endpoints = [editor.network.add_node(point, node_id=f"end-{index}")
                 for index, point in enumerate(((-60, 0), (60, 0), (0, 60)))]
    for endpoint in endpoints:
        delta = (endpoint.x - center.x, endpoint.y - center.y)
        tangent = (delta[0] / 3, delta[1] / 3)
        editor.network.add_segment(center.id, endpoint.id, tangent, tangent, road.id)

    items = road_items(editor)
    assert len(items) == 3
    assert all(not item["roundStart"] and item["roundEnd"] for item in items)
