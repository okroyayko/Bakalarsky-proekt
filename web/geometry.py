"""Export geometrie siete do JSON pre vykreslenie na canvase."""
import math

VEH = ("passenger", "truck", "bus", "bicycle")


def _r(v):
    return round(v, 2)


def _shape(sh):
    return [[_r(x), _r(y)] for x, y in sh]


def _point_at(shape, fraction):
    lengths = [math.dist(a, b) for a, b in zip(shape, shape[1:])]
    total = sum(lengths)
    if total <= 1e-9:
        return tuple(shape[0])
    target = min(total, max(0.0, fraction * total))
    walked = 0.0
    for (a, b), length in zip(zip(shape, shape[1:]), lengths):
        if walked + length >= target:
            t = (target - walked) / length if length else 0.0
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        walked += length
    return tuple(shape[-1])


def _blend_shapes(first, second, *, reverse_second=False):
    """Average two lane centerlines into their shared lane boundary."""
    first = list(first)
    second = list(reversed(second)) if reverse_second else list(second)
    if len(first) < 2 or len(second) < 2:
        return []
    count = max(2, min(96, max(len(first), len(second))))
    return [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            for a, b in ((_point_at(first, i / (count - 1)),
                          _point_at(second, i / (count - 1))) for i in range(count))]


def _trim_shape(shape, start_distance=0.0, end_distance=0.0):
    """Trim a polyline by metres at both ends, preserving its curve."""
    if len(shape) < 2:
        return []
    lengths = [math.dist(a, b) for a, b in zip(shape, shape[1:])]
    total = sum(lengths)
    start = max(0.0, start_distance)
    end = max(0.0, end_distance)
    if total <= start + end + 0.1:
        return []

    def at(distance):
        return _point_at(shape, distance / total)

    result = [at(start)]
    walked = 0.0
    for index, point in enumerate(shape[1:-1], 1):
        walked += lengths[index - 1]
        if start < walked < total - end:
            result.append(tuple(point))
    result.append(at(total - end))
    return result


def _road_markings(net, junction_degree=3, junction_trim=7.0):
    """Build lane separators, stopping them at the edge of each junction."""
    edges = []
    neighbors = {}
    for edge in net.getEdges(withInternal=False):
        if edge.getFunction():
            continue
        lanes = [lane for lane in edge.getLanes()
                 if any(lane.allows(kind) for kind in VEH)]
        if not lanes:
            continue
        start, end = edge.getFromNode().getID(), edge.getToNode().getID()
        row = {"from": start, "to": end,
               "lanes": [_shape(lane.getShape()) for lane in lanes]}
        edges.append(row)
        neighbors.setdefault(start, set()).add(end)
        neighbors.setdefault(end, set()).add(start)

    junctions = {node.getID() for node in net.getNodes()
                 if node.getType() == "traffic_light"}
    junctions.update(node for node, linked in neighbors.items() if len(linked) >= junction_degree)
    node_by_id = {node.getID(): node for node in net.getNodes()}
    trim_by_node = {}
    for node_id in junctions:
        node = node_by_id[node_id]
        trim = junction_trim
        get_shape, get_coord = getattr(node, "getShape", None), getattr(node, "getCoord", None)
        if get_shape and get_coord:
            shape = get_shape()
            if shape:
                center = get_coord()
                # SUMO's junction polygon includes the actual asphalt hub;
                # extend markings only to its boundary plus a short buffer.
                radius = max(math.dist(center, point) for point in shape)
                trim = max(trim, radius + 1.0)
        trim_by_node[node_id] = trim
    marks = []
    for edge in edges:
        for first, second in zip(edge["lanes"], edge["lanes"][1:]):
            shape = _trim_shape(
                _blend_shapes(first, second),
                trim_by_node.get(edge["from"], 0.0),
                trim_by_node.get(edge["to"], 0.0))
            if shape:
                marks.append({"style": "dashed", "shape": _shape(shape)})

    by_pair = {}
    for edge in edges:
        a, b = edge["from"], edge["to"]
        key = tuple(sorted((a, b)))
        by_pair.setdefault(key, []).append(edge)
    for (a, b), pair in by_pair.items():
        forward = next((edge for edge in pair if edge["from"] == a and edge["to"] == b), None)
        reverse = next((edge for edge in pair if edge["from"] == b and edge["to"] == a), None)
        if not forward or not reverse:
            continue
        # Lane order follows each edge's travel direction; the final car lane
        # is the leftmost lane on both carriageways and faces the centerline.
        shape = _blend_shapes(forward["lanes"][-1], reverse["lanes"][-1], reverse_second=True)
        if not shape:
            continue
        shape = _trim_shape(shape, trim_by_node.get(a, 0.0), trim_by_node.get(b, 0.0))
        if shape:
            marks.append({"style": "solid", "shape": _shape(shape)})
    return marks


def network_geometry(inter, *, suppress_junctions=(), editor_graph=None):
    net = inter.net
    graph_network = None
    graph_crossings = []
    graph_approaches = {}
    if editor_graph is not None:
        from roads.model import Network
        from roads.junction_layout import approach_layout
        from roads.sumo_export import _edge_lane_rows, crossing_draw_items

        graph_network = Network.from_dict(editor_graph)
        graph_crossings = crossing_draw_items(graph_network)
        for row in _edge_lane_rows(graph_network)[0]:
            if graph_network.nodes[row["to"]].type == "traffic_light":
                graph_approaches[row["id"]] = approach_layout(
                    graph_network, row["to"], row["segment"].id)

    def graph_crossing(shape):
        if len(shape) < 2:
            return None
        midpoint = ((shape[0][0] + shape[-1][0]) / 2, (shape[0][1] + shape[-1][1]) / 2)
        return next((crossing for crossing in graph_crossings
                     if math.dist(midpoint, tuple((a + b) / 2 for a, b in
                                                 zip(*crossing["landings"]))) < .05), None)

    lanes = []
    for e in net.getEdges(withInternal=True):
        f = e.getFunction()
        for ln in e.getLanes():
            if f == "walkingarea":
                kind = "walkingarea"
            elif f == "crossing":
                kind = "crossing"
            elif ln.allows("bicycle") and not any(ln.allows(c) for c in ("passenger", "truck", "bus")):
                kind = "bicycle_lane"
            elif ln.allows("bus") and not any(ln.allows(c) for c in ("passenger", "truck")):
                kind = "bus_lane"
            elif any(ln.allows(c) for c in VEH):
                kind = "road"
            elif ln.allows("pedestrian"):
                kind = "sidewalk"
            else:
                kind = "other"
            crossing = graph_crossing(ln.getShape()) if kind == "crossing" else None
            lanes.append({"id": ln.getID(), "edge": e.getID(), "kind": kind,
                          "internal": f != "", "width": _r(ln.getWidth()),
                          "round_start": f == "" and e.getFromNode().getType() == "dead_end",
                          "round_end": f == "" and e.getToNode().getType() == "dead_end",
                          "shape": crossing["points"] if crossing else _shape(ln.getShape())})

    junctions = []
    suppressed = [tuple(map(float, point)) for point in suppress_junctions]
    for n in net.getNodes():
        # SUMO describes dead-end caps as a three-point wedge that can leave a
        # thin spur beyond a rounded road end. Road and sidewalk lane strokes
        # provide their own rounded caps, so this pseudo-junction isn't needed.
        if n.getType() == "dead_end":
            continue
        if any(math.dist(n.getCoord(), point) < 0.1 for point in suppressed):
            continue
        sh = n.getShape()
        if sh and len(sh) > 2:
            junctions.append({"id": n.getID(), "shape": _shape(sh)})

    signals = []
    ped_signals = []
    # Export controlled lines and pedestrian lamps for every junction signal,
    # including automatically signalized editor intersections.
    for tls in net.getTrafficLights():
        by_lane = {}
        by_edge = {}
        for in_lane, out_lane, idx in tls.getConnections():
            if out_lane.getEdge().getFunction() == "crossing":
                shape = out_lane.getShape()
                crossing = graph_crossing(shape)
                ped_signals.append({"tls": tls.getID(), "idx": idx,
                                    "crossing": out_lane.getEdge().getID(),
                                    "shape": _shape(shape),
                                    "points": crossing["landings"] if crossing else _shape([shape[0], shape[-1]]),
                                    "width": _r(out_lane.getWidth())})
                continue
            by_lane.setdefault(in_lane.getID(), []).append(idx)
            if any(in_lane.allows(kind) for kind in VEH):
                by_edge.setdefault(in_lane.getEdge().getID(), []).append(idx)
        emitted_lamps = set()
        for lane_id, idxs in by_lane.items():
            ln = net.getLane(lane_id)
            sh = ln.getShape()
            if len(sh) < 2:
                continue
            (x1, y1), (x2, y2) = sh[-2], sh[-1]
            dx, dy = x2 - x1, y2 - y1
            d = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / d, dx / d             # kolmica na smer jazdy
            w = ln.getWidth()
            edge_id = ln.getEdge().getID()
            layout = graph_approaches.get(edge_id)
            if layout:
                # The colored control line matches the compiled stopOffset.
                delta = ((x2 - layout.stop_center[0]) * layout.stop_axis[0]
                         + (y2 - layout.stop_center[1]) * layout.stop_axis[1])
                x2 -= delta * layout.stop_axis[0]
                y2 -= delta * layout.stop_axis[1]
            lamp = None
            if edge_id in by_edge and edge_id not in emitted_lamps:
                emitted_lamps.add(edge_id)
                if layout:
                    lamp = layout.signal_point
                else:
                    # The imported base map has its sidewalks in SUMO already.
                    edge_lanes = ln.getEdge().getLanes()
                    sidewalk = next((lane for lane in edge_lanes if lane.allows("pedestrian")
                                     and not any(lane.allows(kind) for kind in VEH)), None)
                    if sidewalk:
                        lamp = sidewalk.getShape()[-1]
                    else:
                        outer = next(lane for lane in edge_lanes if any(lane.allows(kind) for kind in VEH))
                        end = outer.getShape()[-1]
                        lamp = end[0] - nx * (outer.getWidth() / 2 + .7), end[1] - ny * (outer.getWidth() / 2 + .7)
            idxs = sorted(set(idxs))
            k = len(idxs)
            for j, idx in enumerate(idxs):
                a = -w / 2 + w * j / k
                b = -w / 2 + w * (j + 1) / k
                signals.append({"tls": tls.getID(), "idx": idx, "lane": lane_id,
                                "point": _shape([lamp])[0] if lamp and j == 0 else None,
                                "indices": sorted(set(by_edge.get(edge_id, []))),
                                "p1": [_r(x2 + nx * a), _r(y2 + ny * a)],
                                "p2": [_r(x2 + nx * b), _r(y2 + ny * b)]})

    approaches = []
    for a in inter.approaches:
        ln = net.getEdge(a.edge).getLanes()[-1]
        sh = ln.getShape()
        L = ln.getLength()
        pos = max(0.0, L - 45.0)
        # bod na pruhu 45 m pred krizovatkou
        acc = 0.0
        px, py = sh[0]
        for (x1, y1), (x2, y2) in zip(sh, sh[1:]):
            seg = math.hypot(x2 - x1, y2 - y1)
            if acc + seg >= pos:
                t = (pos - acc) / seg if seg else 0
                px, py = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                break
            acc += seg
        approaches.append({"name": a.name, "edge": a.edge, "label": [_r(px), _r(py)],
                           "lanes": a.lanes})

    xmin, ymin, xmax, ymax = (min(p[0] for ln in lanes for p in ln["shape"]),
                              min(p[1] for ln in lanes for p in ln["shape"]),
                              max(p[0] for ln in lanes for p in ln["shape"]),
                              max(p[1] for ln in lanes for p in ln["shape"]))
    graph_junctions = []
    surfaces = None
    yield_signs = []
    if editor_graph is not None:
        from roads.editor import Editor
        from roads.model import Network
        from roads.render import junction_items

        editor = Editor(graph_network)
        from roads.surfaces import network_surfaces

        surfaces = network_surfaces(editor)
        rendered_junctions = junction_items(editor)
        yield_signs = [sign for item in rendered_junctions for sign in item.get("yieldSigns", [])]
        graph_junctions = [
            {"nodeId": item["nodeId"], "surface": item["surface"],
             "sidewalk_surface": item["sidewalkSurface"]}
            for item in rendered_junctions
        ]

    return {
        "tls": inter.tls_id,
        "center": [_r(inter.center[0]), _r(inter.center[1])],
        "bbox": [_r(xmin), _r(ymin), _r(xmax), _r(ymax)],
        "lanes": lanes,
        "road_markings": _road_markings(net),
        "junctions": junctions,
        "graph_junctions": graph_junctions,
        "surfaces": surfaces,
        "signals": signals,
        "ped_signals": ped_signals,
        "yield_signs": yield_signs,
        "approaches": approaches,
    }
