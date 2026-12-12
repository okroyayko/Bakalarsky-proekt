"""Graphics-independent road placement state machine."""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any

from roads import config
from roads.commands import CommandHistory, NetworkSnapshotCommand
from roads.geometry import (Bezier, bezier_intersections, bezier_length, bezier_point, bezier_tangent,
                            nearest_point_on_bezier, nearest_road_point, rounded_junction_corners, sample_bezier, split_bezier)
from roads.model import Network, Point, RoadType, Segment


@dataclass(frozen=True)
class SnapResult:
    point: Point
    kind: str
    node_id: str | None = None
    segment_id: str | None = None
    t: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"point": list(self.point), "kind": self.kind, "node_id": self.node_id,
                "segment_id": self.segment_id, "t": self.t}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SnapResult | None:
        if not data:
            return None
        return cls(tuple(map(float, data["point"])), str(data["kind"]), data.get("node_id"),
                   data.get("segment_id"), data.get("t"))


@dataclass
class Preview:
    points: list[Point]
    valid: bool
    message: str
    snap_kind: str

    def to_dict(self) -> dict[str, Any]:
        return {"points": [list(point) for point in self.points], "valid": self.valid,
                "message": self.message, "snap_kind": self.snap_kind}


class Editor:
    """Owns road placement state; rendering and mouse event handling stay outside."""

    def __init__(self, network: Network | None = None, mode: str = "straight",
                 road_type: RoadType | None = None) -> None:
        self.network = network or Network()
        self.road_type = road_type or RoadType.standard()
        self.network.road_types.setdefault(self.road_type.id, self.road_type)
        self.mode = mode if mode in ("straight", "curve") else "straight"
        self.phase = "start"
        self.start_snap: SnapResult | None = None
        self.control_point: Point | None = None
        self.preview: Preview | None = None
        self.history = CommandHistory()
        self.last_error = ""
        self.pending_role = "road"
        self.pending_start_elevation = 0.0

    def set_road_type(self, road_type: RoadType) -> None:
        self.road_type = road_type
        self.network.road_types[road_type.id] = road_type

    def toggle_crosswalk_at(self, segment_id: str, point: Point) -> dict[str, Any]:
        """Split the selected road at a crosswalk and toggle its graph flags."""
        segment = self.network.segments.get(segment_id)
        if segment is None:
            raise ValueError("Cesta pre prechod sa v cestnom grafe nenašla.")
        before = copy.deepcopy(self.network.to_dict())
        try:
            curve = self._curve(segment)
            lanes = self.network.road_types[segment.road_type].lanes
            low = min(lane.offset - lane.width / 2 for lane in lanes)
            high = max(lane.offset + lane.width / 2 for lane in lanes)
            t, projected, distance = nearest_road_point(point, curve, low, high)
            if distance > config.MAX_SNAP_RADIUS:
                raise ValueError("Klikni bližšie ku stredu vybranej cesty.")
            length = bezier_length(curve)
            if t * length < config.MIN_SEGMENT_LENGTH * 1.25:
                node = self.network.nodes[segment.start_node]
            elif (1 - t) * length < config.MIN_SEGMENT_LENGTH * 1.25:
                node = self.network.nodes[segment.end_node]
            else:
                elevation = self._elevation_between(segment.start_node, segment.end_node, t)
                node = self._split_one(segment, t, elevation)

            incident = [self.network.segments[item] for item in node.segment_ids]
            if len(incident) == 2:
                selected_tangent = bezier_tangent(curve, t)
                magnitude = math.hypot(*selected_tangent) or 1.0
                axis = selected_tangent[0] / magnitude, selected_tangent[1] / magnitude
                aligned = []
                for candidate in incident:
                    outward = (candidate.start_direction if candidate.start_node == node.id
                               else (-candidate.end_direction[0], -candidate.end_direction[1]))
                    outward_length = math.hypot(*outward) or 1.0
                    dot = abs((axis[0] * outward[0] + axis[1] * outward[1]) / outward_length)
                    if dot >= 0.985:
                        aligned.append(candidate)
                def alignment(candidate: Segment) -> float:
                    outward = (candidate.start_direction if candidate.start_node == node.id
                               else (-candidate.end_direction[0], -candidate.end_direction[1]))
                    outward_length = math.hypot(*outward) or 1.0
                    return abs((axis[0] * outward[0] + axis[1] * outward[1]) / outward_length)
                selected = aligned or [max(incident, key=alignment)]
            else:
                selected = [next((item for item in incident if item.id == segment_id), incident[0])]

            def at_node(item: Segment) -> tuple[bool | None, bool]:
                at_start = item.start_node == node.id
                override = item.crosswalk_start if at_start else item.crosswalk_end
                at_roundabout = any(candidate.role == "roundabout" for candidate in incident)
                automatic = len(node.segment_ids) >= 3 and (node.type == "traffic_light" or
                             (at_roundabout and item.role != "roundabout"))
                return override, automatic

            active = any(override if override is not None else automatic
                         for override, automatic in map(at_node, selected))
            enabled = not active
            for item in selected:
                self.network.set_crosswalk(item.id, item.start_node == node.id, enabled)
            after = copy.deepcopy(self.network.to_dict())
            self.history.execute(NetworkSnapshotCommand.between("Toggle pedestrian crossing", before, after),
                                 self.network)
            return {"enabled": enabled, "node_id": node.id, "point": list(node.point),
                    "segments": [item.id for item in selected]}
        except Exception:
            self.network.replace_with(Network.from_dict(before))
            raise

    def set_mode(self, mode: str) -> None:
        if mode not in ("straight", "curve"):
            raise ValueError("Režim musí byť 'straight' (rovná cesta) alebo 'curve' (oblúk).")
        self.mode, self.phase = mode, "start"
        self.start_snap = None
        self.control_point = None
        self.preview = None
        self.pending_role = "road"
        self.pending_start_elevation = 0.0

    def cancel_pending(self) -> None:
        """Cancel the road currently being placed without changing the graph."""
        self.phase, self.start_snap, self.control_point, self.preview = "start", None, None, None
        self.last_error = ""
        self.pending_role = "road"
        self.pending_start_elevation = 0.0

    def move_node(self, node_id: str, point: Point) -> bool:
        """Move one editable junction node and preserve its connected road tangents."""
        node = self.network.nodes.get(node_id)
        if node is None:
            raise ValueError("Uzol cesty sa nenašiel.")
        if "base" in node.flags:
            raise ValueError("Uzly základnej mapy sa nedajú presúvať.")
        if any(self.network.road_types[self.network.segments[segment_id].road_type].id.startswith("base-")
               for segment_id in node.segment_ids):
            raise ValueError("Uzol pripojený k základnej ceste sa nedá presúvať.")
        target = float(point[0]), float(point[1])
        if math.dist(node.point, target) < 1e-6:
            return False
        before = copy.deepcopy(self.network.to_dict())
        try:
            node.x, node.y = target
            changed = set(node.segment_ids)
            self._validate_graph(changed)
            self._split_crossings(list(changed))
            self._validate_graph(set(node.segment_ids))
            after = copy.deepcopy(self.network.to_dict())
            self.history.execute(NetworkSnapshotCommand.between("Move road node", before, after), self.network)
        except Exception:
            self.network.replace_with(Network.from_dict(before))
            raise
        return True

    def set_node_elevation(self, node_id: str, elevation: float) -> bool:
        """Change a junction level while validating every attached road slope."""
        node = self.network.nodes.get(node_id)
        if node is None:
            raise ValueError("Uzol cesty sa nenašiel.")
        if "base" in node.flags:
            raise ValueError("Výšku uzla základnej mapy nemožno meniť.")
        target = float(elevation)
        if abs(target - node.elevation) < 1e-6:
            return False
        before = copy.deepcopy(self.network.to_dict())
        try:
            node.elevation = target
            self._validate_graph(set(node.segment_ids))
            after = copy.deepcopy(self.network.to_dict())
            self.history.execute(NetworkSnapshotCommand.between("Change node elevation", before, after),
                                 self.network)
        except Exception:
            self.network.replace_with(Network.from_dict(before))
            raise
        return True

    def remove_node(self, node_id: str) -> bool:
        """Bulldoze an editable junction and all custom segments attached to it."""
        node = self.network.nodes.get(node_id)
        if node is None:
            raise ValueError("Uzol cesty sa nenašiel.")
        if "base" in node.flags:
            raise ValueError("Uzly základnej mapy sa nedajú odstrániť.")
        if not node.segment_ids:
            return False
        if any(self.network.road_types[self.network.segments[segment_id].road_type].id.startswith("base-")
               for segment_id in node.segment_ids):
            raise ValueError("Tento uzol je pripojený k základnej mape a nedá sa odstrániť.")
        before = copy.deepcopy(self.network.to_dict())
        attached = list(node.segment_ids)
        neighbors = {other for segment_id in attached
                     for other in (self.network.segments[segment_id].start_node,
                                   self.network.segments[segment_id].end_node) if other != node_id}
        for segment_id in attached:
            self.network.remove_segment(segment_id)
        del self.network.nodes[node_id]
        for neighbor_id in neighbors:
            neighbor = self.network.nodes[neighbor_id]
            if not neighbor.segment_ids and "base" not in neighbor.flags:
                del self.network.nodes[neighbor_id]
        after = copy.deepcopy(self.network.to_dict())
        self.history.execute(NetworkSnapshotCommand.between("Bulldoze junction", before, after), self.network)
        return True

    def edit_segment(self, segment_id: str, *, road_type: RoadType | None = None,
                     remove: bool = False, slip_lane: bool = False) -> bool:
        """Edit canonical roads without reconstructing unrelated junction data."""
        segment = self.network.segments.get(segment_id)
        if segment is None:
            raise ValueError("Cesta sa v cestnom grafe nenašla.")
        if remove and self.network.road_types[segment.road_type].id.startswith("base-"):
            raise ValueError("Základnú cestu nemožno vymazať; vlastné cesty môžeš odstrániť gumou.")
        before = copy.deepcopy(self.network.to_dict())
        try:
            changed = [segment]
            if road_type is not None and segment.role == "roundabout":
                from roads.model import Lane
                from roads.roundabout import roundabout_loops

                count = len(road_type.lanes)
                if count not in (1, 2) or any(lane.direction != "forward" for lane in road_type.lanes):
                    raise ValueError("Pre kruh vyber jednosmerný profil s jedným alebo dvoma pruhmi.")
                road_type = RoadType(f"roundabout-{count}", "Kruhový objazd", [
                    Lane(f"forward-{i}", (count / 2 - i - .5) * 3.2, 3.2, "forward", speed_limit=8.33)
                    for i in range(count)], sidewalk_width=road_type.sidewalk_width)
                loop = next((loop for loop in roundabout_loops(self.network) if segment_id in loop), [segment_id])
                changed = [self.network.segments[key] for key in loop]
            affected = {node_id for item in changed for node_id in (item.start_node, item.end_node)}
            old_connections = {key: self.network.connection_keys_at_node(key) for key in affected}
            if remove:
                self.network.remove_segment(segment_id)
                for key in affected:
                    node = self.network.nodes[key]
                    if not node.segment_ids and "base" not in node.flags:
                        del self.network.nodes[key]
            elif road_type is not None:
                self.network.road_types[road_type.id] = road_type
                for item in changed:
                    item.road_type = road_type.id
                    if slip_lane:
                        item.role = "slip_lane"
                        for key in (item.start_node, item.end_node):
                            if "base" not in self.network.nodes[key].flags:
                                self.network.nodes[key].flags.add("slip_lane_merge")
            for key in affected:
                node = self.network.nodes.get(key)
                if node and old_connections[key] != self.network.connection_keys_at_node(key):
                    # A program referencing deleted lanes, or missing new ones,
                    # would leave movements permanently red. Regenerate only
                    # the signals whose lane topology actually changed.
                    node.signal_plan = None
            after = self.network.to_dict()
            if before == after:
                return False
            self.cancel_pending()
            self.history.execute(NetworkSnapshotCommand.between("Delete road" if remove else "Upgrade road", before, after), self.network)
            return True
        except Exception:
            self.network.replace_with(Network.from_dict(before))
            raise

    def snap(self, point: Point, elevation: float = 0.0,
             radius: float | None = None) -> SnapResult:
        threshold = config.SNAP_RADIUS if radius is None else float(radius)
        if not math.isfinite(threshold) or threshold < 0:
            raise ValueError("Polomer prichytenia musí byť konečné nezáporné číslo.")
        threshold = min(config.MAX_SNAP_RADIUS, threshold)
        eligible = [node for node in self.network.nodes.values()
                    if abs(node.elevation - elevation) <= config.ELEVATION_CONNECT_THRESHOLD]
        node = min(eligible, key=lambda item: math.dist(point, item.point), default=None)
        node_distance = math.dist(point, node.point) if node else math.inf
        best: tuple[float, Segment, float, Point] | None = None
        for segment in self.network.segments.values():
            if (abs(self.network.nodes[segment.start_node].elevation - elevation) > config.ELEVATION_CONNECT_THRESHOLD
                    or abs(self.network.nodes[segment.end_node].elevation - elevation) > config.ELEVATION_CONNECT_THRESHOLD):
                continue
            curve = self._curve(segment)
            lanes = self.network.road_types[segment.road_type].lanes
            low = min(lane.offset - lane.width / 2 for lane in lanes)
            high = max(lane.offset + lane.width / 2 for lane in lanes)
            t, projected, distance = (nearest_road_point(point, curve, low, high) if threshold > 0 else
                                      nearest_point_on_bezier(point, curve))
            if distance <= threshold and (best is None or distance < best[0]):
                best = distance, segment, t, projected
        segment_distance = best[0] if best else math.inf
        # A nearby node used to win even when the cursor was much closer to
        # the middle of another road, leaving the new road visibly detached.
        # Prefer the closest graph target; nodes win ties within one metre.
        if node and node_distance <= threshold and node_distance <= segment_distance + 1.0:
            return SnapResult(node.point, "node", node_id=node.id)
        if best and segment_distance <= threshold:
            _, segment, t, projected = best
            endpoint_id = min((segment.start_node, segment.end_node),
                              key=lambda key: math.dist(self.network.nodes[key].point, projected))
            endpoint = self.network.nodes[endpoint_id]
            if math.dist(endpoint.point, projected) < config.MIN_SEGMENT_LENGTH:
                return SnapResult(endpoint.point, "node", node_id=endpoint.id)
            return SnapResult(projected, "segment", segment_id=segment.id, t=t)
        return SnapResult((float(point[0]), float(point[1])), "free")

    def move(self, point: Point, elevation: float = 0.0,
             start_elevation: float | None = None) -> Preview | None:
        if self.phase == "start" or self.start_snap is None:
            self.preview = None
            return None
        snap = self.snap(point, elevation)
        start = self.start_snap.point
        if self.mode == "curve" and self.phase == "control":
            candidate = [start, snap.point]
            valid, message = self._validate_length(math.dist(start, snap.point))
        else:
            curve = self._make_curve(start, snap.point, self.control_point)
            candidate = sample_bezier(curve, 32)
            valid, message = self._validate_curve(
                curve, self.start_snap, snap, elevation,
                self.pending_start_elevation if start_elevation is None else start_elevation)
        self.preview = Preview(candidate, valid, message, snap.kind)
        return self.preview

    def click(self, point: Point, elevation: float = 0.0, *, start_elevation: float | None = None,
              role: str = "road", structure: str = "ground",
              snap_radius: float | None = None) -> dict[str, Any]:
        if role not in ("road", "slip_lane"):
            role = "road"
        if self.phase == "start":
            start_level = float(elevation if start_elevation is None else start_elevation)
            snap = self.snap(point, start_level, snap_radius)
            self.start_snap = snap
            self.pending_start_elevation = start_level
            self.pending_role = role if role in ("road", "slip_lane") else "road"
            self.phase = "end" if self.mode == "straight" else "control"
            self.last_error = ""
            return {"committed": False, "snap": snap.to_dict(), "message": "Začiatok vybraný"}
        snap = self.snap(point, elevation, snap_radius)
        if self.mode == "curve" and self.phase == "control":
            self.control_point = snap.point
            self.phase = "end"
            return {"committed": False, "snap": snap.to_dict(), "message": "Bod oblúka vybraný"}
        assert self.start_snap is not None
        control = self.control_point
        try:
            self._commit(self.start_snap, snap, control, elevation,
                         start_elevation=self.pending_start_elevation,
                         role=self.pending_role, structure=structure,
                         snap_radius=snap_radius)
        except ValueError as exc:
            self.last_error = str(exc)
            self.preview = Preview(sample_bezier(self._make_curve(self.start_snap.point, snap.point, control), 32),
                                   False, self.last_error, snap.kind)
            return {"committed": False, "snap": snap.to_dict(), "message": self.last_error}
        self.phase, self.start_snap, self.control_point = "start", None, None
        self.preview = None
        self.last_error = ""
        self.pending_role = "road"
        self.pending_start_elevation = 0.0
        return {"committed": True, "snap": snap.to_dict(), "message": "Cesta pridaná"}

    def undo(self) -> bool:
        self.phase, self.start_snap, self.control_point, self.preview = "start", None, None, None
        self.pending_role = "road"
        self.pending_start_elevation = 0.0
        return self.history.undo(self.network)

    def redo(self) -> bool:
        self.phase, self.start_snap, self.control_point, self.preview = "start", None, None, None
        self.pending_role = "road"
        self.pending_start_elevation = 0.0
        return self.history.redo(self.network)

    def to_dict(self) -> dict[str, Any]:
        return {"network": self.network.to_dict(), "history": self.history.to_dict(), "mode": self.mode,
                "phase": self.phase, "start_snap": self.start_snap.to_dict() if self.start_snap else None,
                "control_point": list(self.control_point) if self.control_point else None,
                "road_type": self.road_type.to_dict(), "pending_role": self.pending_role,
                "pending_start_elevation": self.pending_start_elevation,
                "preview": self.preview.to_dict() if self.preview else None,
                "last_error": self.last_error}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Editor:
        road_type = RoadType.from_dict(data["road_type"]) if data.get("road_type") else RoadType.standard()
        editor = cls(Network.from_dict(data.get("network", {})), data.get("mode", "straight"), road_type)
        editor.history = CommandHistory.from_dict(data.get("history", {}))
        editor.phase = data.get("phase", "start")
        editor.start_snap = SnapResult.from_dict(data.get("start_snap"))
        control = data.get("control_point")
        editor.control_point = tuple(map(float, control)) if control else None
        editor.pending_role = data.get("pending_role", "road")
        editor.pending_start_elevation = float(data.get("pending_start_elevation", 0.0))
        preview = data.get("preview")
        if preview:
            editor.preview = Preview([tuple(map(float, point)) for point in preview["points"]],
                                     bool(preview["valid"]), str(preview["message"]),
                                     str(preview.get("snap_kind", "free")))
        editor.last_error = str(data.get("last_error", ""))
        return editor

    def _commit(self, start: SnapResult, end: SnapResult, control: Point | None,
                end_elevation: float, *, start_elevation: float = 0.0,
                role: str = "road", structure: str = "ground",
                snap_radius: float | None = None) -> None:
        before = copy.deepcopy(self.network.to_dict())
        try:
            start_node = self._materialize(start, self._elevation_at(start, start_elevation))
            current_end = self.snap(end.point, end_elevation, snap_radius)
            end_node = self._materialize(current_end, end_elevation)
            if start_node.id == end_node.id:
                raise ValueError("Začiatok a koniec cesty musia byť rôzne uzly.")
            curve = self._make_curve(start_node.point, end_node.point, control)
            start_attachment = SnapResult(start_node.point, "node", start_node.id)
            end_attachment = SnapResult(end_node.point, "node", end_node.id)
            valid, reason = self._validate_curve(curve, start_attachment, end_attachment, end_node.elevation)
            if not valid:
                raise ValueError(reason)
            new_ids = self._add_length_limited_curve(curve, start_node.id, end_node.id,
                                                     role=role, structure=structure)
            self._split_crossings(new_ids)
            if role == "slip_lane":
                for node_id in (start_node.id, end_node.id):
                    node = self.network.nodes[node_id]
                    if "base" not in node.flags:
                        node.flags.add("slip_lane_merge")
            previous_segment_ids = {segment["id"] for segment in before["segments"]}
            self._validate_graph(set(self.network.segments) - previous_segment_ids)
            after = copy.deepcopy(self.network.to_dict())
            self.history.execute(NetworkSnapshotCommand.between("Draw road", before, after), self.network)
        except Exception:
            self.network.replace_with(Network.from_dict(before))
            raise

    def _materialize(self, snap: SnapResult, elevation: float):
        if snap.node_id and snap.node_id in self.network.nodes:
            return self.network.nodes[snap.node_id]
        if snap.kind == "segment" and snap.segment_id in self.network.segments:
            segment = self.network.segments[snap.segment_id]
            t, _, distance = nearest_point_on_bezier(snap.point, self._curve(segment))
            if t <= 1e-4:
                return self.network.nodes[segment.start_node]
            if t >= 1 - 1e-4:
                return self.network.nodes[segment.end_node]
            return self._split_one(segment, t, elevation)
        for node in self.network.nodes.values():
            if math.dist(node.point, snap.point) < 0.02 and abs(node.elevation - elevation) <= config.ELEVATION_CONNECT_THRESHOLD:
                return node
        return self.network.add_node(snap.point, elevation)

    def _split_one(self, segment: Segment, t: float, elevation: float):
        curve = self._curve(segment)
        first, second = split_bezier(curve, t)
        point = bezier_point(curve, t)
        node = self.network.add_node(point, elevation)
        road_type = segment.road_type
        role = segment.role
        structure = segment.structure
        self.network.remove_segment(segment.id)
        self._add_curve_piece(first, segment.start_node, node.id, road_type, role=role,
                              structure=structure).crosswalk_start = segment.crosswalk_start
        self._add_curve_piece(second, node.id, segment.end_node, road_type, role=role,
                              structure=structure).crosswalk_end = segment.crosswalk_end
        return node

    def _add_length_limited_curve(self, curve: Bezier, start_id: str, end_id: str,
                                  *, role: str = "road", structure: str = "ground") -> list[str]:
        length = bezier_length(curve, config.GEOMETRY_SAMPLES)
        if length < config.MIN_SEGMENT_LENGTH:
            raise ValueError(f"Cesta musí mať dĺžku aspoň {config.MIN_SEGMENT_LENGTH:g} m.")
        count = max(1, math.ceil(length / config.MAX_SEGMENT_LENGTH))
        if count == 1:
            return [self._add_curve_piece(curve, start_id, end_id, self.road_type.id,
                                          role=role, structure=structure).id]
        sample_count = config.GEOMETRY_SAMPLES * count
        points = sample_bezier(curve, sample_count)
        segment_lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
        cumulative = [0.0]
        for item in segment_lengths:
            cumulative.append(cumulative[-1] + item)
        target_ts = []
        for part in range(1, count):
            target = length * part / count
            index = next(i for i, value in enumerate(cumulative[1:], 1) if value >= target)
            fraction = (target - cumulative[index - 1]) / max(1e-12, cumulative[index] - cumulative[index - 1])
            target_ts.append((index - 1 + fraction) / sample_count)
        pieces: list[Bezier] = []
        remaining, previous = curve, 0.0
        for t in target_ts:
            local = (t - previous) / (1.0 - previous)
            left, remaining = split_bezier(remaining, local)
            pieces.append(left)
            previous = t
        pieces.append(remaining)
        node_ids = [start_id]
        for t in target_ts:
            node_ids.append(self.network.add_node(bezier_point(curve, t), self._elevation_between(start_id, end_id, t)).id)
        node_ids.append(end_id)
        return [self._add_curve_piece(piece, node_ids[index], node_ids[index + 1], self.road_type.id,
                                      role=role, structure=structure).id
                for index, piece in enumerate(pieces)]

    def _add_curve_piece(self, curve: Bezier, start_id: str, end_id: str, road_type: str,
                         *, role: str = "road", structure: str = "ground") -> Segment:
        segment = self.network.add_segment(start_id, end_id,
                                           (curve[1][0] - curve[0][0], curve[1][1] - curve[0][1]),
                                           (curve[3][0] - curve[2][0], curve[3][1] - curve[2][1]),
                                           road_type, role=role)
        segment.structure = structure
        return segment

    def _split_crossings(self, new_ids: list[str]) -> None:
        candidates = list(self.network.segments.values())
        original_curves = {segment.id: self._curve(segment) for segment in candidates}
        new_set = set(new_ids)
        split_points: dict[str, list[tuple[float, str]]] = {}
        aliases: dict[str, str] = {}

        def canonical(node_id):
            while node_id in aliases:
                node_id = aliases[node_id]
            return node_id

        for index, first in enumerate(candidates):
            for second in candidates[index + 1:]:
                if new_set and first.id not in new_set and second.id not in new_set:
                    continue
                if {first.start_node, first.end_node}.intersection({second.start_node, second.end_node}):
                    continue
                first_height = (self.network.nodes[first.start_node].elevation
                                + self.network.nodes[first.end_node].elevation) / 2
                second_height = (self.network.nodes[second.start_node].elevation
                                 + self.network.nodes[second.end_node].elevation) / 2
                if abs(first_height - second_height) > config.ELEVATION_CONNECT_THRESHOLD:
                    continue
                for ta, tb, point in bezier_intersections(original_curves[first.id], original_curves[second.id], 48):
                    first_z = self._elevation_between(first.start_node, first.end_node, ta)
                    second_z = self._elevation_between(second.start_node, second.end_node, tb)
                    if abs(first_z - second_z) > config.ELEVATION_CONNECT_THRESHOLD:
                        continue
                    # Intersections at subdivision endpoints count too. Reuse
                    # a nearby endpoint rather than making a sub-4m road stub
                    # or skipping the connection because t is near 0 or 1.
                    endpoints = {canonical(node_id) for segment in (first, second)
                                 for node_id in (segment.start_node, segment.end_node)
                                 if math.dist(self.network.nodes[node_id].point, point)
                                 < config.MIN_SEGMENT_LENGTH}
                    if endpoints:
                        node_id = min(endpoints, key=lambda value: (
                            "base" not in self.network.nodes[value].flags,
                            -len(self.network.nodes[value].segment_ids), value))
                        for other_id in endpoints - {node_id}:
                            aliases[other_id] = node_id
                    else:
                        nearby = next((node for node in self.network.nodes.values()
                                       if math.dist(node.point, point) < .03
                                       and abs(node.elevation - first_z) <= config.ELEVATION_CONNECT_THRESHOLD), None)
                        node_id = canonical(nearby.id) if nearby else self.network.add_node(point, first_z).id
                    for segment, t in ((first, ta), (second, tb)):
                        if node_id not in {canonical(segment.start_node), canonical(segment.end_node)}:
                            split_points.setdefault(segment.id, []).append((t, node_id))

        # Merge only endpoints that participate in an actual intersection;
        # nearby parallel roads must keep their separate nodes.
        for old_id in aliases:
            target_id = canonical(old_id)
            old, target = self.network.nodes[old_id], self.network.nodes[target_id]
            target.flags.update(old.flags)
            if old.type == "traffic_light":
                target.type, target.signal_plan = old.type, old.signal_plan
            for segment_id in old.segment_ids:
                segment = self.network.segments[segment_id]
                if segment.start_node == old_id:
                    segment.start_node = target_id
                if segment.end_node == old_id:
                    segment.end_node = target_id
                target.segment_ids.add(segment_id)
            del self.network.nodes[old_id]

        for segment_id, hits in split_points.items():
            segment = self.network.segments.get(segment_id)
            if not segment:
                continue
            unique: list[tuple[float, str]] = []
            for t, node_id in sorted(hits):
                node_id = canonical(node_id)
                if node_id in (segment.start_node, segment.end_node):
                    continue
                if not unique or node_id != unique[-1][1]:
                    unique.append((t, node_id))
            if not unique:
                continue
            original = original_curves[segment_id]
            remaining, previous = original, 0.0
            start_node = segment.start_node
            pieces: list[tuple[Bezier, str, str]] = []
            for t, node_id in unique:
                local = (t - previous) / (1.0 - previous)
                left, remaining = split_bezier(remaining, local)
                pieces.append((left, start_node, node_id))
                start_node, previous = node_id, t
            pieces.append((remaining, start_node, segment.end_node))
            road_type = segment.road_type
            role = segment.role
            structure = segment.structure
            crosswalk_start, crosswalk_end = segment.crosswalk_start, segment.crosswalk_end
            self.network.remove_segment(segment.id)
            for index, (piece, start, end) in enumerate(pieces):
                created = self._add_curve_piece(piece, start, end, road_type, role=role,
                                                structure=structure)
                # Preserve overrides only at the original segment endpoints.
                # New intersection nodes must inherit their own default so
                # splitting a road does not suppress automatic crosswalks.
                created.crosswalk_start = crosswalk_start if index == 0 else None
                created.crosswalk_end = crosswalk_end if index == len(pieces) - 1 else None

    def _validate_curve(self, curve: Bezier, start: SnapResult, end: SnapResult,
                        end_elevation: float, start_elevation: float = 0.0) -> tuple[bool, str]:
        length = bezier_length(curve)
        valid, message = self._validate_length(length)
        if not valid:
            return valid, message
        start_elevation = self._elevation_at(start, start_elevation)
        actual_end_elevation = self._elevation_at(end) if end.node_id else end_elevation
        if abs(actual_end_elevation - start_elevation) / max(length, 1e-9) > config.MAX_SLOPE:
            return False, f"Maximálny sklon cesty je {config.MAX_SLOPE:.0%}."
        for snap, tangent in ((start, bezier_tangent(curve, 0)),
                              (end, (-bezier_tangent(curve, 1)[0], -bezier_tangent(curve, 1)[1]))):
            attachments = self._attachment_directions(snap)
            if len(attachments) >= config.MAX_SEGMENTS_PER_NODE:
                return False, f"Uzol môže spájať najviac {config.MAX_SEGMENTS_PER_NODE} cestných úsekov."
            if any(not self._angle_allowed_vectors(direction, tangent) for direction in attachments):
                return False, f"Cesty v uzle musia zvierať uhol aspoň {config.MIN_ANGLE_DEGREES:g}°."
        return True, "Cesta je platná."

    def _validate_length(self, length: float) -> tuple[bool, str]:
        if length < config.MIN_SEGMENT_LENGTH:
            return False, f"Cesta musí mať dĺžku aspoň {config.MIN_SEGMENT_LENGTH:g} m."
        return True, "Cesta je platná."

    def _validate_graph(self, changed_segments: set[str]) -> None:
        touched_nodes: set[str] = set()
        for segment_id in changed_segments:
            segment = self.network.segments.get(segment_id)
            if not segment:
                continue
            touched_nodes.update((segment.start_node, segment.end_node))
            start, end = self.network.nodes[segment.start_node], self.network.nodes[segment.end_node]
            length = bezier_length(self._curve(segment))
            if length < config.MIN_SEGMENT_LENGTH:
                raise ValueError(f"Cesta musí mať dĺžku aspoň {config.MIN_SEGMENT_LENGTH:g} m.")
            if abs(end.elevation - start.elevation) / max(length, 1e-9) > config.MAX_SLOPE:
                raise ValueError(f"Maximálny sklon cesty je {config.MAX_SLOPE:.0%}.")
        for node_id in touched_nodes:
            node = self.network.nodes[node_id]
            if len(node.segment_ids) > config.MAX_SEGMENTS_PER_NODE:
                raise ValueError(f"Uzol môže spájať najviac {config.MAX_SEGMENTS_PER_NODE} cestných úsekov.")
            connected = list(node.segment_ids)
            for index, first_id in enumerate(connected):
                for second_id in connected[index + 1:]:
                    if first_id not in changed_segments and second_id not in changed_segments:
                        continue
                    first = self._outward(node.id, self.network.segments[first_id])
                    second = self._outward(node.id, self.network.segments[second_id])
                    if not self._angle_allowed_vectors(first, second):
                        raise ValueError(f"Cesty v uzle musia zvierať uhol aspoň {config.MIN_ANGLE_DEGREES:g}°.")

    def _attachment_directions(self, snap: SnapResult) -> list[Point]:
        if snap.node_id and snap.node_id in self.network.nodes:
            node = self.network.nodes[snap.node_id]
            return [self._outward(node.id, self.network.segments[segment_id]) for segment_id in node.segment_ids]
        segment = self.network.segments.get(snap.segment_id or "")
        if segment and snap.t is not None and 1e-4 < snap.t < 1 - 1e-4:
            tangent = bezier_tangent(self._curve(segment), snap.t)
            return [tangent, (-tangent[0], -tangent[1])]
        return []

    @staticmethod
    def _angle_allowed_vectors(first: Point, second: Point) -> bool:
        first_length, second_length = math.hypot(*first), math.hypot(*second)
        if first_length < 1e-9 or second_length < 1e-9:
            return True
        cosine = max(-1.0, min(1.0, (first[0] * second[0] + first[1] * second[1]) /
                               (first_length * second_length)))
        return math.degrees(math.acos(cosine)) + 1e-6 >= config.MIN_ANGLE_DEGREES

    def _outward(self, node_id: str, segment: Segment) -> Point:
        tangent = bezier_tangent(self._curve(segment), 0 if node_id == segment.start_node else 1)
        return tangent if node_id == segment.start_node else (-tangent[0], -tangent[1])

    def _curve(self, segment: Segment) -> Bezier:
        start, end = self.network.nodes[segment.start_node], self.network.nodes[segment.end_node]
        return (start.point,
                (start.x + segment.start_direction[0], start.y + segment.start_direction[1]),
                (end.x - segment.end_direction[0], end.y - segment.end_direction[1]),
                end.point)

    def curve_for(self, segment: Segment) -> Bezier:
        return self._curve(segment)

    def junction_corners(self, node_id: str) -> list[Bezier]:
        node = self.network.nodes[node_id]
        arms = []
        for segment_id in node.segment_ids:
            segment = self.network.segments[segment_id]
            road_type = self.network.road_types[segment.road_type]
            half_width = max((abs(lane.offset) + lane.width / 2 for lane in road_type.lanes), default=0.0)
            if half_width <= 0:
                continue
            arms.append((self._outward(node.id, segment), half_width,
                         bezier_length(self._curve(segment))))
        return rounded_junction_corners(node.point, arms)

    @staticmethod
    def _make_curve(start: Point, end: Point, control: Point | None) -> Bezier:
        if control is None:
            return (start,
                    (start[0] + (end[0] - start[0]) / 3, start[1] + (end[1] - start[1]) / 3),
                    (start[0] + 2 * (end[0] - start[0]) / 3, start[1] + 2 * (end[1] - start[1]) / 3),
                    end)
        first = (start[0] + (control[0] - start[0]) * 2 / 3,
                 start[1] + (control[1] - start[1]) * 2 / 3)
        second = (end[0] + (control[0] - end[0]) * 2 / 3,
                  end[1] + (control[1] - end[1]) * 2 / 3)
        return start, first, second, end

    def _elevation_at(self, snap: SnapResult, fallback: float = 0.0) -> float:
        if snap.node_id and snap.node_id in self.network.nodes:
            return self.network.nodes[snap.node_id].elevation
        if snap.segment_id and snap.segment_id in self.network.segments:
            segment = self.network.segments[snap.segment_id]
            t = snap.t or 0.0
            return self._elevation_between(segment.start_node, segment.end_node, t)
        return float(fallback)

    def _elevation_between(self, start_id: str, end_id: str, t: float) -> float:
        start, end = self.network.nodes[start_id], self.network.nodes[end_id]
        return start.elevation + (end.elevation - start.elevation) * t
