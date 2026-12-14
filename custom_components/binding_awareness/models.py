"""Data model shared by providers, core and features."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

Protocol = Literal["matter", "zha"]


@dataclass(frozen=True)
class SourceRef:
    """A switch or remote, identified by its HA device registry id."""

    protocol: Protocol
    device_id: str


@dataclass(frozen=True)
class TargetRef:
    """A bound endpoint on another node."""

    protocol: Protocol
    node: str  # matter node id (decimal string) / zigbee ieee
    endpoint: int

    def as_dict(self) -> dict[str, Any]:
        return {"protocol": self.protocol, "node": self.node, "endpoint": self.endpoint}


@dataclass
class BindingEntry:
    """One row of a device's binding table, after group expansion."""

    source: SourceRef
    source_endpoint: int | None
    cluster: int | None  # None = all clusters
    kind: Literal["direct", "group"]
    group_id: int | None
    targets: set[TargetRef] = field(default_factory=set)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_endpoint": self.source_endpoint,
            "cluster": self.cluster,
            "kind": self.kind,
            "group_id": self.group_id,
            "targets": sorted(
                (t.as_dict() for t in self.targets),
                key=lambda t: (t["node"], t["endpoint"]),
            ),
        }


@dataclass
class BindingSnapshot:
    """Everything a provider knows about one source device at a point in time."""

    source: SourceRef
    entries: list[BindingEntry]
    fetched_at: datetime
    complete: bool  # False if read failed / partial
    stale: bool = False  # True while the provider's backend is unreachable


class PressKind(StrEnum):
    """Normalized press kinds."""

    PRESS = "press"  # tap (on/off)
    HOLD_START = "hold_start"
    HOLD_END = "hold_end"
    MULTI = "multi"  # double/triple tap


@dataclass
class PressEvent:
    """A normalized button event from a source device."""

    source: SourceRef
    button: str  # "up" | "down" | "config" | provider specific
    kind: PressKind
    count: int | None
    time: datetime
