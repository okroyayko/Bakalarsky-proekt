"""Build a SUMO network from the base map plus roads drawn in the web editor."""
from __future__ import annotations

import math
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from network.make_detectors import write_detectors
from sim.sumo_api import sumolib


@dataclass
class Segment:
    a: tuple[float, float]
    b: tuple[float, float]
    ab: int
    ba: int
    speed: float = 13.89
    custom: bool = False
    sidewalk_width: float = 2.5
    splits: list[tuple[float, tuple[float, float]]] | None = None


def _key(p):
    return (round(float(p[0]), 3), round(float(p[1]), 3))


def _project(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    d2 = dx * dx + dy * dy
    if d2 < 1e-8:
        return 0.0, a, math.dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / d2))
    q = (a[0] + t * dx, a[1] + t * dy)
    return t, q, math.dist(p, q)


def _intersection(a, b, c, d):
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    den = rx * sy - ry * sx
    if abs(den) < 1e-8:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t = (qx * sy - qy * sx) / den
    u = (qx * ry - qy * rx) / den
    if -1e-7 <= t <= 1 + 1e-7 and -1e-7 <= u <= 1 + 1e-7:
        t = min(1.0, max(0.0, t))
        return t, (a[0] + t * rx, a[1] + t * ry)
    return None


def _read_base(net_file):
    # Plain source coordinates need the netOffset from the compiled network to
    # match the coordinates used by the canvas and SUMO lane geometry.
    net = sumolib.net.readNet(net_file)
    offset = (0.0, 0.0)
    for location in ET.parse(net_file).getroot().findall("location"):
        value = location.get("netOffset", "0,0").split(",")
        if len(value) == 2:
            offset = (float(value[0]), float(value[1]))
        break
    directory = os.path.dirname(net_file)
    node_path = os.path.join(directory, "krizovatka.nod.xml")
    edge_path = os.path.join(directory, "krizovatka.edg.xml")
    if os.path.isfile(node_path) and os.path.isfile(edge_path):
        root = ET.parse(node_path).getroot()
        nodes = {_key((float(n.get("x")) + offset[0], float(n.get("y")) + offset[1])):
                 (n.get("id"), n.get("type", "priority")) for n in root.findall("node")}
        edge_root = ET.parse(edge_path).getroot()
        by_id = {node_id: point for point, (node_id, _kind) in nodes.items()}
        physical = {}
        for edge in edge_root.findall("edge"):
            if edge.get("function"):
                continue
            start, end = by_id.get(edge.get("from")), by_id.get(edge.get("to"))
            if not start or not end:
                continue
            shape = edge.get("shape")
            if shape:
                points = [_key((float(x) + offset[0], float(y) + offset[1]))
                          for x, y in (p.split(",") for p in shape.split())]
            else:
                points = [start, end]
            lanes = max(1, int(edge.get("numLanes", "1")))
            speed = float(edge.get("speed", "13.89"))
            for a, b in zip(points, points[1:]):
                if a == b:
                    continue
                ka, kb = sorted((a, b))
                row = physical.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": speed})
                direction = "ab" if (a, b) == (ka, kb) else "ba"
                row[direction] = max(row[direction], lanes)
                row["speed"] = max(row["speed"], speed)
        return nodes, [Segment(a, b, row["ab"], row["ba"], row["speed"])
                       for (a, b), row in physical.items()]

    nodes = {_key((node.getCoord()[0], node.getCoord()[1])): (node.getID(), node.getType())
             for node in net.getNodes() if not node.getID().startswith(":")}
    physical = {}
    for edge in net.getEdges():
        if edge.getFunction() or not any(edge.allows(c) for c in ("passenger", "bus", "truck")):
            continue
        shape = [_key(p) for p in edge.getShape()]
        if len(shape) < 2:
            shape = [_key(edge.getFromNode().getCoord()), _key(edge.getToNode().getCoord())]
        lane_count = max(1, len(edge.getLanes()))
        speed = float(edge.getSpeed())
        for p, q in zip(shape, shape[1:]):
            if p == q:
                continue
            ka, kb = sorted((p, q))
            row = physical.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": speed})
            row["speed"] = max(row["speed"], speed)
            row["ab" if (p, q) == (ka, kb) else "ba"] = max(
                row["ab" if (p, q) == (ka, kb) else "ba"], lane_count
            )
    segments = [Segment(a, b, row["ab"], row["ba"], row["speed"])
                for (a, b), row in physical.items()]
    return nodes, segments


def _editor_segments(items):
    result = []
    for item in items:
        if item.get("kind") not in ("road", "rail"):
            continue
        points = item.get("points")
        if not isinstance(points, list) or len(points) < 2:
            continue
        try:
            coords = [_key(p) for p in points]
            lanes = int(item.get("lanes", 1))
            forward = int(item.get("lanesForward", lanes))
            reverse = int(item.get("lanesReverse", lanes))
            sidewalk = float(item.get("sidewalkWidth", 2.5))
        except (TypeError, ValueError, IndexError):
            continue
        lanes = min(4, max(1, lanes))
        forward = min(4, max(0, forward))
        reverse = min(4, max(0, reverse))
        sidewalk = min(8.0, max(0.0, sidewalk))
        if "lanesForward" not in item and "lanesReverse" not in item:
            forward = reverse = lanes
        if forward + reverse == 0:
            continue
        for a, b in zip(coords, coords[1:]):
            if a != b and math.dist(a, b) >= 4:
                result.append(Segment(a, b, forward, reverse, 13.89, True, sidewalk))
    return result


def _build_graph(base_nodes, segments, items, base_count=None):
    # Snap newly drawn endpoints onto nearby existing roads, then split every
    # road at crossings so SUMO sees real, connected junctions.
    base_count = len(segments) if base_count is None else base_count
    for seg in segments[base_count:]:
        for attr in ("a", "b"):
            point = getattr(seg, attr)
            best = None
            for base in segments[:base_count]:
                t, projection, distance = _project(point, base.a, base.b)
                if distance <= 8 and (best is None or distance < best[0]):
                    best = (distance, projection)
            if best:
                setattr(seg, attr, _key(best[1]))

    signals = []
    for item in items:
        try:
            if item.get("kind") not in ("intersection", "signal", "crossing"):
                continue
            point = item.get("point")
            if item.get("kind") == "crossing":
                ends = item.get("points") or []
                if len(ends) >= 2:
                    point = ((float(ends[0][0]) + float(ends[1][0])) / 2,
                             (float(ends[0][1]) + float(ends[1][1])) / 2)
            if isinstance(point, (list, tuple)) and len(point) == 2:
                signals.append(_key(point))
        except (TypeError, ValueError, IndexError):
            continue

    for seg in segments:
        seg.splits = [(0.0, seg.a), (1.0, seg.b)]
    for i, first in enumerate(segments):
        for second in segments[i + 1:]:
            hit = _intersection(first.a, first.b, second.a, second.b)
            if hit:
                t, point = hit
                u, _, _ = _project(point, second.a, second.b)
                first.splits.append((t, point))
                second.splits.append((u, point))

    # Any explicitly marked signal/intersection is snapped onto the nearest
    # segment, which also splits a segment when the marker is mid-block.
    for point in signals:
        best = None
        for seg in segments:
            t, projection, distance = _project(point, seg.a, seg.b)
            if distance <= 12 and (best is None or distance < best[0]):
                best = (distance, seg, t, projection)
        if best:
            _, seg, t, projection = best
            seg.splits.append((t, projection))

    pieces = {}
    coords = set(base_nodes)
    for seg in segments:
        ordered = sorted(seg.splits, key=lambda x: x[0])
        compact = []
        for _, point in ordered:
            point = _key(point)
            if not compact or math.dist(compact[-1], point) > 0.02:
                compact.append(point)
        for a, b in zip(compact, compact[1:]):
            if a == b:
                continue
            ka, kb = sorted((a, b))
            forward_is_ab = (a, b) == (ka, kb)
            row = pieces.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": seg.speed, "custom": False,
                                               "sidewalk": seg.sidewalk_width})
            if seg.custom:
                row["sidewalk"] = seg.sidewalk_width
            elif not row["custom"]:
                row["sidewalk"] = seg.sidewalk_width
            row["custom"] = row["custom"] or seg.custom
            row["ab" if forward_is_ab else "ba"] = max(
                row["ab" if forward_is_ab else "ba"], seg.ab if forward_is_ab else seg.ba
            )
            row["ba" if forward_is_ab else "ab"] = max(
                row["ba" if forward_is_ab else "ab"], seg.ba if forward_is_ab else seg.ab
            )
            row["speed"] = max(row["speed"], seg.speed)
            coords.update((ka, kb))

    # Reuse the original node IDs, including the main signalized node C.
    ids = {point: node_id for point, (node_id, _kind) in base_nodes.items()}
    for i, point in enumerate(sorted(coords)):
        ids.setdefault(point, f"edit_{i}")
    degree = {point: 0 for point in coords}
    for a, b in pieces:
        degree[a] += 1
        degree[b] += 1
    marked = set()
    for point in signals:
        nearest = min(coords, key=lambda q: math.dist(point, q)) if coords else None
        if nearest is not None and math.dist(point, nearest) <= 16:
            marked.add(nearest)

    root = ET.Element("nodes")
    for point in sorted(coords):
        old = base_nodes.get(point)
        kind = old[1] if old else "priority"
        if point in marked or degree[point] >= 3:
            kind = "traffic_light"
        ET.SubElement(root, "node", id=ids[point], x=f"{point[0]:.3f}", y=f"{point[1]:.3f}", type=kind)

    edges = ET.Element("edges")
    serial = 0
    custom_serial = 0
    custom_edges = []
    no_sidewalk_edges = []
    for (a, b), row in sorted(pieces.items()):
        for start, end, lanes in ((a, b, row["ab"]), (b, a, row["ba"])):
            if lanes <= 0:
                continue
            prefix = "editorroad" if row["custom"] else "road"
            edge_id = f"{prefix}_{custom_serial if row['custom'] else serial}"
            if row["custom"]:
                custom_serial += 1
                custom_edges.append(edge_id)
                if row["sidewalk"] <= 0:
                    no_sidewalk_edges.append(edge_id)
            else:
                serial += 1
            attrs = dict(id=edge_id, from_=ids[start], to=ids[end],
                         numLanes=str(lanes), speed=f"{row['speed']:.2f}")
            attrs["sidewalkWidth"] = f"{row['sidewalk']:.2f}"
            ET.SubElement(edges, "edge", **attrs)
            # ElementTree does not translate Python's from_ name to XML `from`.
            edges[-1].set("from", edges[-1].attrib.pop("from_"))
    return root, edges, custom_edges, no_sidewalk_edges


def build_editor_network(items, base_net_file):
    """Return a temporary SUMO network and detector file for the editor map."""
    roads = _editor_segments(items)
    if not roads:
        return None
    base_nodes, base = _read_base(base_net_file)
    nodes, edges, custom_edges, no_sidewalk_edges = _build_graph(base_nodes, base + roads, items, base_count=len(base))
    temp_dir = tempfile.mkdtemp(prefix="krizovatka-editor-")
    node_file = os.path.join(temp_dir, "editor.nod.xml")
    edge_file = os.path.join(temp_dir, "editor.edg.xml")
    net_file = os.path.join(temp_dir, "editor.net.xml")
    det_file = os.path.join(temp_dir, "detectors.add.xml")
    ET.ElementTree(nodes).write(node_file, encoding="utf-8", xml_declaration=True)
    ET.ElementTree(edges).write(edge_file, encoding="utf-8", xml_declaration=True)
    try:
        command = [
        sumolib.checkBinary("netconvert"), "--node-files", node_file, "--edge-files", edge_file,
        "--crossings.guess", "true", "--sidewalks.guess", "true", "--sidewalks.guess.max-speed", "19.5",
        "--walkingareas", "true", "--no-turnarounds", "true", "--tls.default-type", "static",
        "--tls.guess-signals", "true",
        "--tls.yellow.time", "3", "--junctions.corner-detail", "5", "-o", net_file,
        ]
        if no_sidewalk_edges:
            command.extend(("--sidewalks.guess.exclude", ",".join(no_sidewalk_edges)))
        subprocess.run(command, check=True, capture_output=True, text=True)
        net = sumolib.net.readNet(net_file)
        lights = net.getTrafficLights()
        if not lights:
            raise RuntimeError("Редакторська карта не має світлофорного перехрестя. Додай перехрестя або залиш базову мапу.")
        tls = next((light for light in lights if light.getID() == "C"),
                   max(lights, key=lambda light: len(light.getConnections())))
        write_detectors(net_file, det_file, tls_id=tls.getID())
    except Exception:
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return {"directory": temp_dir, "net_file": net_file, "detectors": det_file,
            "tls_id": tls.getID(), "custom_edges": custom_edges}
