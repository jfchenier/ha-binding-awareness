"""Matter provider: reads Binding + GroupTable from the Matter Server cache.

The Matter integration's client keeps a wildcard subscription to every
attribute of every node, so Binding (0x001E/0x0000) and GroupTable
(0x003F/0x0001) are already in ``node.node_data.attributes`` and kept current
through ATTRIBUTE_UPDATED events. No extra reads or a second WebSocket are
needed. If an attribute is missing from the cache, the snapshot is marked
incomplete.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.util import dt as dt_util

from ..const import (
    ATTR_BINDING,
    ATTR_CURRENT_FABRIC_INDEX,
    ATTR_GROUP_TABLE,
    CLUSTER_BINDING,
    CLUSTER_GROUP_KEY_MANAGEMENT,
    CLUSTER_OPERATIONAL_CREDENTIALS,
    REBUILD_DEBOUNCE_SECONDS,
)
from ..models import BindingEntry, BindingSnapshot, SourceRef, TargetRef
from ..presses import EventEntityPresses
from . import Provider
from .matter_parse import group_members, parse_binding_list, parse_group_table

if TYPE_CHECKING:
    from ..core import BindingCore

_LOGGER = logging.getLogger(__name__)

MATTER_DOMAIN = "matter"
# matter/const.py ID_TYPE_DEVICE_ID
_ID_TYPE_DEVICE_ID = "deviceid"

_BINDING_SUFFIX = f"/{CLUSTER_BINDING}/{ATTR_BINDING}"
_GROUP_TABLE_PATH = f"0/{CLUSTER_GROUP_KEY_MANAGEMENT}/{ATTR_GROUP_TABLE}"
_FABRIC_INDEX_PATH = f"0/{CLUSTER_OPERATIONAL_CREDENTIALS}/{ATTR_CURRENT_FABRIC_INDEX}"


def build_entries(
    source: SourceRef,
    source_node: int,
    bindings_by_endpoint: dict[int, list[Any]],
    group_tables: dict[int, dict[int, set[int]]],
    fabric_index: int | None,
) -> list[BindingEntry]:
    """Turn raw Binding attributes of one node into BindingEntries.

    Targets on the source node itself (its own load endpoint) are dropped.
    """
    entries: list[BindingEntry] = []
    for endpoint, raw in sorted(bindings_by_endpoint.items()):
        for rb in parse_binding_list(raw, endpoint, fabric_index):
            if rb.group is not None:
                members = group_members(group_tables, rb.group)
                targets = {
                    TargetRef("matter", str(node), ep)
                    for node, ep in members
                    if node != source_node
                }
                entries.append(
                    BindingEntry(source, endpoint, rb.cluster, "group", rb.group, targets)
                )
            elif rb.node is not None and rb.endpoint is not None:
                if rb.node == source_node:
                    continue
                entries.append(
                    BindingEntry(
                        source,
                        endpoint,
                        rb.cluster,
                        "direct",
                        None,
                        {TargetRef("matter", str(rb.node), rb.endpoint)},
                    )
                )
    return entries


def parse_light_unique_id(fabric_hex: str, unique_id: str) -> tuple[int, int] | None:
    """Return (node_id, endpoint) from an HA Matter entity unique_id.

    Format (homeassistant/components/matter/helpers.py, get_entity_unique_id,
    verified against HA 2026.12.2):
    ``{FABRIC:016X}-{NODE:016X}-{postfix}-{endpoint}-{key}-{cluster}-{attribute}``
    where postfix is ``MatterNodeDevice`` or a bridged endpoint id.
    """
    m = re.match(rf"^{re.escape(fabric_hex)}-([0-9A-Fa-f]{{16}})-[^-]+-(\d+)-", unique_id)
    if m is None:
        return None
    return int(m.group(1), 16), int(m.group(2))


class MatterProvider(Provider):
    """Binding provider for Matter."""

    protocol = "matter"

    def __init__(self, hass: HomeAssistant, core: BindingCore) -> None:
        super().__init__(hass, core)
        self._unsubs: list[CALLBACK_TYPE] = []
        self._attr_subs: dict[str, CALLBACK_TYPE] = {}
        self._presses = EventEntityPresses(hass, "matter", MATTER_DOMAIN, core.async_dispatch_press)
        self._raw: dict[str, Any] = {}
        self._light_index: dict[tuple[int, int], str] = {}
        self._debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=REBUILD_DEBOUNCE_SECONDS,
            immediate=False,
            function=self._async_rebuild,
        )

    @classmethod
    def is_available(cls, hass: HomeAssistant) -> bool:
        return bool(hass.config_entries.async_loaded_entries(MATTER_DOMAIN))

    def _client(self) -> Any | None:
        entries = self.hass.config_entries.async_loaded_entries(MATTER_DOMAIN)
        if not entries:
            return None
        try:
            return entries[0].runtime_data.adapter.matter_client
        except AttributeError:
            _LOGGER.warning("Matter integration runtime data has an unexpected shape")
            return None

    def _fabric_hex(self, client: Any) -> str | None:
        info = getattr(client, "server_info", None)
        if info is None:
            return None
        return f"{info.compressed_fabric_id:016X}"

    async def async_start(self) -> None:
        client = self._client()
        if client is None:
            _LOGGER.info("Matter integration not loaded; Matter provider disabled")
            return
        from matter_server.common.models import EventType  # noqa: PLC0415

        @callback
        def _on_event(event: Any, data: Any) -> None:
            self._debouncer.async_schedule_call()

        for evt in (EventType.NODE_ADDED, EventType.NODE_UPDATED, EventType.NODE_REMOVED):
            self._unsubs.append(client.subscribe_events(callback=_on_event, event_filter=evt))
        self._unsubs.append(
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry_updated)
        )
        await self._async_rebuild()

    @callback
    def _on_attr(self, event: Any, data: Any) -> None:
        self._debouncer.async_schedule_call()

    def _sync_attribute_subscriptions(self, client: Any, paths: set[str]) -> None:
        """Subscribe to Binding / GroupTable updates for every path seen so far.

        The client matches attr_path_filter exactly (any node), so one
        subscription per distinct "endpoint/cluster/attribute" path.
        """
        from matter_server.common.models import EventType  # noqa: PLC0415

        for path in paths - self._attr_subs.keys():
            self._attr_subs[path] = client.subscribe_events(
                callback=self._on_attr,
                event_filter=EventType.ATTRIBUTE_UPDATED,
                attr_path_filter=path,
            )

    @callback
    def _on_registry_updated(self, event: Any) -> None:
        self._debouncer.async_schedule_call()

    async def async_stop(self) -> None:
        self._debouncer.async_cancel()
        for unsub in [*self._unsubs, *self._attr_subs.values()]:
            unsub()
        self._unsubs.clear()
        self._attr_subs.clear()
        self._presses.async_stop()

    async def async_refresh(self, device_id: str | None = None) -> None:
        # Cache-backed: a full rebuild is cheap and keeps group expansion right.
        await self._async_rebuild()

    async def _async_rebuild(self) -> None:
        client = self._client()
        if client is None:
            self.core.async_mark_stale("matter", True)
            return
        fabric_hex = self._fabric_hex(client)
        nodes = list(client.get_nodes())
        dev_reg = dr.async_get(self.hass)

        paths = {_GROUP_TABLE_PATH}
        for node in nodes:
            paths.update(p for p in node.node_data.attributes if p.endswith(_BINDING_SUFFIX))
        self._sync_attribute_subscriptions(client, paths)

        group_tables: dict[int, dict[int, set[int]]] = {}
        fabric_by_node: dict[int, int | None] = {}
        raw: dict[str, Any] = {}
        for node in nodes:
            attrs = node.node_data.attributes
            fabric = attrs.get(_FABRIC_INDEX_PATH)
            fabric_by_node[node.node_id] = fabric
            if (gt := attrs.get(_GROUP_TABLE_PATH)) is not None:
                group_tables[node.node_id] = parse_group_table(gt, fabric)
                raw.setdefault(str(node.node_id), {})["group_table"] = gt

        snapshots: list[BindingSnapshot] = []
        now = dt_util.utcnow()
        for node in nodes:
            attrs = node.node_data.attributes
            bindings = {
                int(path.split("/")[0]): value
                for path, value in attrs.items()
                if path.endswith(_BINDING_SUFFIX)
            }
            if not bindings:
                continue
            raw.setdefault(str(node.node_id), {})["bindings"] = {
                str(k): v for k, v in bindings.items()
            }
            device = self._device_for_node(dev_reg, fabric_hex, node.node_id)
            if device is None:
                _LOGGER.debug("Matter node %s has bindings but no HA device", node.node_id)
                continue
            source = SourceRef("matter", device.id)
            complete = all(isinstance(v, list) for v in bindings.values())
            entries = build_entries(
                source,
                node.node_id,
                {k: v if isinstance(v, list) else [] for k, v in bindings.items()},
                group_tables,
                fabric_by_node.get(node.node_id),
            )
            snapshots.append(BindingSnapshot(source, entries, now, complete))

        self._raw = {"fabric": fabric_hex, "nodes": raw}
        self._build_light_index(fabric_hex)
        self.core.async_mark_stale("matter", False)
        self.core.async_replace_protocol("matter", snapshots)
        sources = {s.source.device_id for s in snapshots}
        self._presses.async_track(sources)
        with_events = self._presses.devices_with_events()
        for snap in snapshots:
            self.core.async_set_press_visibility(
                snap.source,
                "event_entities" if snap.source.device_id in with_events else "none",
            )

    def _device_for_node(
        self, dev_reg: dr.DeviceRegistry, fabric_hex: str | None, node_id: int
    ) -> dr.DeviceEntry | None:
        if fabric_hex is None:
            return None
        ident = f"{_ID_TYPE_DEVICE_ID}_{fabric_hex}-{node_id:016X}-MatterNodeDevice"
        return dev_reg.async_get_device(identifiers={(MATTER_DOMAIN, ident)})

    def _build_light_index(self, fabric_hex: str | None) -> None:
        index: dict[tuple[int, int], str] = {}
        if fabric_hex is not None:
            for entry in er.async_get(self.hass).entities.values():
                if entry.platform != MATTER_DOMAIN or entry.domain != "light":
                    continue
                if (key := parse_light_unique_id(fabric_hex, entry.unique_id)) is None:
                    continue
                index[key] = entry.entity_id
        self._light_index = index

    def resolve_target(self, target: TargetRef) -> str | None:
        try:
            return self._light_index.get((int(target.node), target.endpoint))
        except ValueError:
            return None

    def diagnostics(self) -> dict[str, Any]:
        return self._raw
