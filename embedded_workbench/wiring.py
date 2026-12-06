"""Read and validate the physical wiring before preparing a build."""

import csv
from dataclasses import dataclass
from pathlib import Path

Endpoint = tuple[str, str]
_FIELDS = ("source", "source_pin", "target", "target_pin", "signal")


@dataclass(frozen=True)
class Connection:
    source: Endpoint
    target: Endpoint
    signal: str


def read_connections(path: Path, components: set[str]) -> list[Connection]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or not set(_FIELDS) <= set(reader.fieldnames):
            raise ValueError(f"{path.name} must contain {', '.join(_FIELDS)}")

        connections = []
        seen = set()
        for row in reader:
            if not all(row[field] and row[field].strip() for field in _FIELDS):
                raise ValueError(f"{path.name}:{reader.line_num}: missing endpoint or signal")
            start = (row["source"], row["source_pin"])
            end = (row["target"], row["target_pin"])
            pair = frozenset((start, end))
            if start[0] not in components or end[0] not in components:
                raise ValueError(f"{path.name}:{reader.line_num}: unknown component")
            if len(pair) != 2 or pair in seen:
                raise ValueError(f"{path.name}:{reader.line_num}: self-connection or duplicate wire")
            seen.add(pair)
            connections.append(Connection(start, end, row["signal"]))
    return connections


def connected_endpoint(connections: list[Connection], terminal: Endpoint, signal: str) -> Endpoint | None:
    peers = []
    for wire in connections:
        if wire.signal == signal:
            if wire.source == terminal:
                peers.append(wire.target)
            elif wire.target == terminal:
                peers.append(wire.source)
    if len(peers) > 1:
        raise ValueError(f"{terminal[0]}:{terminal[1]} has ambiguous {signal} connections")
    return peers[0] if peers else None
