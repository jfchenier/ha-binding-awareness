"""Pure helpers for ZHA / zigpy binding tables.

Kept free of Home Assistant and zigpy imports so they can be unit tested with
plain objects shaped like ``zigpy.zdo.types.Binding``:

    Binding(SrcAddress: EUI64, SrcEndpoint: uint8, ClusterId: uint16,
            DstAddress: MultiAddress(addrmode, nwk | ieee+endpoint))

``addrmode`` 0x01 is a group address (the group id is in ``nwk``), 0x03 is an
IEEE address plus endpoint.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..models import BindingEntry, SourceRef, TargetRef

ADDRMODE_GROUP = 0x01
ADDRMODE_IEEE = 0x03


@dataclass(frozen=True)
class RawZhaBinding:
    """One normalized row of a Mgmt_Bind_rsp."""

    src_endpoint: int
    cluster: int
    group: int | None
    dst_ieee: str | None
    dst_endpoint: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "src_endpoint": self.src_endpoint,
            "cluster": self.cluster,
            "group": self.group,
            "dst_ieee": self.dst_ieee,
            "dst_endpoint": self.dst_endpoint,
        }


def normalize_binding(entry: Any) -> RawZhaBinding | None:
    """Convert a zigpy Binding (or look-alike) to a RawZhaBinding."""
    dst = entry.DstAddress
    mode = int(dst.addrmode)
    if mode == ADDRMODE_GROUP:
        return RawZhaBinding(int(entry.SrcEndpoint), int(entry.ClusterId), int(dst.nwk), None, None)
    if mode == ADDRMODE_IEEE:
        return RawZhaBinding(
            int(entry.SrcEndpoint),
            int(entry.ClusterId),
            None,
            str(dst.ieee).lower(),
            int(dst.endpoint),
        )
    return None


def build_entries(
    source: SourceRef,
    source_ieee: str,
    raw: Iterable[RawZhaBinding],
    group_members: Callable[[int], Iterable[tuple[str, int]]],
    excluded_ieees: set[str],
) -> list[BindingEntry]:
    """Turn a device's binding rows into BindingEntries.

    * Group rows are expanded with ``group_members(group_id)`` (zigpy's group
      membership, maintained by ZHA).
    * The source device itself and ``excluded_ieees`` (the coordinator) are
      never targets: the coordinator binding is how HA hears presses, and the
      switch's own load isn't a binding target.
    """
    source_ieee = source_ieee.lower()
    skip = {source_ieee, *(i.lower() for i in excluded_ieees)}
    entries: list[BindingEntry] = []
    for row in raw:
        if row.group is not None:
            targets = {
                TargetRef("zha", ieee.lower(), ep)
                for ieee, ep in group_members(row.group)
                if ieee.lower() not in skip
            }
            entries.append(
                BindingEntry(source, row.src_endpoint, row.cluster, "group", row.group, targets)
            )
        elif row.dst_ieee is not None and row.dst_endpoint is not None:
            if row.dst_ieee in skip:
                continue
            entries.append(
                BindingEntry(
                    source,
                    row.src_endpoint,
                    row.cluster,
                    "direct",
                    None,
                    {TargetRef("zha", row.dst_ieee, row.dst_endpoint)},
                )
            )
    return entries


def coordinator_bound(raw: Iterable[RawZhaBinding], coordinator_ieee: str) -> bool:
    """True if the device has any direct binding to the coordinator."""
    c = coordinator_ieee.lower()
    return any(r.dst_ieee == c for r in raw)


_LIGHT_UID = re.compile(r"^([0-9a-f]{2}(?::[0-9a-f]{2}){7})-(\d+)(?:-(.*))?$")


def parse_light_unique_id(unique_id: str) -> tuple[str, int, str | None] | None:
    """Return (ieee, endpoint, suffix) for a ZHA entity unique_id.

    ZHA lights use ``{ieee}-{endpoint}`` (verified on this system, e.g.
    ``04:cd:15:ff:fe:db:88:80-1``); some quirks add a ``-{suffix}``.
    """
    m = _LIGHT_UID.match(unique_id.lower())
    if m is None:
        return None
    return m.group(1), int(m.group(2)), m.group(3)


def build_light_index(entries: Iterable[tuple[str, str]]) -> dict[tuple[str, int], str]:
    """Map (ieee, endpoint) -> light entity_id from (unique_id, entity_id) pairs.

    An entity without a suffix wins over a suffixed one on the same endpoint.
    """
    index: dict[tuple[str, int], str] = {}
    plain: set[tuple[str, int]] = set()
    for unique_id, entity_id in entries:
        if (parsed := parse_light_unique_id(unique_id)) is None:
            continue
        ieee, ep, suffix = parsed
        key = (ieee, ep)
        if suffix is None:
            index[key] = entity_id
            plain.add(key)
        elif key not in plain and key not in index:
            index[key] = entity_id
    return index


# zha_event fallback (devices with no event entities).
_ZHA_COMMAND_KINDS: Mapping[str, tuple[str, int | None]] = {
    "hold": ("hold_start", None),
    "release": ("hold_end", None),
    "press": ("press", 1),
    "single": ("press", 1),
    "double": ("multi", 2),
    "triple": ("multi", 3),
    "quadruple": ("multi", 4),
    "quintuple": ("multi", 5),
    "move": ("hold_start", None),
    "move_with_on_off": ("hold_start", None),
    "stop": ("hold_end", None),
    "stop_with_on_off": ("hold_end", None),
    "on": ("press", 1),
    "off": ("press", 1),
    "toggle": ("press", 1),
}


def zha_event_kind(command: str) -> tuple[str, str, int | None] | None:
    """Map a zha_event ``command`` to (button, kind, count).

    Handles both plain ZCL commands (``move_with_on_off``) and the
    ``button_<n>_<action>`` style used by Inovelli and many quirks.
    """
    command = command.lower()
    if command in _ZHA_COMMAND_KINDS:
        kind, count = _ZHA_COMMAND_KINDS[command]
        return command, kind, count
    m = re.match(r"^(.*?)_(hold|release|press|single|double|triple|quadruple|quintuple)$", command)
    if m is None:
        return None
    kind, count = _ZHA_COMMAND_KINDS[m.group(2)]
    return m.group(1), kind, count
