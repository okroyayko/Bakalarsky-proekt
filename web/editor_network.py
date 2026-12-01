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
from roads.geometry import bezier_length, sample_bezier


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
    shape: list[tuple[float, float]] | None = None
    slip_lane: bool = False

    def path(self):
        return self.shape or [self.a, self.b]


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


def _shape_lengths(shape):
    lengths = [math.dist(a, b) for a, b in zip(shape, shape[1:])]
    total = sum(lengths)
    cumulative = [0.0]
    for length in lengths:
        cumulative.append(cumulative[-1] + length)
    return lengths, cumulative, total


def _shape_project(point, shape):
    lengths, cumulative, total = _shape_lengths(shape)
    best = None
    for index, (a, b) in enumerate(zip(shape, shape[1:])):
        local, projected, distance = _project(point, a, b)
        t = (cumulative[index] + local * lengths[index]) / max(total, 1e-12)
        if best is None or distance < best[0]:
            best = distance, t, projected
    return best or (math.dist(point, shape[0]), 0.0, shape[0])


def _shape_intersections(first, second):
    lengths_a, cumulative_a, total_a = _shape_lengths(first)
    lengths_b, cumulative_b, total_b = _shape_lengths(second)
    if total_a <= 1e-9 or total_b <= 1e-9:
        return []
    hits = []
    for i, (a, b) in enumerate(zip(first, first[1:])):
        for j, (c, d) in enumerate(zip(second, second[1:])):
            hit = _intersection(a, b, c, d)
            if not hit:
                continue
            local_a, point = hit
            local_b, _, distance = _project(point, c, d)
            ta = (cumulative_a[i] + local_a * lengths_a[i]) / total_a
            tb = (cumulative_b[j] + local_b * lengths_b[j]) / total_b
            if not any(math.dist(point, old[2]) < 0.02 for old in hits):
                hits.append((ta, tb, point))
    return hits


def _shape_slice(shape, start_t, end_t):
    """Return a sub-polyline between arc-length fractions along a road shape."""
    lengths, cumulative, total = _shape_lengths(shape)
    if total <= 1e-9:
        return [shape[0], shape[-1]]

    def at(fraction):
        target = min(total, max(0.0, fraction * total))
        index = next((i for i, value in enumerate(cumulative[1:]) if value >= target), len(lengths) - 1)
        ratio = (target - cumulative[index]) / max(lengths[index], 1e-12)
        a, b = shape[index], shape[index + 1]
        return (a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio)

    result = [at(start_t)]
    result.extend(point for index, point in enumerate(shape[1:-1], 1)
                  if start_t * total < cumulative[index] < end_t * total)
    result.append(at(end_t))
    return result


def _lane_connections(directed_edges):
    """Create right-hand-drive turn connections from the geometry at each node."""
    by_node_in, by_node_out = {}, {}
    for edge in directed_edges:
        by_node_in.setdefault(edge["to"], []).append(edge)
        by_node_out.setdefault(edge["from"], []).append(edge)
    result = []
    for node in by_node_in.keys() & by_node_out.keys():
        for incoming in by_node_in[node]:
            path_in = incoming["shape"]
            if len(path_in) < 2:
                continue
            vin = path_in[-1][0] - path_in[-2][0], path_in[-1][1] - path_in[-2][1]
            for outgoing in by_node_out[node]:
                if incoming["physical"] == outgoing["physical"]:
                    continue
                path_out = outgoing["shape"]
                if len(path_out) < 2:
                    continue
                vout = path_out[1][0] - path_out[0][0], path_out[1][1] - path_out[0][1]
                angle = math.degrees(math.atan2(vin[0] * vout[1] - vin[1] * vout[0],
                                                vin[0] * vout[0] + vin[1] * vout[1]))
                if abs(angle) >= 150:
                    continue
                turn = "straight" if abs(angle) <= 30 else ("left" if angle > 0 else "right")
                in_count, out_count = incoming["lanes"], outgoing["lanes"]
                for lane in range(in_count):
                    if turn == "right" and lane != 0:
                        continue
                    if turn == "left" and lane != in_count - 1:
                        continue
                    if turn == "right":
                        target = 0
                    elif turn == "left":
                        target = out_count - 1
                    else:
                        target = round(lane * (out_count - 1) / max(in_count - 1, 1))
                    result.append({"from": incoming["id"], "to": outgoing["id"],
                                   "fromLane": lane + incoming.get("sidewalk_lanes", 0),
                                   "toLane": target + outgoing.get("sidewalk_lanes", 0)})
    return result


def _apply_lane_connection_overrides(connections, directed_edges, items):
    """Replace generated turn choices for manually selected incoming lanes."""
    for item in items:
        if item.get("kind") != "lane_connection":
            continue
        points = item.get("points") or []
        if len(points) < 2:
            raise ValueError("Spojenie pruhov musí obsahovať vstupný a výstupný bod.")
        try:
            source, target = tuple(map(float, points[0])), tuple(map(float, points[1]))
            from_lane, to_lane = int(item.get("fromLane", 0)), int(item.get("toLane", 0))
        except (TypeError, ValueError, IndexError) as error:
            raise ValueError("Spojenie pruhov obsahuje neplatné údaje.") from error
        best = None
        for incoming in directed_edges:
            if from_lane < 0 or from_lane >= incoming["lanes"]:
                continue
            source_distance, source_t, _ = _shape_project(source, incoming["shape"])
            if source_distance > 24:
                continue
            incoming_length = _shape_lengths(incoming["shape"])[2]
            distance_to_node = (1.0 - source_t) * incoming_length
            for outgoing in directed_edges:
                if incoming["to"] != outgoing["from"] or incoming["physical"] == outgoing["physical"]:
                    continue
                if to_lane < 0 or to_lane >= outgoing["lanes"]:
                    continue
                target_distance, target_t, _ = _shape_project(target, outgoing["shape"])
                if target_distance > 24:
                    continue
                outgoing_length = _shape_lengths(outgoing["shape"])[2]
                distance_from_node = target_t * outgoing_length
                # The clicks may be anywhere on their road arms; prefer the shared
                # junction nearest to both clicks instead of requiring clicks within
                # 24 m of the junction itself.
                score = (source_distance + target_distance
                         + 0.1 * (distance_to_node + distance_from_node)
                         + 0.5 * ((not incoming["id"].startswith("editorroad"))
                                  + (not outgoing["id"].startswith("editorroad"))))
                if best is None or score < best[0]:
                    best = score, incoming, outgoing
        if best is None:
            raise ValueError("Spojenie pruhov sa nenašlo. Kliknite na pruhy pri tej istej križovatke a skontrolujte ich čísla.")
        _, incoming, outgoing = best
        from_index = from_lane + incoming.get("sidewalk_lanes", 0)
        to_index = to_lane + outgoing.get("sidewalk_lanes", 0)
        connections[:] = [connection for connection in connections
                          if not (connection["from"] == incoming["id"]
                                  and connection["fromLane"] == from_index)]
        connections.append({"from": incoming["id"], "to": outgoing["id"],
                            "fromLane": from_index, "toLane": to_index})
    return connections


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
            speed = float(item.get("speed", 13.89))
            slip_lane = bool(item.get("slipLane"))
        except (TypeError, ValueError, IndexError):
            continue
        lanes = min(4, max(1, lanes))
        forward = min(4, max(0, forward))
        reverse = min(4, max(0, reverse))
        sidewalk = min(8.0, max(0.0, sidewalk))
        speed = min(70.0, max(1.0, speed))
        if "lanesForward" not in item and "lanesReverse" not in item:
            forward = reverse = lanes
        if forward + reverse == 0:
            continue
        curve = item.get("bezier")
        if isinstance(curve, list) and len(curve) == 4:
            try:
                bezier = tuple(tuple(map(float, point)) for point in curve)
                shape = [_key(point) for point in sample_bezier(
                    bezier, max(12, min(96, math.ceil(bezier_length(bezier) / 4))))]
            except (TypeError, ValueError):
                shape = coords
        else:
            shape = coords
        shape = [point for index, point in enumerate(shape)
                 if index == 0 or math.dist(shape[index - 1], point) > 0.02]
        if len(shape) >= 2 and math.dist(shape[0], shape[-1]) >= 4:
            result.append(Segment(shape[0], shape[-1], forward, reverse, speed, True,
                                  sidewalk, shape=shape, slip_lane=slip_lane))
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
                distance, _t, projection = _shape_project(point, base.path())
                if distance <= 8 and (best is None or distance < best[0]):
                    best = (distance, projection)
            if best:
                setattr(seg, attr, _key(best[1]))
                if seg.shape:
                    seg.shape[0 if attr == "a" else -1] = _key(best[1])

    signals = []
    split_markers = []
    crossing_markers = []
    for item in items:
        try:
            kind = item.get("kind")
            if kind not in ("intersection", "signal", "crossing"):
                continue
            point = item.get("point")
            if kind == "crossing":
                ends = item.get("points") or []
                if len(ends) >= 2:
                    point = ((float(ends[0][0]) + float(ends[1][0])) / 2,
                             (float(ends[0][1]) + float(ends[1][1])) / 2)
            if isinstance(point, (list, tuple)) and len(point) == 2:
                point = _key(point)
                if kind in ("intersection", "crossing"):
                    split_markers.append(point)
                if kind in ("intersection", "signal"):
                    signals.append(point)
                if kind == "crossing":
                    ends = item.get("points") or []
                    axis = item.get("axis")
                    if not axis and len(ends) >= 2:
                        dx, dy = float(ends[1][0]) - float(ends[0][0]), float(ends[1][1]) - float(ends[0][1])
                        axis = [-dy, dx]
                    width = max(0.5, 2 * float(item.get("halfWidth", 2.0)))
                    crossing_markers.append((point, axis, width))
        except (TypeError, ValueError, IndexError):
            continue

    for seg in segments:
        seg.splits = [(0.0, seg.a), (1.0, seg.b)]
    for i, first in enumerate(segments):
        for second in segments[i + 1:]:
            for t, u, point in _shape_intersections(first.path(), second.path()):
                first.splits.append((t, point))
                second.splits.append((u, point))

    # A signal near an existing junction marks that junction. A mid-block
    # signal splits the road at its position so it becomes a real SUMO node.
    existing_nodes = set(base_nodes)
    for seg in segments:
        existing_nodes.update((seg.a, seg.b))
        existing_nodes.update(_key(point) for _t, point in seg.splits)
    for point in split_markers:
        best = None
        for seg in segments:
            distance, t, projection = _shape_project(point, seg.path())
            if distance <= 12 and (best is None or distance < best[0]):
                best = (distance, seg, t, projection)
        if best:
            _, seg, t, projection = best
            seg.splits.append((t, projection))
    for point in signals:
        if existing_nodes and min(math.dist(point, node) for node in existing_nodes) <= 12:
            continue
        best = None
        for seg in segments:
            distance, t, projection = _shape_project(point, seg.path())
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
        for t, point in ordered:
            point = _key(point)
            if not compact or math.dist(compact[-1][1], point) > 0.02:
                compact.append((t, point))
        for (start_t, a), (end_t, b) in zip(compact, compact[1:]):
            if a == b:
                continue
            ka, kb = sorted((a, b))
            forward_is_ab = (a, b) == (ka, kb)
            shape = [_key(point) for point in _shape_slice(seg.path(), start_t, end_t)]
            if not forward_is_ab:
                shape.reverse()
            row = pieces.setdefault((ka, kb), {"ab": 0, "ba": 0, "speed": seg.speed, "custom": False,
                                               "sidewalk": seg.sidewalk_width, "shape": shape})
            if seg.custom or not row["custom"]:
                row["shape"] = shape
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
    marked = set()
    for point in signals:
        nearest = min(coords, key=lambda q: math.dist(point, q)) if coords else None
        if nearest is not None and math.dist(point, nearest) <= 16:
            marked.add(nearest)

    root = ET.Element("nodes")
    for point in sorted(coords):
        old = base_nodes.get(point)
        kind = old[1] if old else "priority"
        if point in marked:
            kind = "traffic_light"
        ET.SubElement(root, "node", id=ids[point], x=f"{point[0]:.3f}", y=f"{point[1]:.3f}", type=kind)

    edges = ET.Element("edges")
    serial = 0
    custom_serial = 0
    custom_edges = []
    no_sidewalk_edges = []
    directed_edges = []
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
            shape = row["shape"] if (start, end) == (a, b) else list(reversed(row["shape"]))
            if len(shape) > 2:
                attrs["shape"] = " ".join(f"{x:.3f},{y:.3f}" for x, y in shape)
            ET.SubElement(edges, "edge", **attrs)
            # ElementTree does not translate Python's from_ name to XML `from`.
            edges[-1].set("from", edges[-1].attrib.pop("from_"))
            directed_edges.append({"id": edge_id, "from": start, "to": end,
                                   "lanes": lanes, "sidewalk_lanes": int(row["sidewalk"] > 0),
                                   "physical": (a, b), "shape": shape})
    connections = _apply_lane_connection_overrides(_lane_connections(directed_edges), directed_edges, items)
    crossings = []
    for point, axis, width in crossing_markers:
        node = min(coords, key=lambda candidate: math.dist(point, candidate)) if coords else None
        if node is None or math.dist(node, point) > 16:
            continue
        if not isinstance(axis, (list, tuple)) or len(axis) != 2:
            continue
        magnitude = math.hypot(float(axis[0]), float(axis[1]))
        if magnitude <= 1e-9:
            continue
        ux, uy = float(axis[0]) / magnitude, float(axis[1]) / magnitude
        crossed_by_road = {}
        for edge in directed_edges:
            if edge["from"] != node and edge["to"] != node:
                continue
            shape = edge["shape"]
            if edge["from"] == node:
                dx, dy = shape[1][0] - shape[0][0], shape[1][1] - shape[0][1]
            else:
                dx, dy = shape[-1][0] - shape[-2][0], shape[-1][1] - shape[-2][1]
            length = math.hypot(dx, dy) or 1.0
            if abs(dx * ux + dy * uy) / length >= math.cos(math.radians(30)):
                crossed_by_road.setdefault(edge["physical"], []).append(edge["id"])
        for crossed in crossed_by_road.values():
            if crossed:
                crossings.append({"node": ids[node], "edges": " ".join(sorted(crossed)),
                                  "width": f"{width:.2f}", "priority": "false"})
    return root, edges, custom_edges, no_sidewalk_edges, connections, crossings


def build_editor_network(items, base_net_file):
    """Return a temporary SUMO network and detector file for the editor map."""
    roads = _editor_segments(items)
    if not roads:
        return None
    base_nodes, base = _read_base(base_net_file)
    nodes, edges, custom_edges, no_sidewalk_edges, connections, crossings = _build_graph(
        base_nodes, base + roads, items, base_count=len(base))
    temp_dir = tempfile.mkdtemp(prefix="krizovatka-editor-")
    node_file = os.path.join(temp_dir, "editor.nod.xml")
    edge_file = os.path.join(temp_dir, "editor.edg.xml")
    connection_file = os.path.join(temp_dir, "editor.con.xml")
    net_file = os.path.join(temp_dir, "editor.net.xml")
    det_file = os.path.join(temp_dir, "detectors.add.xml")
    ET.ElementTree(nodes).write(node_file, encoding="utf-8", xml_declaration=True)
    ET.ElementTree(edges).write(edge_file, encoding="utf-8", xml_declaration=True)
    connection_root = ET.Element("connections")
    for connection in connections:
        ET.SubElement(connection_root, "connection", **{key: str(value) for key, value in connection.items()})
    for crossing in crossings:
        ET.SubElement(connection_root, "crossing", **crossing)
    ET.ElementTree(connection_root).write(connection_file, encoding="utf-8", xml_declaration=True)
    try:
        command = [
        sumolib.checkBinary("netconvert"), "--node-files", node_file, "--edge-files", edge_file,
        "--connection-files", connection_file,
        "--crossings.guess", "true", "--sidewalks.guess", "true", "--sidewalks.guess.max-speed", "19.5",
        "--walkingareas", "true", "--no-turnarounds", "true", "--tls.default-type", "static",
        "--tls.yellow.time", "3", "--junctions.corner-detail", "5", "-o", net_file,
        ]
        if no_sidewalk_edges:
            command.extend(("--sidewalks.guess.exclude", ",".join(no_sidewalk_edges)))
        subprocess.run(command, check=True, capture_output=True, text=True)
        net = sumolib.net.readNet(net_file)
        lights = net.getTrafficLights()
        if not lights:
            raise RuntimeError("Mapa editora neobsahuje svetelnú križovatku. Pridajte križovatku alebo ponechajte základnú mapu.")
        tls = next((light for light in lights if light.getID() == "C"),
                   max(lights, key=lambda light: len(light.getConnections())))
        write_detectors(net_file, det_file, tls_id=tls.getID())
    except Exception:
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return {"directory": temp_dir, "net_file": net_file, "detectors": det_file,
            "tls_id": tls.getID(), "custom_edges": custom_edges,
            "slip_lane_nodes": [point for segment in roads if segment.slip_lane
                                for point in (segment.a, segment.b) if point not in base_nodes]}
