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


def line_intersection(a: Point, b: Point, c: Point, d: Point) -> tuple[float, float, Point] | None:
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if abs(denominator) < 1e-10:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t = (qx * sy - qy * sx) / denominator
    u = (qx * ry - qy * rx) / denominator
    if 0 <= t <= 1 and 0 <= u <= 1:
        return t, u, (a[0] + t * rx, a[1] + t * ry)
    return None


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



def bezier_intersections(first: Bezier, second: Bezier, samples: int = 64) -> list[tuple[float, float, Point]]:
    """Approximate all cubic intersections as curve parameters and world points."""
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


def bezier_intersections(first: Bezier, second: Bezier, samples: int = 64) -> list[tuple[float, float, Point]]:
    """Approximate all cubic intersections as curve parameters and world points."""
    first_points, second_points = sample_bezier(first, samples), sample_bezier(second, samples)
    hits: list[tuple[float, float, Point]] = []
    for i, (a, b) in enumerate(zip(first_points, first_points[1:])):
        for j, (c, d) in enumerate(zip(second_points, second_points[1:])):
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
