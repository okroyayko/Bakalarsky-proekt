"""Skew-junction crossings must connect sidewalks, with lamps off the road."""
import math
import xml.etree.ElementTree as ET

import pytest

from roads.editor import Editor
from roads.model import Network, RoadType
from roads.render import crosswalk_items, junction_items
from roads.sumo_export import export_network


def skew_graph(angle=30, forward=2, backward=2, rotation=0):
    network = Network()
    road = RoadType.from_lane_counts(forward, backward, sidewalk_width=2.5)
    network.road_types[road.id] = road
    center = network.add_node((0, 0), node_id="junction")
    center.type = "traffic_light"
    axes = {}
    for i, degrees in enumerate((rotation, rotation + 180, rotation + angle, rotation + angle + 180)):
        radians = math.radians(degrees)
        unit = (math.cos(radians), math.sin(radians))
        end = network.add_node((180 * unit[0], 180 * unit[1]))
        # Exercise approaches at both ends of stored segments.
        start, finish = (center, end) if i % 2 else (end, center)
        tangent = ((finish.x - start.x) / 3, (finish.y - start.y) / 3)
        segment = network.add_segment(start.id, finish.id, tangent, tangent, road.id)
        axes[segment.id] = unit
    return network, axes


def signed_offset(point, axis):
    return axis[0] * point[1] - axis[1] * point[0]


def curb_bounds(network, segment):
    road = network.road_types[segment.road_type]
    lo = min(lane.offset - lane.width / 2 for lane in road.lanes)
    hi = max(lane.offset + lane.width / 2 for lane in road.lanes)
    return (lo, hi) if segment.start_node == "junction" else (-hi, -lo)


@pytest.mark.parametrize("angle,forward,backward,rotation", [
    (30, 2, 2, 0), (30, 4, 4, 20), (60, 2, 1, 50), (90, 1, 1, 0),
])
def test_crossing_band_and_lamps_clear_other_roads(angle, forward, backward, rotation):
    network, axes = skew_graph(angle, forward, backward, rotation)
    editor = Editor(network)
    crossings = crosswalk_items(editor)
    junction = junction_items(editor)[0]
    assert len(crossings) == len(junction["signals"]) == len(junction["pedSignals"]) == 4
    for crossing in crossings:
        segment = network.segments[crossing["segmentId"]]
        axis = axes[segment.id]
        lo, hi = curb_bounds(network, segment)
        first, last = crossing["points"]
        across = last[0] - first[0], last[1] - first[1]
        assert across[0] * axis[0] + across[1] * axis[1] == pytest.approx(0, abs=1e-6)
        assert math.dist(first, last) == pytest.approx(hi - lo)
        for point in crossing["landings"]:
            offset = signed_offset(point, axis)
            assert lo - 2.5 < offset < lo or hi < offset < hi + 2.5

        pole = next(signal["point"] for signal in junction["signals"] if signal["segmentId"] == segment.id)
        assert hi < signed_offset(pole, axis) < hi + 2.5
        corners = [(point[0] + sign * axis[0] * crossing["halfWidth"],
                    point[1] + sign * axis[1] * crossing["halfWidth"])
                   for point in crossing["landings"] for sign in (-1, 1)]
        for other_id, other_axis in axes.items():
            if other_id == segment.id:
                continue
            other_lo, other_hi = curb_bounds(network, network.segments[other_id])
            for point in [*corners, pole]:
                along = point[0] * other_axis[0] + point[1] * other_axis[1]
                if along <= 0:
                    continue  # the opposite arm extends away from this landing
                offset = signed_offset(point, other_axis)
                assert offset <= other_lo - 2.5 or offset >= other_hi + 2.5


def test_compiled_crossings_and_live_lamps_use_the_editor_layout(tmp_path):
    from sim.intersection import Intersection
    from web.geometry import network_geometry

    network, _ = skew_graph()
    editor = Editor(network)
    preview = junction_items(editor)[0]
    crossings = crosswalk_items(editor)
    output = export_network(network, tmp_path)
    compiled = network_geometry(Intersection(output["net"], "junction"), editor_graph=network.to_dict())
    poles = [signal["point"] for signal in compiled["signals"] if signal["point"]]
    assert len(poles) == 4
    assert {tuple(point) for point in poles} == {
        tuple(round(value, 2) for value in signal["point"]) for signal in preview["signals"]}
    for crossing in crossings:
        assert any(lane["kind"] == "crossing" and lane["shape"] == crossing["points"]
                   for lane in compiled["lanes"])
        assert any(signal["points"] == crossing["landings"] for signal in compiled["ped_signals"])
    root = ET.parse(output["net"]).getroot()
    compiled_crossings = [edge.find("lane") for edge in root.findall("edge")
                          if edge.get("function") == "crossing"]
    assert len(compiled_crossings) == 4
    for crossing in crossings:
        assert any(all(math.dist(a, b) < .02 for a, b in zip(
            [tuple(map(float, position.split(",")[:2])) for position in lane.get("shape").split()],
            crossing["landings"])) for lane in compiled_crossings)


def test_vehicles_stop_before_the_crossing_on_red_and_pass_on_green(tmp_path):
    from roads.sumo_export import _edge_lane_rows
    from sim.sumo_api import sumolib, traci

    network, _ = skew_graph()
    output = export_network(network, tmp_path)
    rows = _edge_lane_rows(network)[0]
    incoming = next(row for row in rows if row["to"] == "junction")
    outgoing = next(row for row in rows if row["from"] == "junction"
                    and row["segment"].id != incoming["segment"].id)
    crossing = next(item for item in crosswalk_items(Editor(network))
                    if item["segmentId"] == incoming["segment"].id)
    midpoint = tuple((a + b) / 2 for a, b in zip(*crossing["points"]))
    axis = crossing["axis"]
    traci.start([sumolib.checkBinary("sumo"), "-n", output["net"],
                 "--no-step-log", "true", "--no-warnings", "true", "--step-length", ".2"])
    try:
        length = len(traci.trafficlight.getRedYellowGreenState("junction"))
        traci.trafficlight.setRedYellowGreenState("junction", "r" * length)
        traci.route.add("through", [incoming["id"], outgoing["id"]])
        traci.vehicle.add("test-car", "through", departLane="1")
        for _ in range(200):
            traci.simulationStep()
        assert traci.vehicle.getSpeed("test-car") < .01
        front = traci.vehicle.getPosition("test-car")
        distance = (front[0] - midpoint[0]) * axis[0] + (front[1] - midpoint[1]) * axis[1]
        assert distance > crossing["halfWidth"] + 1.0
        traci.trafficlight.setRedYellowGreenState("junction", "G" * length)
        for _ in range(400):
            traci.simulationStep()
            if "test-car" not in traci.vehicle.getIDList():
                break
        assert "test-car" not in traci.vehicle.getIDList()
        assert traci.simulation.getStartingTeleportNumber() == 0
    finally:
        traci.close()
