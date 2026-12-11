"""Shared approach geometry for crossings, curbside lamps and stop lines."""
from __future__ import annotations

import math
from dataclasses import dataclass

from roads.geometry import project_to_line, sample_bezier
from roads.model import Network, Point

CROSSING_DEPTH = 3.0
CURB_CLEARANCE = 1.0
STOP_LINE_GAP = 1.5


def _outward_shape(network, node_id, segment):
    start = network.nodes[segment.start_node].point
    end = network.nodes[segment.end_node].point
    shape = sample_bezier((start,
                           (start[0] + segment.start_direction[0], start[1] + segment.start_direction[1]),
                           (end[0] - segment.end_direction[0], end[1] - segment.end_direction[1]),
                           end), 48)
    return shape if segment.start_node == node_id else list(reversed(shape))


def _bounds(network, node_id, segment):
    lanes = network.road_types[segment.road_type].lanes
    low = min(lane.offset - lane.width / 2 for lane in lanes)
    high = max(lane.offset + lane.width / 2 for lane in lanes)
    return (low, high) if segment.start_node == node_id else (-high, -low)


def _frame(shape, distance):
    for a, b in zip(shape, shape[1:]):
        length = math.dist(a, b)
        if length < 1e-9:
            continue
        if distance <= length:
            axis = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
            return (a[0] + axis[0] * distance, a[1] + axis[1] * distance), axis
        distance -= length
    a, b = shape[-2:]
    length = math.dist(a, b) or 1.0
    return b, ((b[0] - a[0]) / length, (b[1] - a[1]) / length)


@dataclass(frozen=True)
class ApproachLayout:
    axis: Point
    center: Point
    curb_points: tuple[Point, Point]
    landings: tuple[Point, Point]
    signal_point: Point
    stop_center: Point
    stop_axis: Point
    setback: float


def approach_layout(network: Network, node_id: str, segment_id: str) -> ApproachLayout:
    """Place the entire crossing band beyond the overlapping approach ribbons.

    For skew junctions, the projection of this road's width onto the other
    road matters as well as that road's width. Testing both sidewalk edges
    prevents a crossing landing or lamp from ending up in another carriageway.
    """
    node = network.nodes[node_id]
    segment = network.segments[segment_id]
    road = network.road_types[segment.road_type]
    shape = _outward_shape(network, node_id, segment)
    _, axis = _frame(shape, 0)
    low, high = _bounds(network, node_id, segment)
    outer_low, outer_high = low - road.sidewalk_width, high + road.sidewalk_width
    setback = 0.0
    others = []
    if len(node.segment_ids) >= 3:
        for other_id in sorted(node.segment_ids - {segment_id}):
            other = network.segments[other_id]
            other_road = network.road_types[other.road_type]
            other_shape = _outward_shape(network, node_id, other)
            _, other_axis = _frame(other_shape, 0)
            other_low, other_high = _bounds(network, node_id, other)
            other_low -= other_road.sidewalk_width + CURB_CLEARANCE
            other_high += other_road.sidewalk_width + CURB_CLEARANCE
            others.append((other_shape, other_low, other_high))
            sine = other_axis[0] * axis[1] - other_axis[1] * axis[0]
            if abs(sine) < 1e-5:
                continue  # collinear arms extend away from this approach
            cosine = other_axis[0] * axis[0] + other_axis[1] * axis[1]
            boundary = other_high if sine > 0 else -other_low
            transverse = min(math.copysign(1, sine) * offset * cosine
                             for offset in (outer_low, outer_high))
            setback = max(setback, (boundary - transverse) / abs(sine) + CROSSING_DEPTH / 2)

    # Curved approaches use their local tangent. Move the band farther along
    # the curve if its sidewalk corners still overlap another arm.
    length = sum(math.dist(a, b) for a, b in zip(shape, shape[1:]))
    setback = min(setback, max(0.0, length - CROSSING_DEPTH - STOP_LINE_GAP))

    def clear(distance):
        for along in (-CROSSING_DEPTH / 2, CROSSING_DEPTH / 2):
            origin, tangent = _frame(shape, max(0, distance + along))
            normal = (-tangent[1], tangent[0])
            for offset in (outer_low, outer_high):
                point = origin[0] + normal[0] * offset, origin[1] + normal[1] * offset
                for other_shape, left, right in others:
                    candidates = [(project_to_line(point, a, b), a, b)
                                  for a, b in zip(other_shape, other_shape[1:])]
                    (t, projected, separation), a, b = min(candidates, key=lambda value: value[0][2])
                    if separation > max(abs(left), abs(right)):
                        continue
                    size = math.dist(a, b) or 1.0
                    side = ((b[0] - a[0]) * (point[1] - projected[1])
                            - (b[1] - a[1]) * (point[0] - projected[0])) / size
                    if left < side < right:
                        return False
        return True

    if others:
        while setback + .5 < length - CROSSING_DEPTH - STOP_LINE_GAP and not clear(setback):
            setback += .5

    center, axis = _frame(shape, setback)
    normal = -axis[1], axis[0]

    def at(offset):
        return center[0] + normal[0] * offset, center[1] + normal[1] * offset

    landing_inset = road.sidewalk_width / 2 if road.sidewalk_width else .7
    stop_center, stop_axis = _frame(shape, setback + CROSSING_DEPTH / 2 + STOP_LINE_GAP)
    # Incoming right-hand traffic is on the positive-normal side of an
    # outward-facing arm, independent of the segment's stored orientation.
    signal_point = (stop_center[0] - stop_axis[1] * (high + landing_inset),
                    stop_center[1] + stop_axis[0] * (high + landing_inset))
    return ApproachLayout(axis, center, (at(low), at(high)),
                          (at(low - landing_inset), at(high + landing_inset)),
                          signal_point, stop_center, stop_axis, setback)
