"""Graphics-independent graph model for editable roads."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Point = tuple[float, float]


@dataclass
class Lane:
    id: str
    offset: float
    width: float = 3.2
    direction: str = "forward"
    kind: str = "car"
    speed_limit: float = 13.89
    allowed_vehicles: tuple[str, ...] = ("passenger", "bus", "truck")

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

    @classmethod
    def standard(cls, lane_count: int = 1, direction: str = "both", *,
                 lane_width: float = 3.2, sidewalk_width: float = 2.5,
                 reverse_lane_count: int | None = None, speed_limit: float = 13.89) -> RoadType:
        lane_count = min(4, max(0, int(lane_count)))
        if direction == "both":
            forward, backward = lane_count, lane_count if reverse_lane_count is None else reverse_lane_count
        elif direction in ("forward",):
            forward, backward = lane_count, 0
        elif direction in ("backward", "reverse"):
            forward, backward = 0, lane_count
        else:
            raise ValueError(f"Neznámy smer premávky: {direction}.")
        if reverse_lane_count is not None and direction == "both":
            backward = min(4, max(0, int(reverse_lane_count)))
        return cls.from_lane_counts(forward, backward, lane_width=lane_width,
                                    sidewalk_width=sidewalk_width, speed_limit=speed_limit)

    @classmethod
    def from_lane_counts(cls, forward: int, backward: int, *, lane_width: float = 3.2,
                         sidewalk_width: float = 2.5, speed_limit: float = 13.89) -> RoadType:
        """Build centered, contiguous lanes for independently sized directions."""
        forward, backward = min(4, max(0, int(forward))), min(4, max(0, int(backward)))
        total = forward + backward
        if total == 0:
            raise ValueError("Cesta musí mať aspoň jeden jazdný pruh.")
        lanes: list[Lane] = []
        for flow, count, first_slot in (("backward", backward, 0), ("forward", forward, backward)):
            for index in range(count):
                offset = (first_slot + index + 0.5 - total / 2) * lane_width
                lanes.append(Lane(f"{flow}-{index}", offset, lane_width, flow,
                                  speed_limit=speed_limit))
        return cls(f"road-{forward}-{backward}-{lane_width:g}-{sidewalk_width:g}-{speed_limit:g}",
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

    @property
    def point(self) -> Point:
        return self.x, self.y

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x": self.x, "y": self.y, "elevation": self.elevation,
                "segment_ids": sorted(self.segment_ids), "flags": sorted(self.flags)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Node:
        return cls(str(data["id"]), float(data["x"]), float(data["y"]),
                   float(data.get("elevation", 0.0)), set(data.get("segment_ids", [])),
                   set(data.get("flags", [])))


@dataclass
class Segment:
    id: str
    start_node: str
    end_node: str
    start_direction: Point
    end_direction: Point
    road_type: str
    role: str = "road"

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "start_node": self.start_node, "end_node": self.end_node,
                "start_direction": list(self.start_direction), "end_direction": list(self.end_direction),
                "road_type": self.road_type, "role": self.role}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Segment:
        return cls(str(data["id"]), str(data["start_node"]), str(data["end_node"]),
                   tuple(map(float, data["start_direction"])), tuple(map(float, data["end_direction"])),
                   str(data["road_type"]), str(data.get("role", "road")))


@dataclass
class Network:
    nodes: dict[str, Node] = field(default_factory=dict)
    segments: dict[str, Segment] = field(default_factory=dict)
    road_types: dict[str, RoadType] = field(default_factory=dict)
    next_node_id: int = 1
    next_segment_id: int = 1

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
        return {"nodes": [node.to_dict() for node in self.nodes.values()],
                "segments": [segment.to_dict() for segment in self.segments.values()],
                "road_types": [road_type.to_dict() for road_type in self.road_types.values()],
                "next_node_id": self.next_node_id, "next_segment_id": self.next_segment_id}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Network:
        network = cls(
            nodes={node.id: node for node in (Node.from_dict(item) for item in data.get("nodes", []))},
            segments={},
            road_types={road_type.id: road_type for road_type in
                        (RoadType.from_dict(item) for item in data.get("road_types", []))},
            next_node_id=int(data.get("next_node_id", 1)),
            next_segment_id=int(data.get("next_segment_id", 1)),
        )
        for raw in data.get("segments", []):
            segment = Segment.from_dict(raw)
            network.segments[segment.id] = segment
            network.nodes[segment.start_node].segment_ids.add(segment.id)
            network.nodes[segment.end_node].segment_ids.add(segment.id)
        return network

    def replace_with(self, other: Network) -> None:
        restored = self.from_dict(other.to_dict())
        self.nodes, self.segments, self.road_types = restored.nodes, restored.segments, restored.road_types
        self.next_node_id, self.next_segment_id = restored.next_node_id, restored.next_segment_id
