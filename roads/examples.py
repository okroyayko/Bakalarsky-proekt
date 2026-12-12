"""Editable demonstration networks built with the same tools as the canvas."""
from __future__ import annotations

import math

from roads.editor import Editor
from roads.model import RoadType
from roads.roundabout import create_roundabout


def village_network():
    """A compact village with connected blocks, two rings and crossing signals."""
    editor = Editor()

    def street(start, end, forward=1, reverse=1, speed=30):
        editor.set_road_type(RoadType.from_lane_counts(
            forward, reverse, sidewalk_width=2.5, speed_limit=speed / 3.6))
        editor.click(start, snap_radius=.1)
        result = editor.click(end, snap_radius=.1)
        if not result.get("committed"):
            raise ValueError(f"Ukážkovú cestu sa nepodarilo vytvoriť: {result}")

    street((-300, 0), (300, 0), speed=50)
    street((0, -240), (0, 240), speed=50)
    for start, end in [((-180, 0), (-180, 140)), ((-180, 140), (160, 140)),
                       ((160, 140), (160, -130)), ((160, -130), (-180, -130)),
                       ((-180, -130), (-180, 0)), ((-180, -65), (160, -65)),
                       ((160, 140), (240, 200))]:
        street(start, end)
    # A connected one-way residential loop, with a second side entrance.
    street((-90, 140), (-90, 70), 1, 0)
    street((-90, 70), (0, 70), 1, 0)
    street((0, 105), (-90, 105), 1, 0)
    create_roundabout(editor, (0, 0), 24)
    create_roundabout(editor, (160, 140), 12)

    for point in ((-180, 0), (160, 0), (0, 140), (0, -65)):
        node = min(editor.network.nodes.values(), key=lambda n: math.dist(n.point, point))
        editor.network.set_node_type(node.id, "traffic_light")
    for point in ((-95, -130), (75, 140)):
        snap = editor.snap(point, radius=.1)
        editor.toggle_crosswalk_at(snap.segment_id, point)
    editor.cancel_pending()
    return editor.network


def example_network(name):
    if name != "village":
        raise ValueError("Neznáma ukážková mapa.")
    return village_network()
