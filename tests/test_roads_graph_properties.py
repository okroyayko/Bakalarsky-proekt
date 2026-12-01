"""Intersection controls belong to the editable road graph."""
import pytest

from roads.model import Connection, Network, RoadType, SignalPlan
from roads.input import migrate_legacy_map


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


def test_manual_connections_override_auto_generated_connections():
    network, center = four_way_graph()
    override = Connection("s1:forward-0", "s2:backward-0", "right")
    network.set_node_connections(center.id, [override])
    assert network.connections_for_node(center.id) == [override]
    network.set_node_connections(center.id, None)
    assert network.connections_for_node(center.id) != [override]


def test_crosswalk_flags_and_signal_plan_round_trip_in_json_v2():
    network, center = four_way_graph()
    segment = next(iter(network.segments.values()))
    network.set_crosswalk(segment.id, at_start=True)
    network.set_node_type(center.id, "traffic_light")
    center.signal_plan = SignalPlan([["s1:forward-0>s2:backward-0"]], [24])
    saved = network.to_dict()
    assert saved["version"] == 2
    loaded = Network.from_dict(saved)
    assert loaded.nodes[center.id].type == "traffic_light"
    assert loaded.nodes[center.id].signal_plan.durations == [24]
    assert loaded.segments[segment.id].crosswalk_start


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


def test_invalid_node_type_and_signal_plan_are_rejected():
    with pytest.raises(ValueError, match="typ križovatky"):
        Network().add_node((0, 0)).type = "automatic"
        Network.from_dict({"nodes": [{"id": "x", "x": 0, "y": 0, "type": "automatic"}]})
    with pytest.raises(ValueError, match="vlastnú dĺžku"):
        SignalPlan([["a"], ["b"]], [20])

