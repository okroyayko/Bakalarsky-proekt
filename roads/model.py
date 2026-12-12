"""Graphics-independent graph model for editable roads."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

Point = tuple[float, float]
NODE_TYPES = {"priority", "right_before_left", "stop", "yield", "traffic_light"}
DRIVING_LANE_KINDS = {"car", "bus", "bicycle"}


@dataclass(frozen=True)
class Connection:
    in_lane: str
    out_lane: str
    turn: str

    def to_dict(self) -> dict[str, str]:
        return {"in_lane": self.in_lane, "out_lane": self.out_lane, "turn": self.turn}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Connection:
        return cls(str(data["in_lane"]), str(data["out_lane"]), str(data.get("turn", "straight")))


@dataclass
class SignalPlan:
    phases: list[list[str]] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.phases = [list(map(str, phase)) for phase in self.phases]
        self.durations = list(map(float, self.durations))
        if len(self.phases) != len(self.durations):
            raise ValueError("Každá fáza semaforu musí mať vlastnú dĺžku.")
        if any(not math.isfinite(duration) or duration <= 0 for duration in self.durations):
            raise ValueError("Dĺžka fázy semaforu musí byť konečná a kladná.")

    def to_dict(self) -> dict[str, Any]:
        return {"phases": [phase[:] for phase in self.phases],
                "durations": self.durations[:]}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SignalPlan | None:
        if data is None:
            return None
        return cls(data.get("phases", []), data.get("durations", []))


@dataclass
class Lane:
    id: str
    offset: float
    width: float = 3.2
    direction: str = "forward"
    kind: str = "car"
    speed_limit: float = 13.89
    allowed_vehicles: tuple[str, ...] = ("passenger", "bus", "truck")

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("Jazdný pruh musí mať ID.")
        if self.direction not in ("forward", "backward"):
            raise ValueError(f"Neznámy smer jazdného pruhu: {self.direction}.")
        if self.kind not in DRIVING_LANE_KINDS:
            raise ValueError(f"Neznámy typ jazdného pruhu: {self.kind}.")
        if not math.isfinite(self.offset):
            raise ValueError("Posun jazdného pruhu musí byť konečný.")
        if not math.isfinite(self.width) or self.width <= 0:
            raise ValueError("Šírka jazdného pruhu musí byť konečná a kladná.")
        if not math.isfinite(self.speed_limit) or self.speed_limit <= 0:
            raise ValueError("Rýchlosť jazdného pruhu musí byť konečná a kladná.")

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "offset": self.offset, "width": self.width,
                "direction": self.direction, "kind": self.kind,
                "speed_limit": self.speed_limit, "allowed_vehicles": list(self.allowed_vehicles)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Lane:
        return cls(id=str(data["id"]), offset=float(data["offset"]),
                   width=float(data.get("width", 3.2)), direction=str(data.get("direction", "forward")),
                   kind=str(data.get("kind", "car")), speed_limit=float(data.get("speed_limit", 13.89)),
                   allowed_vehicles=tuple(data.get("allowed_vehicles", ("passenger", "bus", "truck"))))


@dataclass
class RoadType:
    id: str
    name: str
    lanes: list[Lane]
    sidewalk_width: float = 2.5

    def __post_init__(self) -> None:
        if not math.isfinite(self.sidewalk_width) or self.sidewalk_width < 0:
            raise ValueError("Šírka chodníka musí byť konečná a nezáporná.")
        lane_ids = [lane.id for lane in self.lanes]
        if len(lane_ids) != len(set(lane_ids)):
            raise ValueError("ID jazdných pruhov musia byť v type cesty jedinečné.")

    @classmethod
    def standard(cls, lane_count: int = 1, direction: str = "both", *,
                 lane_width: float = 3.2, sidewalk_width: float = 2.5,
                 reverse_lane_count: int | None = None, speed_limit: float = 13.89) -> RoadType:
        lane_count = min(8, max(0, int(lane_count)))
        if direction == "both":
            forward, backward = lane_count, lane_count if reverse_lane_count is None else reverse_lane_count
        elif direction in ("forward",):
            forward, backward = lane_count, 0
        elif direction in ("backward", "reverse"):
            forward, backward = 0, lane_count
        else:
            raise ValueError(f"Neznámy smer premávky: {direction}.")
        if reverse_lane_count is not None and direction == "both":
            backward = min(8, max(0, int(reverse_lane_count)))
        return cls.from_lane_counts(forward, backward, lane_width=lane_width,
                                    sidewalk_width=sidewalk_width, speed_limit=speed_limit)

    @classmethod
    def from_lane_counts(cls, forward: int, backward: int, *, lane_width: float = 3.2,
                         sidewalk_width: float = 2.5, speed_limit: float = 13.89,
                         forward_outer_kind: str = "car",
                         backward_outer_kind: str = "car") -> RoadType:
        """Build centered, contiguous lanes for independently sized directions."""
        forward, backward = min(8, max(0, int(forward))), min(8, max(0, int(backward)))
        total = forward + backward
        if total == 0:
            raise ValueError("Cesta musí mať aspoň jeden jazdný pruh.")
        if forward_outer_kind not in DRIVING_LANE_KINDS or backward_outer_kind not in DRIVING_LANE_KINDS:
            raise ValueError("Krajný pruh musí byť osobný, autobusový alebo cyklistický.")
        # A selector for a direction with no lanes must not create a distinct
        # road type or affect round-tripping of a one-way road.
        if not forward:
            forward_outer_kind = "car"
        if not backward:
            backward_outer_kind = "car"
        lanes: list[Lane] = []
        # Lanes are right-hand traffic relative to the segment's start→end
        # direction: forward traffic occupies the right (negative normal)
        # side, while backward traffic occupies the opposite side.
        for flow, count, sign in (("forward", forward, -1), ("backward", backward, 1)):
            for index in range(count):
                # Each direction starts at the center divider and grows
                # outward, so asymmetric roads never put a flow across it.
                offset = sign * (index + 0.5) * lane_width
                kind = ((forward_outer_kind if flow == "forward" else backward_outer_kind)
                        if index == count - 1 else "car")
                allowed = ("bus",) if kind == "bus" else ("bicycle",) if kind == "bicycle" else (
                    "passenger", "bus", "truck")
                lanes.append(Lane(f"{flow}-{index}", offset, lane_width, flow, kind,
                                  speed_limit=speed_limit, allowed_vehicles=allowed))
        suffix = "" if forward_outer_kind == backward_outer_kind == "car" else (
            f"-{forward_outer_kind}-{backward_outer_kind}")
        return cls(f"road-{forward}-{backward}-{lane_width:g}-{sidewalk_width:g}-{speed_limit:g}{suffix}",
                   f"Road {forward}/{backward}", lanes, sidewalk_width)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "lanes": [lane.to_dict() for lane in self.lanes],
                "sidewalk_width": self.sidewalk_width}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoadType:
        return cls(str(data["id"]), str(data["name"]),
                   [Lane.from_dict(lane) for lane in data.get("lanes", [])],
                   float(data.get("sidewalk_width", 2.5)))


@dataclass
class Node:
    id: str
    x: float
    y: float
    elevation: float = 0.0
    segment_ids: set[str] = field(default_factory=set)
    flags: set[str] = field(default_factory=set)
    type: str = "priority"
    connections: list[Connection] = field(default_factory=list)
    manual_connections: bool = False
    signal_plan: SignalPlan | None = None
    manual_connection_keys: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not all(math.isfinite(value) for value in (self.x, self.y, self.elevation)):
            raise ValueError("Súradnice a výška uzla musia byť konečné čísla.")
        if self.type not in NODE_TYPES:
            raise ValueError(f"Neznámy typ križovatky: {self.type}.")

    @property
    def point(self) -> Point:
        return self.x, self.y

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x": self.x, "y": self.y, "elevation": self.elevation,
                "segment_ids": sorted(self.segment_ids), "flags": sorted(self.flags),
                "type": self.type, "connections": [item.to_dict() for item in self.connections],
                "manual_connections": self.manual_connections,
                "signal_plan": self.signal_plan.to_dict() if self.signal_plan else None,
                "manual_connection_keys": self.manual_connection_keys[:]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Node:
        return cls(str(data["id"]), float(data["x"]), float(data["y"]),
                   float(data.get("elevation", 0.0)), set(data.get("segment_ids", [])),
                   set(data.get("flags", [])), str(data.get("type", "priority")),
                   [Connection.from_dict(item) for item in data.get("connections", [])],
                   bool(data.get("manual_connections", False)),
                   SignalPlan.from_dict(data.get("signal_plan")),
                   list(map(str, data.get("manual_connection_keys", []))))


@dataclass
class Segment:
    id: str
    start_node: str
    end_node: str
    start_direction: Point
    end_direction: Point
    road_type: str
    role: str = "road"
    # None means "follow the junction default"; booleans are an explicit
    # player override, including False at a signalized junction.
    crosswalk_start: bool | None = None
    crosswalk_end: bool | None = None
    structure: str = "ground"

    def __post_init__(self) -> None:
        if self.structure not in ("ground", "bridge", "tunnel"):
            raise ValueError(f"Neznáma konštrukcia cesty: {self.structure}.")

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "start_node": self.start_node, "end_node": self.end_node,
                "start_direction": list(self.start_direction), "end_direction": list(self.end_direction),
                "road_type": self.road_type, "role": self.role,
                "crosswalk_start": self.crosswalk_start, "crosswalk_end": self.crosswalk_end,
                "structure": self.structure}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Segment:
        return cls(str(data["id"]), str(data["start_node"]), str(data["end_node"]),
                   tuple(map(float, data["start_direction"])), tuple(map(float, data["end_direction"])),
                   str(data["road_type"]), str(data.get("role", "road")),
                   (None if data.get("crosswalk_start") is None else bool(data["crosswalk_start"])),
                   (None if data.get("crosswalk_end") is None else bool(data["crosswalk_end"])),
                   str(data.get("structure", "ground")))


@dataclass
class Network:
    nodes: dict[str, Node] = field(default_factory=dict)
    segments: dict[str, Segment] = field(default_factory=dict)
    road_types: dict[str, RoadType] = field(default_factory=dict)
    next_node_id: int = 1
    next_segment_id: int = 1

    @staticmethod
    def _lane_key(segment: Segment, lane: Lane) -> str:
        return f"{segment.id}:{lane.id}"

    def auto_connections(self, node_id: str) -> list[Connection]:
        """Generate every legal in/out lane pair from graph topology."""
        if node_id not in self.nodes:
            raise ValueError(f"Uzol {node_id} sa v cestnej sieti nenašiel.")
        incoming: list[tuple[Segment, Lane, Point]] = []
        outgoing: list[tuple[Segment, Lane, Point]] = []
        for segment_id in sorted(self.nodes[node_id].segment_ids):
            segment = self.segments[segment_id]
            road_type = self.road_types[segment.road_type]
            for lane in road_type.lanes:
                if lane.kind not in ("car", "bus", "bicycle"):
                    continue
                forward = lane.direction == "forward"
                if segment.end_node == node_id and forward:
                    incoming.append((segment, lane, segment.end_direction))
                elif segment.start_node == node_id and not forward:
                    incoming.append((segment, lane, (-segment.start_direction[0],
                                                      -segment.start_direction[1])))
                if segment.start_node == node_id and forward:
                    outgoing.append((segment, lane, segment.start_direction))
                elif segment.end_node == node_id and not forward:
                    outgoing.append((segment, lane, (-segment.end_direction[0],
                                                      -segment.end_direction[1])))

        result = []
        for in_segment, in_lane, in_vector in incoming:
            for out_segment, out_lane, out_vector in outgoing:
                if in_segment.id == out_segment.id:
                    continue
                if in_segment.role == out_segment.role == "roundabout" and in_lane.id != out_lane.id:
                    continue  # Keep a lane through arc subdivision nodes.
                if in_segment.role == "roundabout" and out_segment.role != "roundabout":
                    road = self.road_types[in_segment.road_type]
                    if in_lane.offset != min(lane.offset for lane in road.lanes):
                        continue  # Leave from the outer lane after changing lanes.
                if out_segment.role == "roundabout" and in_segment.role != "roundabout":
                    road = self.road_types[out_segment.road_type]
                    if out_lane.offset != min(lane.offset for lane in road.lanes):
                        continue
                # SUMO connections are lane-to-lane. Do not synthesize a
                # turn into a dedicated lane that the approaching vehicle
                # class cannot enter (for example car → bicycle lane).
                if not set(in_lane.allowed_vehicles).intersection(out_lane.allowed_vehicles):
                    continue
                dot = in_vector[0] * out_vector[0] + in_vector[1] * out_vector[1]
                cross = in_vector[0] * out_vector[1] - in_vector[1] * out_vector[0]
                angle = math.atan2(cross, dot)
                turn = "left" if angle > 0.52 else "right" if angle < -0.52 else "straight"
                result.append(Connection(self._lane_key(in_segment, in_lane),
                                         self._lane_key(out_segment, out_lane), turn))
        return result

    def connections_for_node(self, node_id: str) -> list[Connection]:
        node = self.nodes[node_id]
        automatic = self.auto_connections(node_id)
        if not node.manual_connections:
            return automatic
        automatic_by_key = {f"{item.in_lane}>{item.out_lane}": item for item in automatic}
        allowed = [automatic_by_key.get(f"{item.in_lane}>{item.out_lane}", item)
                   for item in node.connections]
        allowed_keys = {f"{item.in_lane}>{item.out_lane}" for item in allowed}
        known_connections = set(node.manual_connection_keys)
        # A manually edited junction keeps its choices for existing lanes.
        # Connections that use a lane added later follow the normal automatic
        # rules, so extending the road graph does not silently strand a new arm.
        for connection in automatic:
            key = f"{connection.in_lane}>{connection.out_lane}"
            if key not in allowed_keys and key not in known_connections:
                allowed.append(connection)
                allowed_keys.add(key)
        return allowed

    def connection_keys_at_node(self, node_id: str) -> set[str]:
        if node_id not in self.nodes:
            raise ValueError(f"Uzol {node_id} sa v cestnej sieti nenašiel.")
        return {f"{item.in_lane}>{item.out_lane}" for item in self.auto_connections(node_id)}

    def set_node_connections(self, node_id: str, connections: list[Connection] | None) -> None:
        node = self.nodes[node_id]
        node.manual_connections = connections is not None
        node.connections = list(connections or [])
        node.manual_connection_keys = (sorted(self.connection_keys_at_node(node_id))
                                       if connections is not None else [])

    def set_node_type(self, node_id: str, node_type: str) -> None:
        if node_type not in NODE_TYPES:
            raise ValueError(f"Neznámy typ križovatky: {node_type}.")
        self.nodes[node_id].type = node_type
        if node_type != "traffic_light":
            self.nodes[node_id].signal_plan = None

    def set_crosswalk(self, segment_id: str, at_start: bool, enabled: bool | None = True) -> None:
        segment = self.segments[segment_id]
        if at_start:
            segment.crosswalk_start = None if enabled is None else bool(enabled)
        else:
            segment.crosswalk_end = None if enabled is None else bool(enabled)

    def add_node(self, point: Point, elevation: float = 0.0, *, node_id: str | None = None) -> Node:
        node_id = node_id or f"n{self.next_node_id}"
        if node_id in self.nodes:
            raise ValueError(f"Uzol s ID {node_id} už existuje.")
        self.next_node_id += 1
        node = Node(node_id, float(point[0]), float(point[1]), float(elevation))
        self.nodes[node.id] = node
        return node

    def add_segment(self, start_node: str, end_node: str, start_direction: Point,
                    end_direction: Point, road_type: str, *, segment_id: str | None = None,
                    role: str = "road") -> Segment:
        if start_node not in self.nodes or end_node not in self.nodes:
            raise ValueError("Oba koncové uzly cestného úseku musia existovať.")
        if road_type not in self.road_types:
            raise ValueError(f"Neznámy typ cesty: {road_type}.")
        if start_node == end_node:
            raise ValueError("Cestný úsek nemôže začínať a končiť v tom istom uzle.")
        segment_id = segment_id or f"s{self.next_segment_id}"
        if segment_id in self.segments:
            raise ValueError(f"Cestný úsek s ID {segment_id} už existuje.")
        self.next_segment_id += 1
        segment = Segment(segment_id, start_node, end_node, tuple(start_direction), tuple(end_direction),
                          road_type, role)
        self.segments[segment.id] = segment
        self.nodes[start_node].segment_ids.add(segment.id)
        self.nodes[end_node].segment_ids.add(segment.id)
        return segment

    def remove_segment(self, segment_id: str) -> Segment:
        segment = self.segments.pop(segment_id)
        self.nodes[segment.start_node].segment_ids.discard(segment_id)
        self.nodes[segment.end_node].segment_ids.discard(segment_id)
        return segment

    def to_dict(self) -> dict[str, Any]:
        return {"format": "krizovatka-roads", "version": 5,
                # Stable serialization keeps undo/redo and saved map replay
                # independent of the order in which graph records return.
                "nodes": [self.nodes[key].to_dict() for key in sorted(self.nodes)],
                "segments": [self.segments[key].to_dict() for key in sorted(self.segments)],
                "road_types": [self.road_types[key].to_dict() for key in sorted(self.road_types)],
                "next_node_id": self.next_node_id, "next_segment_id": self.next_segment_id}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Network:
        # Older road-core snapshots omitted node controls, lane overrides,
        # crossing flags, and schema metadata. Dataclass loaders supply safe
        # defaults so those snapshots remain loadable.
        if data.get("format") not in (None, "krizovatka-roads"):
            raise ValueError("Súbor neobsahuje cestný graf.")
        version = int(data.get("version", 1))
        if version > 5:
            raise ValueError("Súbor cestnej siete má novšiu nepodporovanú verziu.")
        road_types = {road_type.id: road_type for road_type in
                      (RoadType.from_dict(item) for item in data.get("road_types", []))}
        if version < 3:
            # Versions 1–2 put forward traffic on the left side of the road
            # and centered asymmetric directions around one shared midpoint.
            # Rebuild their lane offsets around a divider using right-hand flow.
            for road in road_types.values():
                for direction, sign in (("forward", -1), ("backward", 1)):
                    lanes = [lane for lane in road.lanes if lane.direction == direction]
                    lanes.sort(key=lambda lane: lane.offset,
                               reverse=direction == "backward")
                    for index, lane in enumerate(lanes):
                        lane.offset = sign * (index + 0.5) * lane.width
        network = cls(
            nodes={node.id: node for node in (Node.from_dict(item) for item in data.get("nodes", []))},
            segments={},
            road_types=road_types,
            next_node_id=int(data.get("next_node_id", 1)),
            next_segment_id=int(data.get("next_segment_id", 1)),
        )
        for raw in data.get("segments", []):
            segment = Segment.from_dict(raw)
            if version < 4:
                # In v3 false meant "no explicit mark". Preserve the old
                # signal-junction default instead of treating it as disabled.
                if segment.crosswalk_start is False:
                    segment.crosswalk_start = None
                if segment.crosswalk_end is False:
                    segment.crosswalk_end = None
            network.segments[segment.id] = segment
            network.nodes[segment.start_node].segment_ids.add(segment.id)
            network.nodes[segment.end_node].segment_ids.add(segment.id)
        if version < 5:
            # Prior versions stored the full allowed-connection list without
            # a connection topology snapshot. Seed it from the loaded graph so
            # later graph edits can distinguish new turns from old choices.
            for node in network.nodes.values():
                if node.manual_connections and not node.manual_connection_keys:
                    node.manual_connection_keys = sorted(network.connection_keys_at_node(node.id))
        return network

    def replace_with(self, other: Network) -> None:
        restored = self.from_dict(other.to_dict())
        self.nodes, self.segments, self.road_types = restored.nodes, restored.segments, restored.road_types
        self.next_node_id, self.next_segment_id = restored.next_node_id, restored.next_segment_id
