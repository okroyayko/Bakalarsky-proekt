"""Convert editor state to small renderer-neutral Canvas draw instructions."""
from __future__ import annotations

import math
from typing import Any

from roads.editor import Editor
from roads.geometry import bezier_length, sample_bezier


def road_items(editor: Editor, *, include_base: bool = False) -> list[dict[str, Any]]:
    items = []
    for segment in editor.network.segments.values():
        road_type = editor.network.road_types[segment.road_type]
        if not include_base and road_type.id.startswith("base-"):
            continue
        curve = editor.curve_for(segment)
        count = max(2, min(64, math.ceil(bezier_length(curve) / 8)))
        lanes_forward = sum(lane.kind == "car" and lane.direction == "forward" for lane in road_type.lanes)
        lanes_reverse = sum(lane.kind == "car" and lane.direction == "backward" for lane in road_type.lanes)
        items.append({"kind": "road", "points": [list(point) for point in sample_bezier(curve, count)],
                      "lanes": max(lanes_forward, lanes_reverse, 1), "lanesForward": lanes_forward,
                      "lanesReverse": lanes_reverse, "sidewalkWidth": road_type.sidewalk_width,
                      "segmentId": segment.id, "bezier": [list(point) for point in curve]})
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
    result = []
    for node in editor.network.nodes.values():
        incident = [editor.network.segments[segment_id] for segment_id in node.segment_ids]
        if len(incident) < 2 or not any(
                not editor.network.road_types[segment.road_type].id.startswith("base-")
                for segment in incident):
            continue
        curves = editor.junction_corners(node.id)
        if not curves:
            continue
        half_widths = [max((abs(lane.offset) + lane.width / 2
                            for lane in editor.network.road_types[segment.road_type].lanes), default=0.0)
                       for segment in incident]
        radius = max(half_widths, default=0.0)
        count = 24
        surface = [[node.x + radius * math.cos(math.tau * index / count),
                    node.y + radius * math.sin(math.tau * index / count)] for index in range(count)]
        result.append({"nodeId": node.id, "center": [node.x, node.y], "surface": surface,
                       "corners": [[[x, y] for x, y in curve] for curve in curves]})
    return result
