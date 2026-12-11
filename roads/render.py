"""Convert editor state to small renderer-neutral Canvas draw instructions."""
from __future__ import annotations

import math
from typing import Any

from roads.editor import Editor
from roads.geometry import bezier_length, polyline_offset, sample_bezier
from roads.junction_layout import approach_layout


def _lane_path_near_node(editor: Editor, segment, lane, at_start: bool,
                         visible_length: float = 24.0) -> list[tuple[float, float]]:
    """Return the rendered lane centerline from a junction toward its approach."""
    curve = editor.curve_for(segment)
    count = max(12, min(64, math.ceil(bezier_length(curve) / 3)))
    centerline = sample_bezier(curve, count)
    offset_line = polyline_offset(centerline, lane.offset)
    if not at_start:
        offset_line.reverse()

    result = [offset_line[0]]
    traveled = 0.0
    for point in offset_line[1:]:
        previous = result[-1]
        length = math.dist(previous, point)
        if length < 1e-9:
            continue
        if traveled + length >= visible_length:
            ratio = (visible_length - traveled) / length
            result.append((previous[0] + (point[0] - previous[0]) * ratio,
                           previous[1] + (point[1] - previous[1]) * ratio))
            break
        result.append(point)
        traveled += length
    return result


def _point_along_path(path: list[tuple[float, float]], distance: float) -> tuple[float, float]:
    traveled = 0.0
    for start, end in zip(path, path[1:]):
        length = math.dist(start, end)
        if traveled + length >= distance and length > 1e-9:
            ratio = (distance - traveled) / length
            return (start[0] + (end[0] - start[0]) * ratio,
                    start[1] + (end[1] - start[1]) * ratio)
        traveled += length
    return path[-1]


def road_items(editor: Editor, *, include_base: bool = False) -> list[dict[str, Any]]:
    items = []
    for segment in editor.network.segments.values():
        road_type = editor.network.road_types[segment.road_type]
        if not include_base and road_type.id.startswith("base-"):
            continue
        curve = editor.curve_for(segment)
        count = max(2, min(64, math.ceil(bezier_length(curve) / 8)))
        driving_lanes = [lane for lane in road_type.lanes if lane.kind in ("car", "bus", "bicycle")]
        lanes_forward = sum(lane.direction == "forward" for lane in driving_lanes)
        lanes_reverse = sum(lane.direction == "backward" for lane in driving_lanes)
        speed = sum(lane.speed_limit for lane in driving_lanes) / max(1, len(driving_lanes))
        lane_kinds_forward = [lane.kind for lane in driving_lanes if lane.direction == "forward"]
        lane_kinds_reverse = [lane.kind for lane in driving_lanes if lane.direction == "backward"]
        items.append({"kind": "road", "points": [list(point) for point in sample_bezier(curve, count)],
                      "lanes": max(lanes_forward, lanes_reverse, 1), "lanesForward": lanes_forward,
                      "lanesReverse": lanes_reverse, "sidewalkWidth": road_type.sidewalk_width,
                      "laneKindsForward": lane_kinds_forward,
                      "laneKindsReverse": lane_kinds_reverse,
                      "crosswalkStart": segment.crosswalk_start,
                      "crosswalkEnd": segment.crosswalk_end,
                      "speed": speed, "slipLane": segment.role == "slip_lane",
                      "roundabout": segment.role == "roundabout",
                      "roundStart": len(editor.network.nodes[segment.start_node].segment_ids) == 1,
                      "roundEnd": len(editor.network.nodes[segment.end_node].segment_ids) == 1,
                      "segmentId": segment.id, "structure": segment.structure,
                      "elevationStart": editor.network.nodes[segment.start_node].elevation,
                      "elevationEnd": editor.network.nodes[segment.end_node].elevation,
                      "bezier": [list(point) for point in curve]})
    return items


def preview_item(editor: Editor) -> dict[str, Any] | None:
    if editor.preview is None:
        return None
    preview = editor.preview
    return {"points": [list(point) for point in preview.points],
            "color": "#16a34a" if preview.valid else "#dc2626",
            "valid": preview.valid, "message": preview.message, "snap": preview.snap_kind}


def junction_items(editor: Editor) -> list[dict[str, Any]]:
    """Return render data for graph-derived junction hubs and rounded corners."""
    from roads.surfaces import network_surfaces

    result = []
    crossings = crosswalk_items(editor)
    patches = {item["nodeId"]: item for item in network_surfaces(editor)["junctions"]}
    for node in editor.network.nodes.values():
        incident = [editor.network.segments[segment_id] for segment_id in node.segment_ids]
        if len(incident) < 2 or not any(
                not editor.network.road_types[segment.road_type].id.startswith("base-")
                for segment in incident):
            continue
        if "slip_lane_merge" in node.flags or (
                "base" not in node.flags and any(segment.role == "slip_lane" for segment in incident)):
            # A slip lane merges into the through road without a bulbous
            # intersection island at either merge point.
            continue
        patch = patches.get(node.id)
        if patch is None:
            continue
        curves = editor.junction_corners(node.id)
        surface, sidewalk_surface = patch["surface"], patch["sidewalkSurface"]
        bend = len(incident) == 2
        lanes = []
        signals = []
        yield_signs = []
        has_ring = any(segment.role == "roundabout" for segment in incident)
        for segment in incident:
            road = editor.network.road_types[segment.road_type]
            at_start = segment.start_node == node.id
            for lane in road.lanes:
                if lane.kind not in ("car", "bus", "bicycle"):
                    continue
                incoming = ((at_start and lane.direction == "backward")
                            or (not at_start and lane.direction == "forward"))
                path = _lane_path_near_node(editor, segment, lane, at_start)
                lanes.append({"key": f"{segment.id}:{lane.id}",
                              "role": "in" if incoming else "out",
                              "point": list(_point_along_path(path, 8.0)),
                              "path": [list(point) for point in path]})
            if node.type == "traffic_light" and any(
                    lane.direction == ("backward" if at_start else "forward") for lane in road.lanes):
                layout = approach_layout(editor.network, node.id, segment.id)
                signals.append({"segmentId": segment.id, "point": list(layout.signal_point)})
            if has_ring and segment.role != "roundabout" and any(
                    lane.direction == ("backward" if at_start else "forward") for lane in road.lanes):
                layout = approach_layout(editor.network, node.id, segment.id)
                yield_signs.append({"point": list(layout.signal_point), "segmentId": segment.id})
        result.append({"nodeId": node.id, "center": [node.x, node.y], "surface": surface,
                       "bend": bend,
                       "sidewalkSurface": sidewalk_surface,
                       "corners": [[[x, y] for x, y in curve] for curve in curves],
                       "type": node.type,
                       "flags": sorted(node.flags),
                       "signals": signals,
                       "yieldSigns": yield_signs,
                       "pedSignals": [{"segmentId": crossing["segmentId"],
                                       "points": crossing["landings"]}
                                      for crossing in crossings if crossing["nodeId"] == node.id
                                      and node.type == "traffic_light"],
                       "crosswalks": [segment.id for segment in incident
                                      if segment.crosswalk_start or segment.crosswalk_end],
                       "lanes": lanes,
                       "automaticConnections": [connection.to_dict()
                                                for connection in editor.network.auto_connections(node.id)],
                       "manualConnections": node.manual_connections,
                       "connections": [connection.to_dict()
                                      for connection in editor.network.connections_for_node(node.id)]})
    return result


def road_node_items(editor: Editor) -> list[dict[str, Any]]:
    """Expose movable nodes attached only to editable roads."""
    nodes = []
    for node in editor.network.nodes.values():
        if not node.segment_ids or "base" in node.flags:
            continue
        incident = [editor.network.segments[segment_id] for segment_id in node.segment_ids]
        if any(editor.network.road_types[segment.road_type].id.startswith("base-")
               for segment in incident):
            continue
        nodes.append({"id": node.id, "point": [node.x, node.y], "degree": len(incident)})
    return nodes


def crosswalk_items(editor: Editor) -> list[dict[str, Any]]:
    """Renderer-neutral crosswalks at graph endpoints and split points."""
    from roads.sumo_export import crossing_draw_items

    return crossing_draw_items(editor.network)
