"""Import the existing SUMO base map as editable graph nodes and segments."""
from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from sim.sumo_api import sumolib


@dataclass
class BaseSegment:
    a: tuple[float, float]
    b: tuple[float, float]
    ab: int
    ba: int
    speed: float = 13.89
    crosswalk_a: bool = False
    crosswalk_b: bool = False


def _key(point):
    return round(float(point[0]), 3), round(float(point[1]), 3)


def _plain_crosswalk_endpoints(root, source_edges, by_id, offset):
    """Map crossings already present in the base SUMO net onto source edges."""
    crossing_nodes: dict[str, set[str]] = {}
    internal_by_node = {
        junction.get("id", ""): {lane.rsplit("_", 1)[0]
                                  for lane in junction.get("intLanes", "").split()}
        for junction in root.findall("junction")
    }
    for crossing in (edge for edge in root.findall("edge") if edge.get("function") == "crossing"):
        crossing_id = crossing.get("id", "")
        owner = next((node_id for node_id, internal_ids in internal_by_node.items()
                      if crossing_id in internal_ids), None)
        if owner is None or owner not in by_id:
            continue
        for edge_id in crossing.get("crossingEdges", "").split():
            crossing_nodes.setdefault(owner, set()).add(edge_id)

    marked: dict[tuple[tuple[float, float], tuple[float, float]], set[tuple[float, float]]] = {}
    for node_id, edge_ids in crossing_nodes.items():
        center = by_id[node_id]
        for edge_id in edge_ids:
            edge = source_edges.get(edge_id)
            if edge is None:
                continue
            start_id, end_id = edge.get("from"), edge.get("to")
            shape = edge.get("shape")
            points = ([_key((float(x) + offset[0], float(y) + offset[1]))
                       for x, y, *_ in (position.split(",") for position in shape.split())]
                      if shape else [by_id.get(start_id), by_id.get(end_id)])
            if node_id == start_id and len(points) > 1:
                neighbor = points[1]
            elif node_id == end_id and len(points) > 1:
                neighbor = points[-2]
            else:
                continue
            pair = tuple(sorted((center, neighbor)))
            marked.setdefault(pair, set()).add(center)
    return marked


def read_base_map(net_file: str):
    """Return source node metadata and directed lane counts from a SUMO net.

    If adjacent plain XML files are available, use their source geometry and
    lane counts; otherwise reconstruct the graph from non-internal SUMO edges.
    The result is deliberately renderer-independent and contains no Canvas
    coordinates or editor items.
    """
    net = sumolib.net.readNet(net_file)
    offset = (0.0, 0.0)
    root = ET.parse(net_file).getroot()
    location = root.find("location")
    if location is not None:
        value = location.get("netOffset", "0,0").split(",")
        if len(value) == 2:
            offset = float(value[0]), float(value[1])
    directory = os.path.dirname(net_file)
    node_path = os.path.join(directory, "krizovatka.nod.xml")
    edge_path = os.path.join(directory, "krizovatka.edg.xml")
    if os.path.isfile(node_path) and os.path.isfile(edge_path):
        source_nodes = ET.parse(node_path).getroot().findall("node")
        nodes = {_key((float(node.get("x")) + offset[0], float(node.get("y")) + offset[1])):
                 (node.get("id"), node.get("type", "priority"),
                  float(node.get("z", "0"))) for node in source_nodes}
        by_id = {node_id: point for point, (node_id, _kind, _z) in nodes.items()}
        source_edges = {edge.get("id"): edge for edge in ET.parse(edge_path).getroot().findall("edge")}
        crosswalk_endpoints = _plain_crosswalk_endpoints(root, source_edges, by_id, offset)
        physical = {}
        for edge in source_edges.values():
            if edge.get("function"):
                continue
            start, end = by_id.get(edge.get("from")), by_id.get(edge.get("to"))
            if start is None or end is None:
                continue
            shape = edge.get("shape")
            points = ([_key((float(x) + offset[0], float(y) + offset[1]))
                       for x, y, *_ in (position.split(",") for position in shape.split())]
                      if shape else [start, end])
            lanes = max(1, int(edge.get("numLanes", "1")))
            speed = float(edge.get("speed", "13.89"))
            for a, b in zip(points, points[1:]):
                if math.dist(a, b) < 1e-6:
                    continue
                ka, kb = sorted((a, b))
                row = physical.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": speed})
                row["ab" if (a, b) == (ka, kb) else "ba"] = max(
                    row["ab" if (a, b) == (ka, kb) else "ba"], lanes)
                row["speed"] = max(row["speed"], speed)
        return nodes, [BaseSegment(a, b, row["ab"], row["ba"], row["speed"],
                                   a in crosswalk_endpoints.get((a, b), set()),
                                   b in crosswalk_endpoints.get((a, b), set()))
                       for (a, b), row in physical.items()]

    nodes = {_key(node.getCoord()): (node.getID(), node.getType(), 0.0)
             for node in net.getNodes() if not node.getID().startswith(":")}
    physical = {}
    for edge in net.getEdges(withInternal=False):
        if edge.getFunction() or not any(edge.allows(kind) for kind in ("passenger", "bus", "truck")):
            continue
        points = [_key(point) for point in edge.getShape()]
        if len(points) < 2:
            points = [_key(edge.getFromNode().getCoord()), _key(edge.getToNode().getCoord())]
        lanes, speed = max(1, len(edge.getLanes())), float(edge.getSpeed())
        for a, b in zip(points, points[1:]):
            if math.dist(a, b) < 1e-6:
                continue
            ka, kb = sorted((a, b))
            row = physical.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": speed})
            direction = "ab" if (a, b) == (ka, kb) else "ba"
            row[direction] = max(row[direction], lanes)
            row["speed"] = max(row["speed"], speed)
    return nodes, [BaseSegment(a, b, row["ab"], row["ba"], row["speed"])
                   for (a, b), row in physical.items()]
