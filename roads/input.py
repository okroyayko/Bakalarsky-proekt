"""Translate pointer events and legacy editor JSON into road-core operations."""
from __future__ import annotations

from typing import Any

from roads.editor import Editor
from roads.model import Lane, Network, RoadType
from roads.render import junction_items, preview_item, road_items, road_node_items


def create_editor(base_network_file: str, items: list[dict[str, Any]] | None = None) -> Editor:
    """Create a fresh editable core graph from the same SUMO base map as the Canvas."""
    from web.editor_network import _read_base

    source_nodes, source_segments = _read_base(base_network_file)
    network = Network()
    node_ids: dict[tuple[float, float], str] = {}
    for point, (source_id, _kind) in source_nodes.items():
        node = network.add_node(point, node_id=f"base-node-{source_id}")
        node.flags.add("base")
        node_ids[point] = node.id
    type_ids: dict[tuple[int, int, float], str] = {}
    for index, source in enumerate(source_segments):
        road_key = source.ab, source.ba, source.speed
        road_id = type_ids.get(road_key)
        if road_id is None:
            road_id = f"base-road-{index}"
            road = RoadType(road_id, "Existing road", [], 2.5)
            for direction, count, sign in (("forward", source.ab, 1), ("backward", source.ba, -1)):
                for lane_index in range(count):
                    road.lanes.append(Lane(f"{direction}-{lane_index}",
                                           sign * (lane_index + 0.5) * 3.2, 3.2,
                                           direction, speed_limit=source.speed))
            network.road_types[road_id] = road
            type_ids[road_key] = road_id
        ids = []
        for point in (source.a, source.b):
            if point not in node_ids:
                node = network.add_node(point)
                node.flags.add("base")
                node_ids[point] = node.id
            ids.append(node_ids[point])
        start, end = source.a, source.b
        delta = ((end[0] - start[0]) / 3, (end[1] - start[1]) / 3)
        network.add_segment(ids[0], ids[1], delta, delta, road_id)
    editor = Editor(network)
    import_road_items(editor, items or [])
    return editor


def import_road_items(editor: Editor, items: list[dict[str, Any]]) -> None:
    """Load legacy Canvas roads as the initial graph, without creating undo entries."""
    type_cache: dict[tuple[int, int, float, float], RoadType] = {}
    nodes: dict[tuple[int, int], str] = {}
    imported_ids: list[str] = []
    for item in items:
        if item.get("kind") != "road":
            continue
        points = item.get("points")
        if not isinstance(points, list) or len(points) < 2:
            continue
        try:
            forward = max(0, min(4, int(item.get("lanesForward", item.get("lanes", 1)))))
            backward = max(0, min(4, int(item.get("lanesReverse", item.get("lanes", 1)))))
            sidewalk = max(0.0, min(8.0, float(item.get("sidewalkWidth", 2.5))))
            speed = float(item.get("speed", 13.89))
            coords = [tuple(map(float, point)) for point in points]
        except (TypeError, ValueError):
            continue
        key = forward, backward, sidewalk, speed
        if forward + backward == 0:
            continue
        road_type = type_cache.get(key)
        if road_type is None:
            road_type = RoadType.from_lane_counts(forward, backward, sidewalk_width=sidewalk,
                                                  speed_limit=speed)
            editor.network.road_types[road_type.id] = road_type
            type_cache[key] = road_type
        curve = item.get("bezier")
        curves = [tuple(tuple(map(float, point)) for point in curve)] if isinstance(curve, list) and len(curve) == 4 else [
            ((start[0], start[1]),
             (start[0] + (end[0] - start[0]) / 3, start[1] + (end[1] - start[1]) / 3),
             (start[0] + 2 * (end[0] - start[0]) / 3, start[1] + 2 * (end[1] - start[1]) / 3),
             (end[0], end[1])) for start, end in zip(coords, coords[1:])]
        for curve in curves:
            start, end = curve[0], curve[3]
            if start == end or forward + backward == 0:
                continue
            start_key = round(start[0] * 1000), round(start[1] * 1000)
            end_key = round(end[0] * 1000), round(end[1] * 1000)
            start_node = editor.network.nodes[nodes[start_key]] if start_key in nodes else editor.network.add_node(start)
            end_node = editor.network.nodes[nodes[end_key]] if end_key in nodes else editor.network.add_node(end)
            nodes[start_key], nodes[end_key] = start_node.id, end_node.id
            if item.get("slipLane"):
                for node in (start_node, end_node):
                    if "base" not in node.flags:
                        node.flags.add("slip_lane_merge")
            segment = editor.network.add_segment(start_node.id, end_node.id,
                                                 (curve[1][0] - start[0], curve[1][1] - start[1]),
                                                 (end[0] - curve[2][0], end[1] - curve[2][1]), road_type.id,
                                                 role="slip_lane" if item.get("slipLane") else "road")
            imported_ids.append(segment.id)
    if imported_ids:
        editor._split_crossings(imported_ids)


def dispatch_editor(editor: Editor, action: dict[str, Any]) -> dict[str, Any]:
    """Apply one browser action to an existing server-owned editor session."""
    command = action.get("type")
    mode = action.get("mode")
    if mode and mode != editor.mode:
        editor.set_mode(mode)
    if action.get("road_type"):
        editor.set_road_type(RoadType.from_dict(action["road_type"]))
    elif action.get("lanes_forward") is not None or action.get("lanes_reverse") is not None:
        forward = int(action.get("lanes_forward", 1))
        backward = int(action.get("lanes_reverse", 1))
        editor.set_road_type(RoadType.from_lane_counts(
            forward, backward, sidewalk_width=float(action.get("sidewalk_width", 2.5)),
            speed_limit=float(action.get("speed_limit", 13.89))))
    elif action.get("lane_count") is not None:
        count = int(action["lane_count"])
        direction = str(action.get("direction", "both"))
        if direction == "reverse":
            direction = "backward"
        editor.set_road_type(RoadType.standard(count, direction,
                                              sidewalk_width=float(action.get("sidewalk_width", 2.5)),
                                              speed_limit=float(action.get("speed_limit", 13.89))))
    result: dict[str, Any] = {}
    point = action.get("point")
    elevation = float(action.get("elevation", 0.0))
    if command == "import":
        import_road_items(editor, action.get("items", []))
    elif command == "reset":
        editor.history = editor.history.__class__()
        custom = [segment.id for segment in editor.network.segments.values()
                  if not editor.network.road_types[segment.road_type].id.startswith("base-")]
        for segment_id in custom:
            editor.network.remove_segment(segment_id)
        for node_id in [node_id for node_id, node in editor.network.nodes.items()
                        if not node.segment_ids and "base" not in node.flags]:
            del editor.network.nodes[node_id]
    elif command == "cancel":
        editor.cancel_pending()
    elif command == "move_node":
        node_id = str(action.get("node_id", ""))
        if not point or len(point) != 2:
            raise ValueError("Nová poloha uzla musí obsahovať súradnice x a y.")
        result["changed"] = editor.move_node(node_id, tuple(map(float, point)))
    elif command == "remove_node":
        result["changed"] = editor.remove_node(str(action.get("node_id", "")))
    elif command == "move" and point:
        preview = editor.move(tuple(map(float, point)), elevation)
        result["preview"] = preview.to_dict() if preview else None
    elif command == "click" and point:
        result["event"] = editor.click(tuple(map(float, point)), elevation,
                                       role=str(action.get("role", "road")))
    elif command == "undo":
        result["changed"] = editor.undo()
    elif command == "redo":
        result["changed"] = editor.redo()
    elif command == "mode":
        editor.set_mode(str(mode or "straight"))
    elif command != "sync":
        raise ValueError(f"Neznáma akcia editora ciest: {command}.")
    result.update({"items": road_items(editor), "preview": preview_item(editor),
                   "junctions": junction_items(editor), "phase": editor.phase,
                   "nodes": road_node_items(editor),
                   "start_snap": editor.start_snap.to_dict() if editor.start_snap else None,
                   "control_point": list(editor.control_point) if editor.control_point else None,
                   "mode": editor.mode})
    return result


def dispatch(state: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    """Compatibility helper for callers that still store editor state themselves."""
    editor = Editor.from_dict(state)
    result = dispatch_editor(editor, action)
    result["state"] = editor.to_dict()
    return result
