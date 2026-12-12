"""Pure road geometry helpers. All functions use plain math and world-space points."""
from __future__ import annotations

import math
from collections.abc import Sequence

from roads.model import Point

Bezier = tuple[Point, Point, Point, Point]


def bezier_point(curve: Bezier, t: float) -> Point:
    t = min(1.0, max(0.0, t))
    u = 1.0 - t
    return tuple(u**3 * curve[0][i] + 3 * u**2 * t * curve[1][i]
                 + 3 * u * t**2 * curve[2][i] + t**3 * curve[3][i] for i in (0, 1))


def bezier_tangent(curve: Bezier, t: float) -> Point:
    t = min(1.0, max(0.0, t))
    u = 1.0 - t
    return tuple(3 * u**2 * (curve[1][i] - curve[0][i])
                 + 6 * u * t * (curve[2][i] - curve[1][i])
                 + 3 * t**2 * (curve[3][i] - curve[2][i]) for i in (0, 1))


def sample_bezier(curve: Bezier, count: int = 64) -> list[Point]:
    count = max(1, int(count))
    return [bezier_point(curve, index / count) for index in range(count + 1)]


def bezier_length(curve: Bezier, count: int = 64) -> float:
    points = sample_bezier(curve, count)
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def project_to_line(point: Point, start: Point, end: Point) -> tuple[float, Point, float]:
    dx, dy = end[0] - start[0], end[1] - start[1]
    square_length = dx * dx + dy * dy
    if square_length <= 1e-12:
        return 0.0, start, math.dist(point, start)
    t = min(1.0, max(0.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / square_length))
    projected = (start[0] + t * dx, start[1] + t * dy)
    return t, projected, math.dist(point, projected)


def nearest_point_on_bezier(point: Point, curve: Bezier, count: int = 64) -> tuple[float, Point, float]:
    samples = sample_bezier(curve, count)
    best: tuple[float, Point, float] = (0.0, samples[0], math.dist(point, samples[0]))
    for index, (start, end) in enumerate(zip(samples, samples[1:])):
        local_t, projected, distance = project_to_line(point, start, end)
        if distance < best[2]:
            best = ((index + local_t) / count, projected, distance)
    return best


def nearest_road_point(point: Point, curve: Bezier, low: float, high: float,
                       count: int = 64) -> tuple[float, Point, float]:
    """Hit the visible carriageway, while returning its canonical graph axis."""
    samples = sample_bezier(curve, count)
    centerline = polyline_offset(samples, (low + high) / 2)
    half_width = (high - low) / 2
    best = None
    for index, (a, b) in enumerate(zip(centerline, centerline[1:])):
        local_t, _, distance = project_to_line(point, a, b)
        # Inside the road, use the centre distance only as a tie breaker.
        # This lets clicks on an outer/asymmetric lane join the actual graph.
        score = max(0.0, distance - half_width) + min(distance, half_width) * .001
        t = (index + local_t) / count
        if best is None or score < best[2]:
            best = t, bezier_point(curve, t), score
    return best


def line_intersection(a: Point, b: Point, c: Point, d: Point) -> tuple[float, float, Point] | None:
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if abs(denominator) < 1e-10:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t = (qx * sy - qy * sx) / denominator
    u = (qx * ry - qy * rx) / denominator
    # Intersections often land exactly on a sampled segment endpoint. At
    # map-scale coordinates, floating point can report t/u as 1 + 1e-16 and
    # falsely leave the roads disconnected until SUMO rebuilds the network.
    epsilon = 1e-9
    if -epsilon <= t <= 1 + epsilon and -epsilon <= u <= 1 + epsilon:
        t, u = min(1.0, max(0.0, t)), min(1.0, max(0.0, u))
        return t, u, (a[0] + t * rx, a[1] + t * ry)
    return None


def infinite_line_intersection(a: Point, direction_a: Point,
                               b: Point, direction_b: Point) -> Point | None:
    cross = direction_a[0] * direction_b[1] - direction_a[1] * direction_b[0]
    if abs(cross) < 1e-10:
        return None
    delta = b[0] - a[0], b[1] - a[1]
    t = (delta[0] * direction_b[1] - delta[1] * direction_b[0]) / cross
    return a[0] + t * direction_a[0], a[1] + t * direction_a[1]


def rounded_junction_corners(center: Point,
                             arms: Sequence[tuple[Point, float, float]],
                             max_radius: float = 12.0) -> list[Bezier]:
    """Build tangent-matched curb curves between adjacent road arms.

    Each arm is (outward tangent, half carriageway width, available length).
    The result is derived geometry; it does not add nodes or segments.
    """
    normalized = []
    for direction, half_width, length in arms:
        magnitude = math.hypot(*direction)
        if magnitude > 1e-9 and half_width > 0:
            unit = direction[0] / magnitude, direction[1] / magnitude
            normalized.append((math.atan2(unit[1], unit[0]), unit,
                               float(half_width), float(length)))
    normalized.sort(key=lambda item: item[0])
    if len(normalized) < 2:
        return []
    corners = []
    for index, first in enumerate(normalized):
        second = normalized[(index + 1) % len(normalized)]
        angle_gap = (second[0] - first[0]) % math.tau
        if abs(math.sin(angle_gap)) < 0.08:
            continue
        angle_a, direction_a, half_a, length_a = first
        angle_b, direction_b, half_b, length_b = second
        normal_a = -direction_a[1], direction_a[0]
        normal_b = -direction_b[1], direction_b[0]
        edge_a = (center[0] + normal_a[0] * half_a,
                  center[1] + normal_a[1] * half_a)
        edge_b = (center[0] - normal_b[0] * half_b,
                  center[1] - normal_b[1] * half_b)
        corner = infinite_line_intersection(edge_a, direction_a, edge_b, direction_b)
        if corner is None:
            continue
        miter = math.dist(center, corner)
        if miter > max(30.0, max(half_a, half_b) * 5):
            continue
        trim = min(max_radius, half_a, half_b, length_a * 0.25, length_b * 0.25)
        if trim <= 0.25:
            continue
        start = (corner[0] - direction_a[0] * trim,
                 corner[1] - direction_a[1] * trim)
        # Both endpoints must approach the miter from inside the junction.
        # Advancing along direction_b carries the curve past the corner and
        # draws its sidewalk through the carriageway on the second road.
        end = (corner[0] - direction_b[0] * trim,
               corner[1] - direction_b[1] * trim)
        handle = trim * 0.55
        control_1 = (start[0] + direction_a[0] * handle,
                     start[1] + direction_a[1] * handle)
        control_2 = (end[0] - direction_b[0] * handle,
                     end[1] - direction_b[1] * handle)
        corners.append((start, control_1, control_2, end))
    return corners


def bezier_intersections(first: Bezier, second: Bezier, samples: int = 64) -> list[tuple[float, float, Point]]:
    """Approximate all cubic intersections as curve parameters and world points."""
    samples = max(1, int(samples))
    first_points, second_points = sample_bezier(first, samples), sample_bezier(second, samples)
    hits: list[tuple[float, float, Point]] = []
    for i, (a, b) in enumerate(zip(first_points, first_points[1:])):
        for j, (c, d) in enumerate(zip(second_points, second_points[1:])):
            if (max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0])
                    or max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1])):
                continue
            hit = line_intersection(a, b, c, d)
            if not hit:
                continue
            ta, tb, point = hit
            t, u = (i + ta) / samples, (j + tb) / samples
            if hits and any(math.dist(point, old_point) < 0.02 for _, _, old_point in hits):
                continue
            hits.append((t, u, point))
    return hits

def polyline_offset(points: Sequence[Point], offset: float) -> list[Point]:
    if len(points) < 2:
        return list(points)
    result: list[Point] = []
    for index, point in enumerate(points):
        if index == 0:
            a, b = points[0], points[1]
            normals = [_normal(a, b)]
        elif index == len(points) - 1:
            normals = [_normal(points[-2], points[-1])]
        else:
            normals = [_normal(points[index - 1], point), _normal(point, points[index + 1])]
        nx = sum(normal[0] for normal in normals)
        ny = sum(normal[1] for normal in normals)
        length = math.hypot(nx, ny)
        if length < 1e-9:
            nx, ny, length = normals[-1][0], normals[-1][1], 1.0
        scale = offset / max(0.25, (nx * normals[-1][0] + ny * normals[-1][1]) / length)
        result.append((point[0] + nx / length * scale, point[1] + ny / length * scale))
    return result


def _normal(start: Point, end: Point) -> Point:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy) or 1.0
    return -dy / length, dx / length


def split_bezier(curve: Bezier, t: float) -> tuple[Bezier, Bezier]:
    t = min(1.0, max(0.0, t))
    def mix(a: Point, b: Point) -> Point:
        return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
    a, b, c = mix(curve[0], curve[1]), mix(curve[1], curve[2]), mix(curve[2], curve[3])
    d, e = mix(a, b), mix(b, c)
    middle = mix(d, e)
    return (curve[0], a, d, middle), (middle, e, c, curve[3])
