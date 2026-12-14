"""Pure parsing helpers for Matter Binding / GroupTable attributes.

Kept free of Home Assistant and matter-server imports so they can be unit
tested against raw dumps captured from the Matter Server.

The Matter Server stores struct values with their TLV tag numbers as keys
(``{"1": 5, "3": 1, "254": 1}``). Some dumps (e.g. from the dashboard) use the
field names instead (``{"node": 5, "endpoint": 1, "fabricIndex": 1}``). Both
shapes are accepted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# Binding cluster TargetStruct tags
_T_NODE = 1
_T_GROUP = 2
_T_ENDPOINT = 3
_T_CLUSTER = 4
_FABRIC_INDEX = 254

# GroupKeyManagement GroupInfoMapStruct tags
_G_GROUP_ID = 1
_G_ENDPOINTS = 2
_G_GROUP_NAME = 3


def _field(struct: Mapping[Any, Any], tag: int, *names: str) -> Any:
    for key in (str(tag), tag, *names):
        if key in struct:
            return struct[key]
    return None


@dataclass(frozen=True)
class RawBinding:
    """One TargetStruct from a Binding attribute."""

    source_endpoint: int
    node: int | None
    group: int | None
    endpoint: int | None
    cluster: int | None
    fabric_index: int | None


def parse_binding_list(
    raw: Iterable[Mapping[Any, Any]] | None,
    source_endpoint: int,
    fabric_index: int | None,
) -> list[RawBinding]:
    """Parse a Binding attribute value, keeping only HA's fabric."""
    result: list[RawBinding] = []
    for item in raw or ():
        if not isinstance(item, Mapping):
            continue
        fab = _field(item, _FABRIC_INDEX, "fabricIndex", "fabric_index")
        if fabric_index is not None and fab is not None and fab != fabric_index:
            continue
        result.append(
            RawBinding(
                source_endpoint=source_endpoint,
                node=_field(item, _T_NODE, "node"),
                group=_field(item, _T_GROUP, "group"),
                endpoint=_field(item, _T_ENDPOINT, "endpoint"),
                cluster=_field(item, _T_CLUSTER, "cluster"),
                fabric_index=fab,
            )
        )
    return result


def parse_group_table(
    raw: Iterable[Mapping[Any, Any]] | None,
    fabric_index: int | None,
) -> dict[int, set[int]]:
    """Parse a GroupTable attribute into ``{group_id: {endpoints}}``."""
    groups: dict[int, set[int]] = {}
    for item in raw or ():
        if not isinstance(item, Mapping):
            continue
        fab = _field(item, _FABRIC_INDEX, "fabricIndex", "fabric_index")
        if fabric_index is not None and fab is not None and fab != fabric_index:
            continue
        group_id = _field(item, _G_GROUP_ID, "groupId", "group_id")
        if group_id is None:
            continue
        endpoints = _field(item, _G_ENDPOINTS, "endpoints") or []
        groups.setdefault(int(group_id), set()).update(int(e) for e in endpoints)
    return groups


def group_members(
    group_tables: Mapping[int, Mapping[int, set[int]]],
    group_id: int,
) -> set[tuple[int, int]]:
    """Return every ``(node_id, endpoint)`` whose GroupTable lists ``group_id``."""
    return {
        (node_id, endpoint)
        for node_id, table in group_tables.items()
        for endpoint in table.get(group_id, ())
    }
