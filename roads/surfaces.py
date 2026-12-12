"""One carriageway/curb outline for editor previews and running networks."""
from __future__ import annotations

import math

from roads.geometry import bezier_length, infinite_line_intersection, line_intersection, polyline_offset, sample_bezier


def _at(shape, distance):
    for a, b in zip(shape, shape[1:]):
        length = math.dist(a, b)
        if length < 1e-9:
            continue
        if distance <= length:
            unit = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
            return (a[0] + unit[0] * distance, a[1] + unit[1] * distance), unit
        distance -= length
    a, b = shape[-2:]
    length = math.dist(a, b) or 1
    return b, ((b[0] - a[0]) / length, (b[1] - a[1]) / length)


def _trim(shape, start, end):
    length = sum(math.dist(a, b) for a, b in zip(shape, shape[1:]))
    result = [_at(shape, start)[0]]
    walked = 0
    for a, b in zip(shape, shape[1:]):
        walked += math.dist(a, b)
        if start < walked < length - end:
            result.append(b)
    result.append(_at(shape, length - end)[0])
    return result


def _outline(center, arms, sidewalk=False):
    points = []
    for index, first in enumerate(arms):
        second = arms[(index + 1) % len(arms)]

        def edge(arm, side):
            offset = arm["bounds"][side] + ((-1 if side == 0 else 1) * arm["sidewalk"] if sidewalk else 0)
            p, u = arm["mouth"], arm["unit"]
            return (p[0] - u[1] * offset, p[1] + u[0] * offset)

        right, left, target = edge(first, 0), edge(first, 1), edge(second, 0)
        points.extend((right, left))
        u, v = first["unit"], second["unit"]
        gap = (second["angle"] - first["angle"]) % math.tau
        corner = infinite_line_intersection(left, u, target, v)
        if gap < math.pi - .02 and corner is not None:
            a = (left[0] - corner[0]) * u[0] + (left[1] - corner[1]) * u[1]
            b = (target[0] - corner[0]) * v[0] + (target[1] - corner[1]) * v[1]
            radius = min(3.0, max(0, a), max(0, b))
            if a >= 0 and b >= 0 and math.dist(corner, center) < max(first["trim"], second["trim"]) * 3:
                start = corner[0] + u[0] * radius, corner[1] + u[1] * radius
                end = corner[0] + v[0] * radius, corner[1] + v[1] * radius
                curve = (start, (start[0] - u[0] * radius * .55, start[1] - u[1] * radius * .55),
                         (end[0] - v[0] * radius * .55, end[1] - v[1] * radius * .55), end)
                points.extend(sample_bezier(curve, 10))
                points.append(target)
                continue
        # A convex outside turn is a single tangent bridge between the two
        # street edges. Never place a disk over the node: on one-way roads
        # that disk was twice the carriageway width and became a round bulb.
        handle = min(math.dist(left, target) * .55, first["trim"] + second["trim"])
        curve = (left, (left[0] - u[0] * handle, left[1] - u[1] * handle),
                 (target[0] - v[0] * handle, target[1] - v[1] * handle), target)
        points.extend(sample_bezier(curve, 16)[1:])
    return [list(point) for point in points]


def _crosses_itself(poly):
    edges = list(zip(poly, poly[1:] + poly[:1]))
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue
            hit = line_intersection(a, b, *edges[j])
            if hit and 1e-5 < hit[0] < 1 - 1e-5 and 1e-5 < hit[1] < 1 - 1e-5:
                return True
    return False


def _convex_hull(poly):
    vertices = sorted(set((round(x, 8), round(y, 8)) for x, y in poly))

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    lower, upper = [], []
    for collection, points in ((lower, vertices), (upper, reversed(vertices))):
        for point in points:
            while len(collection) > 1 and cross(collection[-2], collection[-1], point) <= 1e-8:
                collection.pop()
            collection.append(point)
    return lower[:-1] + upper[:-1]


def _beveled_hull(poly):
    """A bounded join when a very short hairpin cannot fit two curb fillets."""
    hull = _convex_hull(poly)
    result = []
    for i, point in enumerate(hull):
        previous, following = hull[i - 1], hull[(i + 1) % len(hull)]
        a, b = math.dist(point, previous), math.dist(point, following)
        trim = min(1.5, a / 4, b / 4)
        start = tuple(point[k] + (previous[k] - point[k]) * trim / a for k in (0, 1))
        end = tuple(point[k] + (following[k] - point[k]) * trim / b for k in (0, 1))
        curve = (start, tuple(start[k] + (point[k] - start[k]) * 2 / 3 for k in (0, 1)),
                 tuple(end[k] + (point[k] - end[k]) * 2 / 3 for k in (0, 1)), end)
        result.extend([list(p) for p in sample_bezier(curve, 6)])
    return result


def _roundabout_outline(center, arms, ring_keys, sidewalk=False):
    """Join a ring without squeezing the full-width approach into its arcs.

    Tiny ring arcs have mouths closer together than the approach is wide.
    An ordinary three-arm fillet then folds the approach edges inwards.
    Keep the entire approach ribbon up to the ring axis and bridge its
    outside corners to the ring mouths. The shared island clips the inside.
    """
    points = _outline(center, arms, sidewalk)
    for arm in arms:
        if arm["key"] in ring_keys:
            continue
        length = sum(math.dist(a, b) for a, b in zip(arm["path"], arm["path"][1:]))
        ribbon = _trim(arm["path"], 0, max(0, length - arm["trim"]))
        for side in (0, 1):
            offset = arm["bounds"][side]
            if sidewalk:
                offset += (-1 if side == 0 else 1) * arm["sidewalk"]
            points.extend(polyline_offset(ribbon, offset))
    return [list(point) for point in _convex_hull(points)]


def network_surfaces(editor):
    network = editor.network
    shapes, bounds, lengths = {}, {}, {}
    for key, segment in network.segments.items():
        curve = editor.curve_for(segment)
        length = bezier_length(curve)
        shapes[key] = sample_bezier(curve, max(16, min(160, math.ceil(length / 2))))
        lengths[key] = length
        road = network.road_types[segment.road_type]
        bounds[key] = (min(lane.offset - lane.width / 2 for lane in road.lanes),
                       max(lane.offset + lane.width / 2 for lane in road.lanes))
    cuts, junctions = {}, []
    for node in network.nodes.values():
        if len(node.segment_ids) < 2:
            continue
        arms = []
        for key in node.segment_ids:
            segment = network.segments[key]
            start = segment.start_node == node.id
            path = shapes[key] if start else list(reversed(shapes[key]))
            tangent = editor._outward(node.id, segment)
            magnitude = math.hypot(*tangent) or 1
            unit = tangent[0] / magnitude, tangent[1] / magnitude
            low, high = bounds[key] if start else (-bounds[key][1], -bounds[key][0])
            arms.append({"key": key, "start": start, "path": path, "initial": unit,
                         "angle": math.atan2(unit[1], unit[0]), "bounds": (low, high),
                         "sidewalk": network.road_types[segment.road_type].sidewalk_width})
        arms.sort(key=lambda arm: arm["angle"])
        if len(arms) == 2:
            a, b = arms
            dot = sum(x * y for x, y in zip(a["initial"], b["initial"]))
            if dot < -.999 and abs(a["bounds"][0] + b["bounds"][1]) < .02 and abs(a["bounds"][1] + b["bounds"][0]) < .02:
                continue  # ordinary subdivision / tangent-continuous curve
        for arm in arms:
            arm["wanted"] = max(3.0, max(abs(value) for value in arm["bounds"]) + arm["sidewalk"] + 2)
        # Acute arms overlap much farther along the road. Their mouths must
        # lie beyond the outer curb miter, including both streets' widths.
        for index, first in enumerate(arms):
            second = arms[(index + 1) % len(arms)]
            gap = (second["angle"] - first["angle"]) % math.tau
            if not .02 < gap < math.pi - .02:
                continue
            u, v = first["initial"], second["initial"]
            a = first["bounds"][1] + first["sidewalk"]
            b = second["bounds"][0] - second["sidewalk"]
            corner = infinite_line_intersection((node.x - u[1] * a, node.y + u[0] * a), u,
                                                (node.x - v[1] * b, node.y + v[0] * b), v)
            if corner:
                for arm in (first, second):
                    axis = arm["initial"]
                    along = (corner[0] - node.x) * axis[0] + (corner[1] - node.y) * axis[1]
                    arm["wanted"] = max(arm["wanted"], along + 3)
        for arm in arms:
            arm["trim"] = min(arm["wanted"], lengths[arm["key"]] * .38)
            arm["mouth"], arm["unit"] = _at(arm["path"], arm["trim"])
            cuts[arm["key"], arm["start"]] = arm["trim"]
        ring_keys = {arm["key"] for arm in arms if network.segments[arm["key"]].role == "roundabout"}
        if ring_keys:
            surface = _roundabout_outline(node.point, arms, ring_keys)
            curb = _roundabout_outline(node.point, arms, ring_keys, True)
        else:
            surface, curb = _outline(node.point, arms), _outline(node.point, arms, True)
            if _crosses_itself(surface) or _crosses_itself(curb):
                surface, curb = _beveled_hull(surface), _beveled_hull(curb)
        junctions.append({"nodeId": node.id, "surface": surface, "sidewalkSurface": curb})
    roads = []
    for key, segment in network.segments.items():
        road = network.road_types[segment.road_type]
        low, high = bounds[key]
        # A tiny overlap hides antialiasing seams at shared mouth planes.
        path = _trim(shapes[key], max(0, cuts.get((key, True), 0) - .15),
                     max(0, cuts.get((key, False), 0) - .15))
        # Consecutive curved segments share a tangent; overlap their butt
        # caps slightly so a ring never shows radial antialiasing cracks.
        for at_start in (True, False):
            node_id = segment.start_node if at_start else segment.end_node
            if len(network.nodes[node_id].segment_ids) <= 1 or cuts.get((key, at_start), 0):
                continue
            a, b = (path[0], path[1]) if at_start else (path[-1], path[-2])
            distance = math.dist(a, b) or 1
            extended = (a[0] + (a[0] - b[0]) * .25 / distance,
                        a[1] + (a[1] - b[1]) * .25 / distance)
            path[0 if at_start else -1] = extended
        centered = polyline_offset(path, (low + high) / 2)
        roads.append({"segmentId": key, "shape": [list(point) for point in centered],
                      "startMouth": _at(shapes[key], cuts.get((key, True), 0)),
                      "endMouth": _at(list(reversed(shapes[key])), cuts.get((key, False), 0)),
                      "width": high - low, "sidewalkWidth": road.sidewalk_width,
                      "lanesForward": sum(lane.direction == "forward" for lane in road.lanes),
                      "lanesReverse": sum(lane.direction == "backward" for lane in road.lanes),
                      "specialLanes": [{"kind": lane.kind, "offset": lane.offset - (low + high) / 2}
                                       for lane in road.lanes if lane.kind in ("bus", "bicycle")],
                      "round_start": len(network.nodes[segment.start_node].segment_ids) == 1,
                      "round_end": len(network.nodes[segment.end_node].segment_ids) == 1})
    from roads.roundabout import roundabout_loops

    islands = []
    for loop in roundabout_loops(network):
        curb, grass = [], []
        for key in loop:
            # Ring direction is CCW, so the positive normal is the island.
            high = bounds[key][1]
            curb.extend(polyline_offset(shapes[key], high)[:-1])
            grass.extend(polyline_offset(shapes[key], high + .5)[:-1])
        islands.append({"curb": [list(point) for point in curb],
                        "grass": [list(point) for point in grass]})
    return {"roads": roads, "junctions": junctions, "islands": islands}


def _contains(poly, point):
    from roads.geometry import project_to_line

    inside = False
    x, y = point
    for a, b in zip(poly, poly[1:] + poly[:1]):
        if project_to_line(point, a, b)[2] < .035:
            return True
        if (a[1] > y) != (b[1] > y) and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]):
            inside = not inside
    return inside


def _interior_route(first, last, poly, holes, paved):
    """Find a visible path around concave curbs instead of crossing grass.

    A junction's area centroid need not be visible from every lane mouth.
    Visibility edges are checked at every polygon boundary, including the
    central islands, so a failed cubic never becomes an unchecked fallback.
    """
    import heapq

    def visible(a, b):
        crossings = [0.0, 1.0]
        for boundary in [poly, *holes]:
            for c, d in zip(boundary, boundary[1:] + boundary[:1]):
                hit = line_intersection(a, b, c, d)
                if hit:
                    crossings.append(hit[0])
        crossings.sort()
        return all(paved((a[0] + (b[0] - a[0]) * ((lo + hi) / 2),
                          a[1] + (b[1] - a[1]) * ((lo + hi) / 2)))
                   for lo, hi in zip(crossings, crossings[1:]) if hi - lo > 1e-7)

    candidates = [first, last]
    for boundary_index, boundary in enumerate([poly, *holes]):
        area = sum(a[0] * b[1] - a[1] * b[0]
                   for a, b in zip(boundary, boundary[1:] + boundary[:1]))
        sign = (1 if area >= 0 else -1) * (1 if boundary_index == 0 else -1)
        for i, point in enumerate(boundary):
            previous, following = boundary[i - 1], boundary[(i + 1) % len(boundary)]
            a, b = math.dist(previous, point), math.dist(point, following)
            if min(a, b) < 1e-7:
                continue
            normal = (sign * (-(point[1] - previous[1]) / a - (following[1] - point[1]) / b),
                      sign * ((point[0] - previous[0]) / a + (following[0] - point[0]) / b))
            magnitude = math.hypot(*normal) or 1
            for inset in (.8, .04):
                trial = (point[0] + normal[0] * inset / magnitude,
                         point[1] + normal[1] * inset / magnitude)
                if paved(trial):
                    candidates.append(trial)
                    break
    pending = [(0.0, 0)]
    costs, previous, closed = {0: 0.0}, {}, set()
    while pending:
        cost, index = heapq.heappop(pending)
        if index in closed:
            continue
        closed.add(index)
        if index == 1:
            route = [last]
            while index:
                index = previous[index]
                route.append(candidates[index])
            return list(reversed(route))
        for target, point in enumerate(candidates):
            distance = cost + math.dist(candidates[index], point)
            if target not in closed and distance < costs.get(target, math.inf) and visible(candidates[index], point):
                costs[target], previous[target] = distance, index
                heapq.heappush(pending, (distance, target))
    return []


def _smooth_route(route, paved):
    result = [route[0]]
    for i, point in enumerate(route[1:-1], 1):
        previous, following = route[i - 1], route[i + 1]
        a, b = math.dist(previous, point), math.dist(point, following)
        if min(a, b) < 1e-7:
            continue
        for radius in (min(3, a / 3, b / 3), .25, 0):
            radius = min(radius, a / 3, b / 3)
            start = tuple(point[k] + (previous[k] - point[k]) * radius / a for k in (0, 1))
            end = tuple(point[k] + (following[k] - point[k]) * radius / b for k in (0, 1))
            curve = (start, tuple(start[k] + (point[k] - start[k]) * 2 / 3 for k in (0, 1)),
                     tuple(end[k] + (point[k] - end[k]) * 2 / 3 for k in (0, 1)), end)
            samples = sample_bezier(curve, 10)
            if all(paved(p) for p in samples):
                result.extend(samples)
                break
    result.append(route[-1])
    return result


def connection_paths(network, surfaces):
    """Keep generated vehicle turns inside the same paved junction outline."""
    roads = {road["segmentId"]: road for road in surfaces["roads"]}
    patches = {patch["nodeId"]: patch["surface"] for patch in surfaces["junctions"]}
    lane_lookup = {f"{segment.id}:{lane.id}": (segment, lane)
                   for segment in network.segments.values()
                   for lane in network.road_types[segment.road_type].lanes}
    result = {}
    for node_id, poly in patches.items():
        # Area centroid is inside the central core of these star-shaped hubs.
        cross = [a[0] * b[1] - a[1] * b[0] for a, b in zip(poly, poly[1:] + poly[:1])]
        area = sum(cross)
        center = tuple(sum((a[i] + b[i]) * value for a, b, value in
                           zip(poly, poly[1:] + poly[:1], cross)) / (3 * area)
                       for i in (0, 1)) if abs(area) > 1e-8 else network.nodes[node_id].point
        if any(network.segments[key].role == "roundabout" for key in network.nodes[node_id].segment_ids):
            center = network.nodes[node_id].point

        def paved(point):
            return _contains(poly, point) and not any(_contains(island["curb"], point)
                                                      for island in surfaces.get("islands", []))

        def endpoint(key, incoming):
            segment, lane = lane_lookup[key]
            start = segment.start_node == node_id
            origin, unit = roads[segment.id]["startMouth" if start else "endMouth"]
            offset = lane.offset if start else -lane.offset
            point = origin[0] - unit[1] * offset, origin[1] + unit[0] * offset
            return point, (-unit[0], -unit[1]) if incoming else unit

        for connection in network.connections_for_node(node_id):
            first, incoming = endpoint(connection.in_lane, True)
            last, outgoing = endpoint(connection.out_lane, False)
            distance = math.dist(first, last)
            valid = False
            for factor in (.4, .25, .12, .04, 0):
                handle = distance * factor
                direct = (first, (first[0] + incoming[0] * handle, first[1] + incoming[1] * handle),
                          (last[0] - outgoing[0] * handle, last[1] - outgoing[1] * handle), last)
                path = sample_bezier(direct, 32)
                if all(paved(point) for point in path):
                    valid = True
                    break
            if not valid:
                tangent = (outgoing[0] + incoming[0], outgoing[1] + incoming[1])
                magnitude = math.hypot(*tangent) or 1
                tangent = tangent[0] / magnitude, tangent[1] / magnitude
                for via in (network.nodes[node_id].point, center):
                    if not paved(via):
                        continue
                    for factor in (.25, .12, .04, 0):
                        h = distance * factor
                        a = (first, (first[0] + incoming[0] * h, first[1] + incoming[1] * h),
                             (via[0] - tangent[0] * h / 2, via[1] - tangent[1] * h / 2), via)
                        b = (via, (via[0] + tangent[0] * h / 2, via[1] + tangent[1] * h / 2),
                             (last[0] - outgoing[0] * h, last[1] - outgoing[1] * h), last)
                        path = sample_bezier(a, 20)[:-1] + sample_bezier(b, 20)
                        if all(paved(point) for point in path):
                            valid = True
                            break
                    if valid:
                        break
            if not valid:
                route = _interior_route(first, last, poly,
                                        [island["curb"] for island in surfaces.get("islands", [])], paved)
                if route:
                    path = _smooth_route(route, paved)
            result[f"{connection.in_lane}>{connection.out_lane}"] = path
    return result
