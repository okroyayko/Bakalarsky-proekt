"""Translate pointer events and legacy editor JSON into road-core operations."""
from __future__ import annotations

import copy
import math
from typing import Any

from roads import config
from roads.commands import NetworkSnapshotCommand
from roads.editor import Editor
from roads.model import DRIVING_LANE_KINDS, Lane, Network, RoadType, SignalPlan
from roads.render import crosswalk_items, junction_items, preview_item, road_items, road_node_items
from roads.geometry import sample_bezier


def create_editor(base_network_file: str, items: list[dict[str, Any]] | None = None) -> Editor:
    """Create a fresh editable core graph from the same SUMO base map as the Canvas."""
    from roads.sumo_import import read_base_map

    source_nodes, source_segments = read_base_map(base_network_file)
    network = Network()
    node_ids: dict[tuple[float, float], str] = {}
    for point, (source_id, source_type, elevation) in source_nodes.items():
        # The editor currently runs on a single flat level.
        node = network.add_node(point, 0.0, node_id=f"base-node-{source_id}")
        if source_type == "traffic_light":
            node.type = "traffic_light"
        elif source_type in ("priority_stop", "allway_stop"):
            node.type = "stop"
        elif source_type == "right_before_left":
            node.type = "right_before_left"
        node.flags.add("base")
        node_ids[point] = node.id
    type_ids: dict[tuple[int, int, float], str] = {}
    for index, source in enumerate(source_segments):
        road_key = source.ab, source.ba, source.speed
        road_id = type_ids.get(road_key)
        if road_id is None:
            road_id = f"base-road-{index}"
            road = RoadType(road_id, "Existing road", [], 2.5)
            for direction, count, sign in (("forward", source.ab, -1), ("backward", source.ba, 1)):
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
        segment = network.add_segment(ids[0], ids[1], delta, delta, road_id)
        # A missing imported SUMO crossing means "use the editor's junction
        # default", not an explicit user choice to disable a crossing.
        segment.crosswalk_start = True if source.crosswalk_a else None
        segment.crosswalk_end = True if source.crosswalk_b else None
    editor = Editor(network)
    import_road_items(editor, items or [])
    import_legacy_controls(editor, items or [])
    return editor


def _record_graph_change(editor: Editor, name: str, before: dict[str, Any]) -> None:
    after = editor.network.to_dict()
    if before != after:
        editor.history.execute(NetworkSnapshotCommand.between(name, before, after), editor.network)


def flatten_network(network: Network) -> Network:
    """Normalize a saved graph to the editor's current single-level mode."""
    for node in network.nodes.values():
        node.elevation = 0.0
    for segment in network.segments.values():
        segment.structure = "ground"

    # Bridges saved in earlier versions may have separate nodes at the same
    # screen position. Once all roads share one level, merge those endpoints.
    canonical: dict[tuple[int, int], str] = {}
    for node_id in list(network.nodes):
        node = network.nodes.get(node_id)
        if node is None:
            continue
        key = round(node.x * 1000), round(node.y * 1000)
        existing_id = canonical.get(key)
        if existing_id is None:
            canonical[key] = node_id
            continue
        existing = network.nodes[existing_id]
        existing.segment_ids.update(node.segment_ids)
        existing.flags.update(node.flags)
        if node.type == "traffic_light":
            existing.type = node.type
            existing.signal_plan = node.signal_plan
        if node.manual_connections or existing.manual_connections:
            # The merged node now has a different lane set. Drop stale lane
            # overrides and regenerate legal movements from its new topology.
            existing.manual_connections = False
            existing.connections.clear()
            existing.manual_connection_keys.clear()
        for segment_id in node.segment_ids:
            segment = network.segments[segment_id]
            if segment.start_node == node_id:
                segment.start_node = existing_id
            if segment.end_node == node_id:
                segment.end_node = existing_id
        del network.nodes[node_id]

    if network.segments:
        # Loading/undoing a map must not inject an unrelated default road
        # profile into its serialized state.
        editor = Editor(network, road_type=next(iter(network.road_types.values())))
        editor._split_crossings(list(network.segments))
    return network


def import_road_items(editor: Editor, items: list[dict[str, Any]]) -> None:
    """Load legacy Canvas roads as the initial graph, without creating undo entries."""
    type_cache: dict[tuple[int, int, float, float, str, str, bool], RoadType] = {}
    nodes: dict[tuple[int, int], str] = {}
    imported_ids: list[str] = []
    for item in items:
        if item.get("kind") != "road":
            continue
        points = item.get("points")
        if not isinstance(points, list) or len(points) < 2:
            continue
        try:
            forward = max(0, min(8, int(item.get("lanesForward", item.get("lanes", 1)))))
            backward = max(0, min(8, int(item.get("lanesReverse", item.get("lanes", 1)))))
            sidewalk = max(0.0, min(8.0, float(item.get("sidewalkWidth", 2.5))))
            speed = float(item.get("speed", 13.89))
            forward_kinds = item.get("laneKindsForward", [])
            backward_kinds = item.get("laneKindsReverse", [])
            forward_outer = str(forward_kinds[-1]) if isinstance(forward_kinds, list) and forward_kinds else "car"
            backward_outer = str(backward_kinds[-1]) if isinstance(backward_kinds, list) and backward_kinds else "car"
            if forward_outer not in DRIVING_LANE_KINDS:
                forward_outer = "car"
            if backward_outer not in DRIVING_LANE_KINDS:
                backward_outer = "car"
            coords = [tuple(map(float, point)) for point in points]
        except (TypeError, ValueError):
            continue
        is_roundabout = bool(item.get("roundabout"))
        key = forward, backward, sidewalk, speed, forward_outer, backward_outer, is_roundabout
        if forward + backward == 0:
            continue
        road_type = type_cache.get(key)
        if road_type is None:
            road_type = RoadType.from_lane_counts(forward, backward, sidewalk_width=sidewalk,
                                                  speed_limit=speed,
                                                  forward_outer_kind=forward_outer,
                                                  backward_outer_kind=backward_outer)
            if is_roundabout:
                road_type.id = "roundabout-" + road_type.id
                for lane in road_type.lanes:
                    lane.offset += forward * lane.width / 2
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
            start_snap = editor.snap(start)
            start_node = editor._materialize(start_snap, 0.0)
            end_snap = editor.snap(end)
            end_node = editor._materialize(end_snap, 0.0)
            nodes[start_key], nodes[end_key] = start_node.id, end_node.id
            if not is_roundabout and not item.get("slipLane"):
                # Legacy maps often contain a new road drawn exactly over a
                # base road. Reuse that chain instead of creating parallel
                # duplicate edges and a false five-arm junction at its end.
                from roads.geometry import project_to_line

                aligned = {}
                for existing in editor.network.segments.values():
                    if existing.role != "road":
                        continue
                    if all(project_to_line(point, start_node.point, end_node.point)[2] < .02
                           for point in sample_bezier(editor.curve_for(existing), 8)):
                        aligned.setdefault(existing.start_node, []).append((existing.end_node, existing))
                        aligned.setdefault(existing.end_node, []).append((existing.start_node, existing))
                pending, visited = [(start_node.id, [])], {start_node.id}
                reused = None
                while pending:
                    current, chain = pending.pop()
                    if current == end_node.id:
                        reused = chain
                        break
                    for target, existing in aligned.get(current, []):
                        if target not in visited:
                            visited.add(target)
                            pending.append((target, chain + [existing]))
                if reused:
                    for existing in reused:
                        a = editor.network.nodes[existing.start_node].point
                        b = editor.network.nodes[existing.end_node].point
                        same_direction = ((b[0] - a[0]) * (end[0] - start[0])
                                          + (b[1] - a[1]) * (end[1] - start[1])) >= 0
                        matched_type = road_type
                        if not same_direction:
                            matched_type = RoadType.from_lane_counts(backward, forward, sidewalk_width=sidewalk,
                                speed_limit=speed, forward_outer_kind=backward_outer,
                                backward_outer_kind=forward_outer)
                            editor.network.road_types[matched_type.id] = matched_type
                        existing.road_type = matched_type.id
                        for flag, endpoint_id in (("crosswalkStart", start_node.id), ("crosswalkEnd", end_node.id)):
                            if flag in item and endpoint_id in (existing.start_node, existing.end_node):
                                editor.network.set_crosswalk(existing.id, existing.start_node == endpoint_id, item[flag])
                        imported_ids.append(existing.id)
                    continue
            if item.get("slipLane"):
                for node in (start_node, end_node):
                    if "base" not in node.flags:
                        node.flags.add("slip_lane_merge")
            segment = editor.network.add_segment(start_node.id, end_node.id,
                                                 (curve[1][0] - start[0], curve[1][1] - start[1]),
                                                 (end[0] - curve[2][0], end[1] - curve[2][1]), road_type.id,
                                                 role=("roundabout" if is_roundabout else
                                                       "slip_lane" if item.get("slipLane") else "road"))
            if "crosswalkStart" in item:
                segment.crosswalk_start = (None if item["crosswalkStart"] is None
                                           else bool(item["crosswalkStart"]))
            if "crosswalkEnd" in item:
                segment.crosswalk_end = (None if item["crosswalkEnd"] is None
                                         else bool(item["crosswalkEnd"]))
            imported_ids.append(segment.id)
    if imported_ids:
        editor._split_crossings(imported_ids)


def import_legacy_controls(editor: Editor, items: list[dict[str, Any]]) -> None:
    """Apply old Canvas controls to the matching nodes and road endpoints."""
    network = editor.network

    def nearest_node(point: tuple[float, float], limit: float = 32.0):
        return min((node for node in network.nodes.values()
                    if math.dist(node.point, point) <= limit),
                   key=lambda node: math.dist(node.point, point), default=None)

    def lane_center(lane_key: str, node_id: str) -> tuple[float, float] | None:
        segment_id, _, lane_id = lane_key.partition(":")
        segment = network.segments.get(segment_id)
        if segment is None:
            return None
        lane = next((candidate for candidate in network.road_types[segment.road_type].lanes
                     if candidate.id == lane_id), None)
        if lane is None:
            return None
        tangent = (segment.start_direction if node_id == segment.start_node
                   else (-segment.end_direction[0], -segment.end_direction[1]))
        magnitude = math.hypot(*tangent) or 1.0
        normal = (-tangent[1] / magnitude, tangent[0] / magnitude)
        node = network.nodes[node_id]
        return node.x + normal[0] * lane.offset, node.y + normal[1] * lane.offset

    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind == "signal":
            point = item.get("point")
            if isinstance(point, (list, tuple)) and len(point) == 2:
                node = nearest_node(tuple(map(float, point)))
                if node:
                    network.set_node_type(node.id, "traffic_light")
        elif kind == "ped_signal":
            point = item.get("point")
            if isinstance(point, (list, tuple)) and len(point) == 2:
                node = nearest_node(tuple(map(float, point)))
                if node:
                    network.set_node_type(node.id, "traffic_light")
                    node.flags.add("pedestrian_signal")
        elif kind == "crossing":
            points = item.get("points")
            if not isinstance(points, list) or len(points) != 2:
                continue
            start, end = tuple(map(float, points[0])), tuple(map(float, points[1]))
            center = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            snap = editor.snap(center)
            if snap.kind not in ("segment", "node"):
                continue
            node = editor._materialize(snap, network.nodes[snap.node_id].elevation
                                       if snap.node_id else 0.0)
            axis = item.get("axis")
            if isinstance(axis, (list, tuple)) and len(axis) == 2:
                axis_vector = tuple(map(float, axis))
            else:
                axis_vector = (end[1] - start[1], start[0] - end[0])
            axis_length = math.hypot(*axis_vector) or 1.0
            for segment_id in list(node.segment_ids):
                segment = network.segments[segment_id]
                tangent = (segment.start_direction if segment.start_node == node.id
                           else segment.end_direction)
                tangent_length = math.hypot(*tangent) or 1.0
                alignment = abs((axis_vector[0] * tangent[0] + axis_vector[1] * tangent[1])
                                / (axis_length * tangent_length))
                if alignment < 0.7:
                    continue
                network.set_crosswalk(segment_id, segment.start_node == node.id)
        elif kind == "lane_connection":
            points = item.get("points")
            if not isinstance(points, list) or len(points) != 2:
                continue
            source, target = tuple(map(float, points[0])), tuple(map(float, points[1]))
            node = nearest_node(source)
            if node is None or math.dist(node.point, target) > 40.0:
                continue
            choices = network.auto_connections(node.id)
            if not choices:
                continue
            connection = min(choices, key=lambda value: (
                math.dist(lane_center(value.in_lane, node.id) or node.point, source)
                + math.dist(lane_center(value.out_lane, node.id) or node.point, target)))
            manual = list(node.connections) if node.manual_connections else []
            if connection not in manual:
                manual.append(connection)
            network.set_node_connections(node.id, manual)


def migrate_legacy_map(data: dict[str, Any], base_network_file: str | None = None) -> Network:
    """Migrate road-core snapshots and legacy Canvas JSON into graph data.

    Existing downloads use ``{format: krizovatka-editor, version: 2,
    items: [...]}``. Their road geometry is imported first; old crossing and
    signal markers then become flags/types on the nearest graph nodes and
    segment ends. No legacy Canvas records are retained in the returned map.
    """
    if not isinstance(data, dict):
        raise ValueError("Súbor mapy musí obsahovať objekt JSON.")
    if "nodes" in data and "segments" in data:
        network = Network.from_dict(data)
        items = data.get("items")
        if isinstance(items, list):
            editor = Editor(network)
            import_legacy_controls(editor, items)
            return editor.network
        return network
    if isinstance(data.get("network"), dict):
        network = Network.from_dict(data["network"])
        items = data.get("items")
        if isinstance(items, list):
            editor = Editor(network)
            import_legacy_controls(editor, items)
            return editor.network
        return network
    items = data.get("items")
    if data.get("format") not in (None, "krizovatka-editor", "krizovatka-editor-v1"):
        raise ValueError("Súbor mapy má neznámy formát.")
    if not isinstance(items, list):
        raise ValueError("V staršom súbore mapy chýba zoznam prvkov.")

    editor = create_editor(base_network_file, []) if base_network_file else Editor()
    import_road_items(editor, items)
    import_legacy_controls(editor, items)
    return editor.network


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
            speed_limit=float(action.get("speed_limit", 13.89)),
            forward_outer_kind=str(action.get("forward_outer_kind", "car")),
            backward_outer_kind=str(action.get("backward_outer_kind", "car"))))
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
    start_elevation = float(action.get("start_elevation", elevation))
    structure = str(action.get("structure", "ground"))
    if command == "import":
        items = action.get("items", [])
        import_road_items(editor, items)
        import_legacy_controls(editor, items)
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
    elif command == "roundabout":
        from roads.roundabout import create_roundabout

        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("Stred kruhu musí obsahovať súradnice x a y.")
        result.update(create_roundabout(editor, point, action.get("radius", 28),
                                        action.get("roundabout_lanes", 1)))
    elif command == "move_node":
        node_id = str(action.get("node_id", ""))
        if not point or len(point) != 2:
            raise ValueError("Nová poloha uzla musí obsahovať súradnice x a y.")
        result["changed"] = editor.move_node(node_id, tuple(map(float, point)))
    elif command == "set_node_elevation":
        raise ValueError("Úprava výšky je momentálne vypnutá; všetky cesty zostávajú na jednom úrovni.")
    elif command == "remove_node":
        result["changed"] = editor.remove_node(str(action.get("node_id", "")))
    elif command == "upgrade_segment":
        result["changed"] = editor.edit_segment(str(action.get("segment_id", "")), road_type=editor.road_type)
    elif command == "remove_segment":
        result["changed"] = editor.edit_segment(str(action.get("segment_id", "")), remove=True)
    elif command == "convert_slip_lane":
        road_type = RoadType.from_lane_counts(1, 0, sidewalk_width=0, speed_limit=13.888889)
        result["changed"] = editor.edit_segment(str(action.get("segment_id", "")), road_type=road_type, slip_lane=True)
    elif command == "load_graph":
        graph = Network.from_dict(action.get("network", {}))
        before = copy.deepcopy(editor.network.to_dict())
        editor.network.replace_with(flatten_network(graph))
        legacy_items = action.get("items", [])
        if isinstance(legacy_items, list):
            import_legacy_controls(editor, legacy_items)
        editor.cancel_pending()
        _record_graph_change(editor, "Load map", before)
        result["changed"] = True
    elif command == "load_example":
        from roads.examples import example_network

        graph = example_network(str(action.get("name", "")))
        before = copy.deepcopy(editor.network.to_dict())
        editor.network.replace_with(graph)
        editor.cancel_pending()
        _record_graph_change(editor, "Load example village", before)
        result.update(changed=True, message="Ukážková obec načítaná: dva kruhy, svetelné križovatky a priechody.")
    elif command == "set_node_type":
        node_id = str(action.get("node_id", ""))
        before = copy.deepcopy(editor.network.to_dict())
        editor.network.set_node_type(node_id, str(action.get("node_type", "priority")))
        _record_graph_change(editor, "Change junction control", before)
        result["changed"] = True
    elif command == "set_signal_plan":
        node_id = str(action.get("node_id", ""))
        node = editor.network.nodes[node_id]
        if node.type != "traffic_light":
            raise ValueError("Plán možno nastaviť iba na uzle so semaforom.")
        plan = SignalPlan(action.get("phases", []), action.get("durations", []))
        allowed = {f"{item.in_lane}>{item.out_lane}"
                   for item in editor.network.connections_for_node(node_id)}
        for index, phase in enumerate(plan.phases, start=1):
            if not phase:
                raise ValueError(f"Fáza {index} musí povoliť aspoň jedno spojenie pruhov.")
            unknown = sorted(set(phase) - allowed)
            if unknown:
                raise ValueError(f"Fáza {index} obsahuje neznáme spojenia: {', '.join(unknown)}")
        before = copy.deepcopy(editor.network.to_dict())
        node.signal_plan = plan
        _record_graph_change(editor, "Change signal plan", before)
        result["changed"] = True
    elif command == "toggle_ped_signal":
        node_id = str(action.get("node_id", ""))
        node = editor.network.nodes[node_id]
        before = copy.deepcopy(editor.network.to_dict())
        if "pedestrian_signal" in node.flags:
            node.flags.remove("pedestrian_signal")
            result["enabled"] = False
        else:
            editor.network.set_node_type(node_id, "traffic_light")
            node.flags.add("pedestrian_signal")
            result["enabled"] = True
        _record_graph_change(editor, "Toggle pedestrian signal marker", before)
        result["changed"] = True
    elif command == "toggle_crosswalk":
        segment_id = str(action.get("segment_id", ""))
        segment = editor.network.segments[segment_id]
        endpoint = str(action.get("endpoint", "start"))
        if endpoint not in ("start", "end"):
            raise ValueError("Koncový bod prechodu musí byť start alebo end.")
        node_id = segment.start_node if endpoint == "start" else segment.end_node
        result.update(editor.toggle_crosswalk_at(segment_id, editor.network.nodes[node_id].point))
        result["changed"] = True
    elif command == "toggle_crosswalk_at":
        segment_id = str(action.get("segment_id", ""))
        point = action.get("point")
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("Poloha priechodu musí obsahovať súradnice x a y.")
        result.update(editor.toggle_crosswalk_at(segment_id, tuple(map(float, point))))
        result["changed"] = True
    elif command == "connect_lanes":
        node_id = str(action.get("node_id", ""))
        pair = next((candidate for candidate in editor.network.auto_connections(node_id)
                     if candidate.in_lane == str(action.get("in_lane", ""))
                     and candidate.out_lane == str(action.get("out_lane", ""))), None)
        if pair is None:
            raise ValueError("Zvolені смуги не утворюють дозволений поворот.")
        node = editor.network.nodes[node_id]
        overrides = (editor.network.connections_for_node(node_id) if node.manual_connections
                     else editor.network.auto_connections(node_id))
        if pair in overrides:
            overrides.remove(pair)
        else:
            overrides.append(pair)
        editor.network.set_node_connections(node_id, overrides)
        result["changed"] = True
    elif command == "move" and point:
        preview = editor.move(tuple(map(float, point)), elevation, start_elevation)
        result["preview"] = preview.to_dict() if preview else None
    elif command == "click" and point:
        result["event"] = editor.click(tuple(map(float, point)), elevation,
                                       start_elevation=start_elevation,
                                       role=str(action.get("role", "road")), structure=structure,
                                       snap_radius=(float(action["snap_radius"])
                                                    if action.get("snap_radius") is not None else None))
    elif command == "undo":
        result["changed"] = editor.undo()
    elif command == "redo":
        result["changed"] = editor.redo()
    elif command == "mode":
        editor.set_mode(str(mode or "straight"))
    elif command != "sync":
        raise ValueError(f"Neznáma akcia editora ciest: {command}.")
    from roads.surfaces import network_surfaces

    result.update({"items": road_items(editor), "preview": preview_item(editor),
                   "surfaces": network_surfaces(editor),
                   "junctions": junction_items(editor), "phase": editor.phase,
                   "crossings": crosswalk_items(editor),
                   "nodes": road_node_items(editor),
                   "snap_radius": config.SNAP_RADIUS,
                   "snap_radius_max": config.MAX_SNAP_RADIUS,
                   "network": editor.network.to_dict(),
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
