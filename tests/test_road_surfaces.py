"""Visual road geometry stays aligned with lanes and internal vehicle paths."""
import math
import json
from pathlib import Path

import pytest

from roads.editor import Editor
from roads.geometry import project_to_line, sample_bezier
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


def test_short_hairpin_outline_never_folds_over_itself():
    from roads.surfaces import _crosses_itself

    editor = Editor()
    editor.set_road_type(RoadType.from_lane_counts(2, 0))
    draw(editor, (-60, 0), (0, 0))
    draw(editor, (0, 0), (-30 * math.cos(math.pi / 6), 15))
    patch = network_surfaces(editor)["junctions"][0]
    assert not _crosses_itself(patch["surface"])
    assert not _crosses_itself(patch["sidewalkSurface"])


@pytest.mark.parametrize("radius", [12, 28])
def test_roundabout_island_stays_clear_and_has_only_a_narrow_inner_curb(radius):
    from roads.roundabout import create_roundabout

    editor = Editor()
    create_roundabout(editor, (0, 0), radius)
    draw(editor, (radius, 0), (radius + 60, 0))
    surfaces = network_surfaces(editor)
    assert len(surfaces["islands"]) == 1
    island = surfaces["islands"][0]
    assert contains(island["grass"], (0, 0))
    average_curb = sum(math.hypot(*p) for p in island["curb"]) / len(island["curb"])
    average_grass = sum(math.hypot(*p) for p in island["grass"]) / len(island["grass"])
    assert average_curb - average_grass == pytest.approx(.5, abs=.03)


@pytest.mark.parametrize("radius", [8, 28])
@pytest.mark.parametrize("angle", [0, math.radians(20)])
@pytest.mark.parametrize("forward,reverse", [(1, 1), (2, 2), (2, 0)])
def test_roundabout_approach_keeps_its_width_all_the_way_to_the_ring(radius, angle, forward, reverse):
    from roads.roundabout import create_roundabout
    from roads.surfaces import _at

    editor = Editor()
    create_roundabout(editor, (0, 0), radius)
    editor.set_road_type(RoadType.from_lane_counts(forward, reverse))
    # Draw from outside, as in the actual canvas test, including the small
    # endpoint adjustment when an 8 m circle cannot fit another tiny arc.
    draw(editor, ((radius + 65) * math.cos(angle), (radius + 65) * math.sin(angle)),
         (radius * math.cos(angle), radius * math.sin(angle)))
    segment = next(s for s in editor.network.segments.values() if s.role != "roundabout")
    road = editor.network.road_types[segment.road_type]
    surfaces = network_surfaces(editor)
    rendered = next(r for r in surfaces["roads"] if r["segmentId"] == segment.id)
    # Facing outwards from the ring reverses the graph's lane offsets.
    low = -max(lane.offset + lane.width / 2 for lane in road.lanes)
    high = -min(lane.offset - lane.width / 2 for lane in road.lanes)
    path = list(reversed(sample_bezier(editor.curve_for(segment), 80)))
    for distance in (2, 3, 4, 5, 6):
        center, axis = _at(path, distance)
        for i in range(17):
            lateral = low + .1 + (high - low - .2) * i / 16
            point = (center[0] - axis[1] * lateral, center[1] + axis[0] * lateral)
            assert paved(surfaces, point), (radius, angle, forward, reverse, distance, lateral)
        for lateral in (low - road.sidewalk_width + .1, high + road.sidewalk_width - .1):
            point = (center[0] - axis[1] * lateral, center[1] + axis[0] * lateral)
            assert any(contains(patch["sidewalkSurface"], point) for patch in surfaces["junctions"]) or any(
                min(project_to_line(point, a, b)[2] for a, b in zip(r["shape"], r["shape"][1:]))
                <= r["width"] / 2 + r["sidewalkWidth"] + .12 for r in surfaces["roads"])
    # The straight road keeps the requested physical width too.
    assert rendered["width"] == pytest.approx((forward + reverse) * 3.2)


@pytest.mark.parametrize("index", range(6))
def test_mixed_width_concave_junction_turns_stay_on_the_asphalt(tmp_path, index):
    from roads.model import Network
    from roads.surfaces import connection_paths

    cases = json.loads((Path(__file__).parent / "fixtures/concave_junctions.json").read_text())
    network = Network.from_dict(cases[index])
    surfaces = network_surfaces(Editor(network))
    for path in connection_paths(network, surfaces).values():
        for a, b in zip(path, path[1:]):
            for t in (0, .25, .5, .75, 1):
                assert paved(surfaces, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    compiled = sumolib.net.readNet(export_network(network, tmp_path)["net"], withInternal=True)
    for edge in compiled.getEdges(withInternal=True):
        for lane in edge.getLanes():
            if not lane.allows("passenger"):
                continue
            assert all(paved(surfaces, point) for point in lane.getShape())
