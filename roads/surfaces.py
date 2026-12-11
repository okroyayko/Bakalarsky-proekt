"""One carriageway/curb outline for editor previews and running networks."""
from __future__ import annotations

import math

from roads.geometry import bezier_length, infinite_line_intersection, polyline_offset, sample_bezier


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
        junctions.append({"nodeId": node.id, "surface": _outline(node.point, arms),
                          "sidewalkSurface": _outline(node.point, arms, True)})
    roads = []
    for key, segment in network.segments.items():
        road = network.road_types[segment.road_type]
        low, high = bounds[key]
        # A tiny overlap hides antialiasing seams at shared mouth planes.
        path = _trim(shapes[key], max(0, cuts.get((key, True), 0) - .15),
                     max(0, cuts.get((key, False), 0) - .15))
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
    return {"roads": roads, "junctions": junctions}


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
            handle = distance * .4
            direct = (first, (first[0] + incoming[0] * handle, first[1] + incoming[1] * handle),
                      (last[0] - outgoing[0] * handle, last[1] - outgoing[1] * handle), last)
            path = sample_bezier(direct, 32)
            if not all(_contains(poly, point) for point in path):
                tangent = (outgoing[0] + incoming[0], outgoing[1] + incoming[1])
                magnitude = math.hypot(*tangent) or 1
                tangent = tangent[0] / magnitude, tangent[1] / magnitude
                for factor in (.25, .12, .04, 0):
                    h = distance * factor
                    a = (first, (first[0] + incoming[0] * h, first[1] + incoming[1] * h),
                         (center[0] - tangent[0] * h / 2, center[1] - tangent[1] * h / 2), center)
                    b = (center, (center[0] + tangent[0] * h / 2, center[1] + tangent[1] * h / 2),
                         (last[0] - outgoing[0] * h, last[1] - outgoing[1] * h), last)
                    path = sample_bezier(a, 20)[:-1] + sample_bezier(b, 20)
                    if all(_contains(poly, point) for point in path):
                        break
            result[f"{connection.in_lane}>{connection.out_lane}"] = path
    return result
