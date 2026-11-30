"""Undoable changes to a road network."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from roads.model import Network


class Command(Protocol):
    label: str

    def do(self, network: Network) -> None: ...
    def undo(self, network: Network) -> None: ...
    def to_dict(self) -> dict[str, Any]: ...


@dataclass
class NetworkSnapshotCommand:
    """Stores only changed graph records, keeping undo history compact."""
    label: str
    changes: dict[str, dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]]]
    counters: tuple[tuple[int, int], tuple[int, int]]

    @classmethod
    def between(cls, label: str, before: dict[str, Any], after: dict[str, Any]) -> NetworkSnapshotCommand:
        changes: dict[str, dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]]] = {}
        for collection in ("nodes", "segments", "road_types"):
            old = {item["id"]: item for item in before[collection]}
            new = {item["id"]: item for item in after[collection]}
            delta = {key: (old.get(key), new.get(key)) for key in old.keys() | new.keys()
                     if old.get(key) != new.get(key)}
            if delta:
                changes[collection] = delta
        counters = ((before["next_node_id"], before["next_segment_id"]),
                    (after["next_node_id"], after["next_segment_id"]))
        return cls(label, changes, counters)

    def do(self, network: Network) -> None:
        self._apply(network, 1)

    def undo(self, network: Network) -> None:
        self._apply(network, 0)

    def _apply(self, network: Network, side: int) -> None:
        state = network.to_dict()
        for collection, delta in self.changes.items():
            records = {record["id"]: record for record in state[collection]}
            for record_id, pair in delta.items():
                replacement = pair[side]
                if replacement is None:
                    records.pop(record_id, None)
                else:
                    records[record_id] = replacement
            state[collection] = list(records.values())
        state["next_node_id"], state["next_segment_id"] = self.counters[side]
        network.replace_with(Network.from_dict(state))

    def to_dict(self) -> dict[str, Any]:
        return {"type": "network_delta", "label": self.label,
                "changes": {collection: {record_id: pair for record_id, pair in delta.items()}
                            for collection, delta in self.changes.items()},
                "counters": self.counters}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NetworkSnapshotCommand:
        if data.get("type") == "network_snapshot":
            return cls.between(str(data["label"]), data["before"], data["after"])
        changes = {collection: {record_id: tuple(pair) for record_id, pair in delta.items()}
                   for collection, delta in data.get("changes", {}).items()}
        counters = tuple(tuple(map(int, pair)) for pair in data["counters"])
        return cls(str(data["label"]), changes, counters)


@dataclass
class CommandHistory:
    commands: list[NetworkSnapshotCommand]
    applied: int = 0

    def __init__(self) -> None:
        self.commands = []
        self.applied = 0

    def execute(self, command: NetworkSnapshotCommand, network: Network) -> None:
        command.do(network)
        del self.commands[self.applied:]
        self.commands.append(command)
        self.applied += 1

    def undo(self, network: Network) -> bool:
        if self.applied == 0:
            return False
        self.applied -= 1
        self.commands[self.applied].undo(network)
        return True

    def redo(self, network: Network) -> bool:
        if self.applied >= len(self.commands):
            return False
        self.commands[self.applied].do(network)
        self.applied += 1
        return True

    def to_dict(self) -> dict[str, Any]:
        return {"commands": [command.to_dict() for command in self.commands], "applied": self.applied}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommandHistory:
        history = cls()
        history.commands = [NetworkSnapshotCommand.from_dict(command) for command in data.get("commands", [])]
        history.applied = max(0, min(len(history.commands), int(data.get("applied", 0))))
        return history
