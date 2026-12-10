"""Compile the editable road graph directly into a SUMO network."""
from __future__ import annotations

import math
import os
import subprocess
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

from roads.geometry import polyline_offset, sample_bezier
from roads.constants import EDITOR_EDGE_PREFIX
from roads.model import Connection, Network, SignalPlan
from sim.sumo_api import sumolib


NODE_TYPE_TO_SUMO = {
    "priority": "priority",
    "right_before_left": "right_before_left",
    "stop": "priority_stop",
    "yield": "priority",
    "traffic_light": "traffic_light",
}


@lru_cache(maxsize=1)
def _signal_clearance_times() -> tuple[float, float]:
    """Use the same yellow/all-red timings as the live signal controllers."""
    from sim.config import load_config

    common = load_config(os.environ.get("SIM_CONFIG"))["controllers"]["common"]
    yellow = float(common.get("yellow", 3.0))
    all_red = float(common.get("all_red", 1.0))
    if not math.isfinite(yellow) or yellow <= 0:
        raise ValueError("Žltá fáza semafora musí mať kladnú konečnú dĺžku.")
    if not math.isfinite(all_red) or all_red < 0:
        raise ValueError("Medzifáza všetko-červená musí mať nezápornú konečnú dĺžku.")
    return yellow, all_red


def _curve(segment, network: Network):
    start = network.nodes[segment.start_node].point
    end = network.nodes[segment.end_node].point
    return (start,
            (start[0] + segment.start_direction[0], start[1] + segment.start_direction[1]),
            (end[0] - segment.end_direction[0], end[1] - segment.end_direction[1]),
            end)


def _lane_edge_id(segment_id: str, direction: str) -> str:
    return f"{segment_id}_{'f' if direction == 'forward' else 'b'}"


def _edge_lane_rows(network: Network):
    rows = []
    lane_indexes: dict[str, tuple[str, int]] = {}
    segment_edge_ids: dict[str, list[str]] = {}
    for segment in network.segments.values():
        road = network.road_types[segment.road_type]
        shape = sample_bezier(_curve(segment, network), max(8, min(96, math.ceil(
            math.dist(network.nodes[segment.start_node].point,
                      network.nodes[segment.end_node].point) / 5))))
        for direction in ("forward", "backward"):
            lanes = [lane for lane in road.lanes
                     if lane.direction == direction and lane.kind != "sidewalk"]
            if not lanes:
                continue
            lanes.sort(key=lambda lane: lane.offset, reverse=direction == "backward")
            edge_id = _lane_edge_id(segment.id, direction)
            if not road.id.startswith("base-"):
                # The demand generator uses this marker to route trips from
                # the controlled approaches into roads built in the editor.
                edge_id = f"{EDITOR_EDGE_PREFIX}{edge_id}"
            segment_edge_ids.setdefault(segment.id, []).append(edge_id)
            center_offset = sum(lane.offset for lane in lanes) / len(lanes)
            directed_shape = shape if direction == "forward" else list(reversed(shape))
            edge_offset = center_offset if direction == "forward" else -center_offset
            edge_shape = polyline_offset(directed_shape, edge_offset) if abs(edge_offset) > 1e-6 else directed_shape
            if direction == "backward":
                start_node, end_node = segment.end_node, segment.start_node
            else:
                start_node, end_node = segment.start_node, segment.end_node
            rows.append({"id": edge_id, "segment": segment, "road": road,
                         "direction": direction, "from": start_node, "to": end_node,
                         "lanes": lanes, "shape": edge_shape})
            for index, lane in enumerate(lanes):
                # SUMO inserts the generated pedestrian sidewalk at lane 0;
                # our graph lane indexes address the remaining vehicle lanes.
                lane_indexes[f"{segment.id}:{lane.id}"] = (
                    edge_id, index + int(road.sidewalk_width > 0))
    return rows, lane_indexes, segment_edge_ids


def _map_connections(network: Network, lane_indexes: dict[str, tuple[str, int]]):
    result = []
    node_connections: dict[str, list[Connection]] = {}
    for node_id in network.nodes:
        for connection in network.connections_for_node(node_id):
            if connection.in_lane not in lane_indexes or connection.out_lane not in lane_indexes:
                continue
            in_edge, in_lane = lane_indexes[connection.in_lane]
            out_edge, out_lane = lane_indexes[connection.out_lane]
            row = {"node": node_id, "from": in_edge, "to": out_edge,
                   "fromLane": str(in_lane), "toLane": str(out_lane),
                   "key": f"{connection.in_lane}>{connection.out_lane}"}
            result.append(row)
            node_connections.setdefault(node_id, []).append(connection)
    return result, node_connections


def _write_signal_plans(root: ET.Element, network: Network,
                        mapped_connections: list[dict[str, Any]]) -> None:
    by_node: dict[str, list[dict[str, Any]]] = {}
    for connection in mapped_connections:
        if network.nodes[connection["node"]].type == "traffic_light":
            by_node.setdefault(connection["node"], []).append(connection)
    for node_id, connections in by_node.items():
        plan: SignalPlan | None = network.nodes[node_id].signal_plan
        if plan is None or not plan.phases:
            continue  # Let netconvert create its safe default program.
        tl = ET.SubElement(root, "tlLogic", id=node_id, type="static", programID="0", offset="0")
        keys = [item["key"] for item in connections]
        available = set(keys)
        for index, phase in enumerate(plan.phases, start=1):
            unknown = sorted(set(phase) - available)
            if not phase or unknown:
                detail = f": {', '.join(unknown)}" if unknown else "."
                raise ValueError(f"Fáza {index} semafora uzla {node_id} nemá platné spojenia{detail}")
        green_states = ["".join("G" if key in phase else "r" for key in keys)
                        for phase in plan.phases]
        yellow_time, all_red_time = _signal_clearance_times()
        for index, (state, duration) in enumerate(zip(green_states, plan.durations)):
            following = green_states[(index + 1) % len(green_states)]
            ET.SubElement(tl, "phase", duration=f"{duration:g}", state=state)
            leaving = [i for i, current in enumerate(state) if current == "G" and following[i] != "G"]
            if not leaving:
                continue
            yellow = list(state)
            for link in leaving:
                yellow[link] = "y"
            ET.SubElement(tl, "phase", duration=f"{yellow_time:g}", state="".join(yellow))
            if all_red_time > 0:
                clearance = "".join("G" if state[i] == "G" and following[i] == "G" else "r"
                                    for i in range(len(state)))
                ET.SubElement(tl, "phase", duration=f"{all_red_time:g}", state=clearance)


def _crossings_for_graph(network: Network, edge_rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Compile crosswalk endpoints as full-width crossings across a split road.

    A graph crosswalk splits a road into two segments at its center. SUMO needs
    one crossing for each side of the split, referencing both travel directions
    on that segment. The custom shape spans the entire carriageway and sidewalks,
    so wide roads do not become several short strips.
    """
    marked: set[tuple[str, str]] = set()
    for segment in network.segments.values():
        if segment.crosswalk_start is True:
            marked.add((segment.start_node, segment.id))
        if segment.crosswalk_end is True:
            marked.add((segment.end_node, segment.id))

    # Signalized intersections get a marked pedestrian crossing on each arm.
    # Keep the crossing on the approach, outside the center of the junction.
    for node in network.nodes.values():
        if node.type == "traffic_light" and len(node.segment_ids) >= 3:
            for segment_id in node.segment_ids:
                segment = network.segments[segment_id]
                override = (segment.crosswalk_start if segment.start_node == node.id
                            else segment.crosswalk_end)
                if override is not False:
                    marked.add((node.id, segment_id))

    rows_by_segment: dict[str, list[dict[str, Any]]] = {}
    for row in edge_rows:
        rows_by_segment.setdefault(row["segment"].id, []).append(row)

    result: list[dict[str, str]] = []
    for node_id, segment_id in sorted(marked):
        segment = network.segments.get(segment_id)
        rows = rows_by_segment.get(segment_id, [])
        if segment is None or node_id not in (segment.start_node, segment.end_node) or not rows:
            continue
        road = network.road_types[segment.road_type]
        at_start = segment.start_node == node_id
        tangent = segment.start_direction if at_start else (-segment.end_direction[0], -segment.end_direction[1])
        tangent_length = math.hypot(*tangent) or 1.0
        ux, uy = tangent[0] / tangent_length, tangent[1] / tangent_length
        nx, ny = -uy, ux
        half_width = max(abs(lane.offset) + lane.width / 2 for lane in road.lanes) + road.sidewalk_width
        center = network.nodes[node_id]

        # A crossing at a junction belongs on the approach, just beyond the
        # widest neighboring arm. Degree-two crossings remain at their graph
        # position, which is how the editor places a mid-block crossing.
        setback = 0.0
        if len(center.segment_ids) >= 3:
            for other_id in center.segment_ids - {segment_id}:
                other = network.segments[other_id]
                other_vector = (other.start_direction if other.start_node == node_id
                                else (-other.end_direction[0], -other.end_direction[1]))
                other_length = math.hypot(*other_vector) or 1.0
                sine = abs(ux * other_vector[1] / other_length - uy * other_vector[0] / other_length)
                if sine < 0.15:
                    continue
                other_road = network.road_types[other.road_type]
                other_half_width = max(abs(lane.offset) + lane.width / 2
                                       for lane in other_road.lanes) + other_road.sidewalk_width
                setback = max(setback, other_half_width / sine)
            if setback:
                setback += 1.5

        cx, cy = center.x + ux * setback, center.y + uy * setback
        shape = (f"{cx - nx * half_width:.3f},{cy - ny * half_width:.3f},"
                 f"{center.elevation:.3f} "
                 f"{cx + nx * half_width:.3f},{cy + ny * half_width:.3f},"
                 f"{center.elevation:.3f}")
        result.append({"node": node_id, "edges": " ".join(row["id"] for row in rows),
                       "width": "3.00", "shape": shape})
    return result


def crossing_draw_items(network: Network) -> list[dict[str, Any]]:
    """Return the same curb-to-curb crosswalk geometry used by SUMO export."""
    edge_rows, _, _ = _edge_lane_rows(network)
    edge_segments = {row["id"]: row["segment"] for row in edge_rows}
    items = []
    for crossing in _crossings_for_graph(network, edge_rows):
        edge_id = crossing["edges"].split()[0]
        segment = edge_segments[edge_id]
        node = network.nodes[crossing["node"]]
        if segment.start_node == node.id:
            tangent = segment.start_direction
        else:
            tangent = (-segment.end_direction[0], -segment.end_direction[1])
        length = math.hypot(*tangent) or 1.0
        axis = [tangent[0] / length, tangent[1] / length]
        points = [[float(value) for value in position.split(",")[:2]]
                  for position in crossing["shape"].split()]
        items.append({"nodeId": node.id, "segmentId": segment.id,
                      "points": points, "axis": axis, "halfWidth": 1.5})
    return items


def write_plain_files(network: Network, directory: str | os.PathLike[str]) -> dict[str, str]:
    """Write node, edge and connection plain XML files from a graph."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    node_path = directory / "roads.nod.xml"
    edge_path = directory / "roads.edg.xml"
    connection_path = directory / "roads.con.xml"
    tls_path = directory / "roads.tll.xml"

    nodes = ET.Element("nodes")
    for node in network.nodes.values():
        attrs = {"id": node.id, "x": f"{node.x:.3f}", "y": f"{node.y:.3f}",
                 "z": f"{node.elevation:.3f}", "type": NODE_TYPE_TO_SUMO[node.type]}
        ET.SubElement(nodes, "node", **attrs)

    edge_rows, lane_indexes, segment_edge_ids = _edge_lane_rows(network)
    edges = ET.Element("edges")
    for row in edge_rows:
        segment, road, lanes = row["segment"], row["road"], row["lanes"]
        speed = min(lane.speed_limit for lane in lanes)
        attrs = {"id": row["id"], "from": row["from"], "to": row["to"],
                 "numLanes": str(len(lanes)), "speed": f"{speed:.3f}",
                 "spreadType": "center",
                 "shape": " ".join(
                     f"{x:.3f},{y:.3f},{(network.nodes[row['from']].elevation +
                                           (network.nodes[row['to']].elevation - network.nodes[row['from']].elevation)
                                           * index / max(1, len(row['shape']) - 1)):.3f}"
                     for index, (x, y) in enumerate(row["shape"]))}
        if road.sidewalk_width > 0:
            attrs["sidewalkWidth"] = f"{road.sidewalk_width:.2f}"
        edge = ET.SubElement(edges, "edge", **attrs)
        for index, lane in enumerate(lanes):
            allow = lane.allowed_vehicles
            if lane.kind == "bicycle":
                allow = ("bicycle",)
            elif lane.kind == "bus":
                allow = ("bus",)
            lane_attrs = {"index": str(index), "speed": f"{lane.speed_limit:.3f}",
                          "width": f"{lane.width:.2f}"}
            if allow:
                lane_attrs["allow"] = " ".join(allow)
            ET.SubElement(edge, "lane", **lane_attrs)

    mapped_connections, _ = _map_connections(network, lane_indexes)
    connections = ET.Element("connections")
    for item in mapped_connections:
        attrs = {key: item[key] for key in ("from", "to", "fromLane", "toLane")}
        signal = network.nodes[item["node"]]
        if signal.type == "traffic_light" and signal.signal_plan and signal.signal_plan.phases:
            ordered = [candidate for candidate in mapped_connections
                       if candidate["node"] == item["node"]]
            attrs.update(tl=item["node"], linkIndex=str(ordered.index(item)))
        ET.SubElement(connections, "connection", **attrs)

    for crossing in _crossings_for_graph(network, edge_rows):
        ET.SubElement(connections, "crossing", **crossing, priority="false")

    tls = ET.Element("additional")
    _write_signal_plans(tls, network, mapped_connections)
    for path, root in ((node_path, nodes), (edge_path, edges),
                       (connection_path, connections), (tls_path, tls)):
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return {"nodes": str(node_path), "edges": str(edge_path),
            "connections": str(connection_path), "tls": str(tls_path)}


def export_network(network: Network, directory: str | os.PathLike[str], *,
                   netconvert: str | None = None) -> dict[str, str]:
    """Compile graph plain XML with netconvert and return its generated paths."""
    files = write_plain_files(network, directory)
    net_path = str(Path(directory) / "roads.net.xml")
    command = [netconvert or sumolib.checkBinary("netconvert"),
               "--node-files", files["nodes"], "--edge-files", files["edges"],
               "--connection-files", files["connections"], "--tllogic-files", files["tls"],
               # Crosswalks are explicit graph data. Letting netconvert guess
               # them at every node creates surprise zebra strips at road
               # joins and can make a simple T-junction look disconnected.
               "--crossings.guess", "false", "--sidewalks.guess", "false",
               "--walkingareas", "true",
               "--no-turnarounds", "true", "--tls.default-type", "static",
               "--tls.yellow.time", "3", "--junctions.corner-detail", "5",
               "--offset.disable-normalization", "true", "-o", net_path]
    subprocess.run(command, check=True, capture_output=True, text=True)
    custom_edges = [row["id"] for row in _edge_lane_rows(network)[0]
                    if not row["road"].id.startswith("base-")]
    return {**files, "net": net_path, "custom_edges": custom_edges,
            "tls_ids": [node.id for node in network.nodes.values()
                        if node.type == "traffic_light"]}

