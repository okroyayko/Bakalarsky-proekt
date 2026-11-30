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
