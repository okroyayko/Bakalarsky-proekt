"""Derived road-junction corner geometry."""
import math
import pytest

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


def test_corner_curve_ends_before_the_perpendicular_road_centerline():
    # East/north arms form the south-east curb. The curve must run from the
    # south edge of the eastbound road to the east edge of the northbound road;
    # extending the second endpoint outward paints a sidewalk stripe over the
    # middle of the junction.
    corner = rounded_junction_corners(
        (0, 0), [((1, 0), 4, 30), ((0, 1), 4, 30)]
    )[0]
    assert corner[0] == (0, 4)
    assert corner[-1] == (4, 0)
    assert corner[-1][1] == 0


def test_four_road_junction_asphalt_hub_covers_the_crossing_center():
    editor = Editor()
    road = RoadType.standard(1, "both", sidewalk_width=2.5)
    editor.network.road_types[road.id] = road
    center = editor.network.add_node((0, 0), node_id="junction")
    for index, point in enumerate(((80, 0), (0, 80), (-80, 0), (0, -80))):
        end = editor.network.add_node(point, node_id=f"arm-{index}")
        tangent = (point[0] / 3, point[1] / 3)
        editor.network.add_segment(center.id, end.id, tangent, tangent, road.id)

    item = next(item for item in junction_items(editor) if item["nodeId"] == center.id)

    def contains(poly, point):
        x, y = point
        inside = False
        for a, b in zip(poly, poly[1:] + poly[:1]):
            if (a[1] > y) != (b[1] > y):
                crossing_x = (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]
                if x < crossing_x:
                    inside = not inside
        return inside

    assert contains(item["surface"], (0, 0))
    for point in ((0, 0), (2.8, 2.8), (-2.8, 2.8), (2.8, -2.8), (-2.8, -2.8)):
        assert contains(item["surface"], point)
    # The asphalt hub reaches the road-edge miters in all four quadrants.
    perimeter = item["surface"]
    edges = [math.dist(a, b) for a, b in zip(perimeter, perimeter[1:] + perimeter[:1])]
    assert len(perimeter) >= 24  # closed mouth sections joined by rounded curbs
    assert max(edges) < 10.0


def test_crossing_junction_geometry_is_derived_from_connected_graph():
    editor = Editor()
    draw_straight(editor, (0, 0), (100, 0))
    draw_straight(editor, (50, -50), (50, 50))
    junctions = junction_items(editor)
    assert len(junctions) == 1
    surface = junctions[0]["surface"]
    assert len(surface) >= 4
    assert max(point[0] for point in surface) - min(point[0] for point in surface) > 6.0
    assert max(point[1] for point in surface) - min(point[1] for point in surface) > 6.0
    assert len(junctions[0]["corners"]) == 4
    assert not any("junction" in node.flags for node in editor.network.nodes.values())


def test_sidewalk_surface_wraps_graph_junction_asphalt_hub():
    editor = Editor()
    road = RoadType.standard(1, "both", sidewalk_width=2.5)
    editor.network.road_types[road.id] = road
    center = editor.network.add_node((0, 0), node_id="junction")
    for index, point in enumerate(((80, 0), (0, 80), (-80, 0), (0, -80))):
        end = editor.network.add_node(point, node_id=f"arm-{index}")
        tangent = (point[0] / 3, point[1] / 3)
        editor.network.add_segment(center.id, end.id, tangent, tangent, road.id)

    item = next(item for item in junction_items(editor) if item["nodeId"] == center.id)
    assert len(item["surface"]) >= 4
    assert len(item["sidewalkSurface"]) >= 24
    def area(poly):
        return abs(sum(a[0] * b[1] - a[1] * b[0]
                       for a, b in zip(poly, poly[1:] + poly[:1]))) / 2
    assert area(item["sidewalkSurface"]) > area(item["surface"]) * 1.25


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
    assert all(math.hypot(*point) < 45 for point in item["surface"])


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


@pytest.mark.parametrize("angle", [30, 60, 90, 120])
def test_two_road_bend_has_bounded_asphalt_and_sidewalk_without_spikes(angle):
    editor = Editor()
    road = RoadType.standard(2, "both", sidewalk_width=2.5)
    editor.set_road_type(road)
    center = editor.network.add_node((0, 0))
    for radians in (0, math.radians(angle)):
        point = (120 * math.cos(radians), 120 * math.sin(radians))
        end = editor.network.add_node(point)
        tangent = (point[0] / 3, point[1] / 3)
        editor.network.add_segment(center.id, end.id, tangent, tangent, road.id)
    item = junction_items(editor)[0]
    assert item["bend"]
    for key, radius in (("surface", 6.4), ("sidewalkSurface", 8.9)):
        assert len(item[key]) >= 24
        distances = [math.dist(center.point, point) for point in item[key]]
        from roads.surfaces import network_surfaces
        mouths = network_surfaces(editor)["roads"]
        envelope = max(math.dist(center.point, road["startMouth"][0]) + radius for road in mouths)
        assert max(distances) < envelope
        assert max(distances) - min(distances) > 1  # a tangent join, never a disk
