"""Visual road geometry stays aligned with lanes and internal vehicle paths."""
import math

import pytest

from roads.editor import Editor
from roads.geometry import project_to_line
from roads.model import RoadType
from roads.sumo_export import export_network
from roads.surfaces import network_surfaces
from sim.sumo_api import sumolib


def contains(poly, point):
    inside = False
    x, y = point
    for a, b in zip(poly, poly[1:] + poly[:1]):
        if project_to_line(point, a, b)[2] < .05:
            return True
        if (a[1] > y) != (b[1] > y) and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]):
            inside = not inside
    return inside


def paved(surfaces, point):
    return any(contains(junction["surface"], point) for junction in surfaces["junctions"]) or any(
        min(project_to_line(point, a, b)[2] for a, b in zip(road["shape"], road["shape"][1:]))
        <= road["width"] / 2 + .12 for road in surfaces["roads"])


def draw(editor, start, end):
    editor.click(start)
    result = editor.click(end)
    assert result["committed"], result


@pytest.mark.parametrize("forward,reverse", [(1, 0), (2, 0), (3, 1), (1, 3)])
def test_surface_center_and_width_use_actual_lane_bounds(forward, reverse):
    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(forward, reverse))
    draw(editor, (0, 0), (100, 0))
    road = network_surfaces(editor)["roads"][0]
    assert road["width"] == pytest.approx((forward + reverse) * 3.2)
    assert road["shape"][0][1] == pytest.approx((reverse - forward) * 1.6)
    assert road["shape"][-1][1] == pytest.approx((reverse - forward) * 1.6)


@pytest.mark.parametrize("scene", ["bend", "cross", "asymmetric", "skew"])
def test_rendered_road_covers_compiled_vehicle_paths(tmp_path, scene):
    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(2, 0 if scene in ("bend", "cross") else 2))
    if scene == "bend":
        streets = [((-120, 0), (0, 0)), ((0, 0), (100, 65))]
    elif scene == "skew":
        streets = [((-120, 0), (120, 0)), ((-104, -60), (104, 60))]
    else:
        streets = [((-120, 0), (120, 0)), ((0, -100), (0, 100))]
    if scene == "asymmetric":
        editor.set_road_type(RoadType.from_lane_counts(3, 1))
    for start, end in streets:
        draw(editor, start, end)
    surfaces = network_surfaces(editor)
    output = export_network(editor.network, tmp_path)
    compiled = sumolib.net.readNet(output["net"], withInternal=True)
    for edge in compiled.getEdges(withInternal=True):
        for lane in edge.getLanes():
            if not lane.allows("passenger"):
                continue
            for a, b in zip(lane.getShape(), lane.getShape()[1:]):
                for t in (0, .25, .5, .75, 1):
                    point = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                    assert paved(surfaces, point), (scene, lane.getID(), point)


def test_connected_oneway_streets_have_no_circular_join_or_doubled_width():
    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(2, 0))
    draw(editor, (-120, 0), (0, 0))
    draw(editor, (0, 0), (100, 65))
    surface = network_surfaces(editor)["junctions"][0]["surface"]
    assert not contains(surface, (-3, 2))  # the former disk extended above the curb
    assert all(math.hypot(*point) < 15 for point in surface)


def test_preview_and_live_network_use_identical_road_and_sidewalk_outlines(tmp_path):
    from sim.intersection import Intersection
    from web.geometry import network_geometry

    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(2, 0))
    draw(editor, (-120, 0), (120, 0))
    draw(editor, (0, -100), (0, 100))
    before = network_surfaces(editor)
    output = export_network(editor.network, tmp_path)
    live = network_geometry(Intersection(output["net"]), editor_graph=editor.network.to_dict())
    assert live["surfaces"] == before
