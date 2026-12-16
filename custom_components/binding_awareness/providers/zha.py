"""ZHA provider: reads binding tables with ZDO Mgmt_Bind_req.

Uses ZHA's gateway helper to reach the zigpy application controller. These are
internal APIs (verified against HA 2026.12.2 / zha 2.5.2 / zigpy 2.5.2), so
every access fails soft: if anything is missing the provider logs once and
stays idle.

v1 scope: mains-powered devices that have an OnOff or LevelControl *client*
(output) cluster. Battery (sleepy) devices are skipped.

Refresh triggers:
* start (staggered, one device every 2 s)
* ZHA gateway messages: device joined / fully initialized (rejoin) re-queries
  that device; group membership changes only re-expand groups (no query)
* hold start on a source, at most once per 5 min (catches rebinds done in the
  ZHA UI, which fires no event)
* periodic full refresh and the ``binding_awareness.refresh`` action
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from ..const import CLUSTER_LEVEL_CONTROL, CLUSTER_ON_OFF, REBUILD_DEBOUNCE_SECONDS
from ..models import BindingSnapshot, PressEvent, PressKind, SourceRef, TargetRef
from ..presses import EventEntityPresses
from . import Provider
from .zha_parse import (
    RawZhaBinding,
    build_entries,
    build_light_index,
    coordinator_bound,
    normalize_binding,
    zha_event_kind,
)

if TYPE_CHECKING:
    from ..core import BindingCore

_LOGGER = logging.getLogger(__name__)

ZHA_DOMAIN = "zha"
ZHA_GW_MSG = "zha_gateway_message"
_GROUP_MSGS = {"group_member_added", "group_member_removed", "group_added", "group_removed"}
_DEVICE_MSGS = {"device_fully_initialized", "device_joined"}

QUERY_SPACING_S = 2.0
QUERY_TIMEOUT_S = 15.0
ON_USE_REQUERY_S = 300.0
MAX_PAGES = 32


class ZhaProvider(Provider):
    """Binding provider for ZHA."""

    protocol = "zha"

    def __init__(self, hass: HomeAssistant, core: BindingCore) -> None:
        super().__init__(hass, core)
        self._unsubs: list[CALLBACK_TYPE] = []
        self._presses = EventEntityPresses(hass, "zha", ZHA_DOMAIN, core.async_dispatch_press)
        self._raw: dict[str, list[RawZhaBinding]] = {}
        self._complete: dict[str, bool] = {}
        self._fetched: dict[str, datetime] = {}
        self._errors: dict[str, str] = {}
        self._last_on_use: dict[str, float] = {}
        self._ieee_by_device: dict[str, str] = {}
        self._light_index: dict[tuple[str, int], str] = {}
        self._pending: list[str] = []
        self._worker: asyncio.Task | None = None
        self._debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=REBUILD_DEBOUNCE_SECONDS,
            immediate=False,
            function=self._async_rebuild_now,
        )

    # ------------------------------------------------------------ access

    @classmethod
    def is_available(cls, hass: HomeAssistant) -> bool:
        return bool(hass.config_entries.async_loaded_entries(ZHA_DOMAIN))

    def _app(self) -> Any | None:
        """Return the zigpy application controller, or None."""
        try:
            from homeassistant.components.zha.helpers import (  # noqa: PLC0415
                get_zha_gateway,
            )

            return get_zha_gateway(self.hass).application_controller
        except Exception as err:  # noqa: BLE001 - internal API, fail soft
            _LOGGER.debug("ZHA gateway not reachable: %s", err)
            return None

    @staticmethod
    def _coordinator_ieee(app: Any) -> str:
        try:
            return str(app.state.node_info.ieee).lower()
        except AttributeError:
            return ""

    @staticmethod
    def is_candidate(device: Any, coordinator_ieee: str) -> bool:
        """Mains-powered device with an OnOff/LevelControl client cluster."""
        if str(device.ieee).lower() == coordinator_ieee:
            return False
        node_desc = getattr(device, "node_desc", None)
        if node_desc is None or not node_desc.is_mains_powered:
            return False
        for ep_id, ep in getattr(device, "endpoints", {}).items():
            if ep_id == 0:
                continue
            out = getattr(ep, "out_clusters", {}) or {}
            if CLUSTER_ON_OFF in out or CLUSTER_LEVEL_CONTROL in out:
                return True
        return False

    # ----------------------------------------------------------- lifecycle

    async def async_start(self) -> None:
        app = self._app()
        if app is None:
            _LOGGER.info("ZHA not loaded or gateway unavailable; ZHA provider idle")
            return
        self._unsubs.append(async_dispatcher_connect(self.hass, ZHA_GW_MSG, self._on_gw_msg))
        self._unsubs.append(self.hass.bus.async_listen("zha_event", self._on_zha_event))
        self._unsubs.append(
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry)
        )
        self._unsubs.append(self.core.async_subscribe_presses(self._on_press))
        self._enqueue(self._candidates(app))

    async def async_stop(self) -> None:
        self._debouncer.async_cancel()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._presses.async_stop()
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None

    async def async_refresh(self, device_id: str | None = None) -> None:
        app = self._app()
        if app is None:
            self.core.async_mark_stale("zha", True)
            return
        if device_id is not None:
            ieee = self._ieee_for_device_id(device_id)
            if ieee is None:
                return
            self._enqueue([ieee], front=True)
        else:
            self._enqueue(self._candidates(app))

    def _candidates(self, app: Any) -> list[str]:
        coord = self._coordinator_ieee(app)
        out = []
        for device in list(app.devices.values()):
            try:
                if self.is_candidate(device, coord):
                    out.append(str(device.ieee).lower())
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Skipping %s: unexpected device shape", device, exc_info=True)
        return out

    # ------------------------------------------------------------- queries

    def _enqueue(self, ieees: list[str], front: bool = False) -> None:
        for ieee in ieees:
            if ieee in self._pending:
                self._pending.remove(ieee)
            if front:
                self._pending.insert(0, ieee)
            else:
                self._pending.append(ieee)
        if self._worker is None or self._worker.done():
            self._worker = self.hass.async_create_background_task(
                self._run_queue(), "binding_awareness_zha_queries"
            )

    async def _run_queue(self) -> None:
        first = True
        while self._pending:
            if not first:
                await asyncio.sleep(QUERY_SPACING_S)
            first = False
            ieee = self._pending.pop(0)
            await self._query(ieee)
            self._debouncer.async_schedule_call()

    async def _query(self, ieee: str) -> None:
        app = self._app()
        if app is None:
            return
        device = next((d for d in app.devices.values() if str(d.ieee).lower() == ieee), None)
        if device is None:
            return
        rows: list[RawZhaBinding] = []
        index = 0
        try:
            for _ in range(MAX_PAGES):
                rsp = await asyncio.wait_for(
                    device.zdo.Mgmt_Bind_req(index), timeout=QUERY_TIMEOUT_S
                )
                status, total, _start, entries = rsp[0], rsp[1], rsp[2], rsp[3] or []
                if int(status) != 0:
                    raise RuntimeError(f"Mgmt_Bind_rsp status {status!r}")
                for entry in entries:
                    if (row := normalize_binding(entry)) is not None:
                        rows.append(row)
                index += len(entries)
                if not entries or index >= int(total):
                    break
        except Exception as err:  # noqa: BLE001 - keep last good snapshot
            _LOGGER.debug("Binding table read failed for %s: %s", ieee, err)
            self._errors[ieee] = f"{type(err).__name__}: {err}".rstrip(": ")
            self._complete[ieee] = False
            self._raw.setdefault(ieee, [])
            return
        _LOGGER.debug("ZHA %s binding table: %s", ieee, rows)
        self._raw[ieee] = rows
        self._complete[ieee] = True
        self._fetched[ieee] = dt_util.utcnow()
        self._errors.pop(ieee, None)

    # ------------------------------------------------------------- rebuild

    async def _async_rebuild_now(self) -> None:
        self.async_rebuild()

    @callback
    def async_rebuild(self) -> None:
        app = self._app()
        if app is None:
            self.core.async_mark_stale("zha", True)
            return
        coord = self._coordinator_ieee(app)
        groups = getattr(app, "groups", {}) or {}

        def members(group_id: int) -> list[tuple[str, int]]:
            group = groups.get(group_id)
            if group is None:
                return []
            return [(str(ieee), int(ep)) for ieee, ep in group.members]

        dev_reg = dr.async_get(self.hass)
        snapshots: list[BindingSnapshot] = []
        ieee_by_device: dict[str, str] = {}
        now = dt_util.utcnow()
        for ieee, rows in self._raw.items():
            device = dev_reg.async_get_device(identifiers={(ZHA_DOMAIN, ieee)})
            if device is None:
                continue
            ieee_by_device[device.id] = ieee
            source = SourceRef("zha", device.id)
            snapshots.append(
                BindingSnapshot(
                    source,
                    build_entries(source, ieee, rows, members, {coord}),
                    self._fetched.get(ieee, now),
                    self._complete.get(ieee, False),
                )
            )
        self._ieee_by_device = ieee_by_device
        self._light_index = build_light_index(
            (e.unique_id, e.entity_id)
            for e in er.async_get(self.hass).entities.values()
            if e.platform == ZHA_DOMAIN and e.domain == "light"
        )
        self.core.async_mark_stale("zha", False)
        self.core.async_replace_protocol("zha", snapshots)
        self._presses.async_track(set(ieee_by_device))
        with_events = self._presses.devices_with_events()
        for snap in snapshots:
            ieee = ieee_by_device[snap.source.device_id]
            if snap.source.device_id in with_events:
                vis = "event_entities"
            elif coordinator_bound(self._raw.get(ieee, []), coord):
                vis = "zha_event"
            else:
                vis = "none (not bound to coordinator)"
            self.core.async_set_press_visibility(snap.source, vis)

    def _ieee_for_device_id(self, device_id: str) -> str | None:
        if (ieee := self._ieee_by_device.get(device_id)) is not None:
            return ieee
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None:
            return None
        for domain, ident in device.identifiers:
            if domain == ZHA_DOMAIN:
                return str(ident).lower()
        return None

    def resolve_target(self, target: TargetRef) -> str | None:
        return self._light_index.get((target.node.lower(), target.endpoint))

    # -------------------------------------------------------------- events

    @callback
    def _on_registry(self, event: Event) -> None:
        self._debouncer.async_schedule_call()

    @callback
    def _on_gw_msg(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind in _GROUP_MSGS:
            self._debouncer.async_schedule_call()
        elif kind in _DEVICE_MSGS:
            info = msg.get("device_info") or {}
            ieee = str(info.get("ieee", "")).lower()
            app = self._app()
            if not ieee or app is None:
                return
            device = next((d for d in app.devices.values() if str(d.ieee).lower() == ieee), None)
            if device is not None and self.is_candidate(device, self._coordinator_ieee(app)):
                self._enqueue([ieee])

    @callback
    def _on_press(self, event: PressEvent) -> None:
        if event.source.protocol != "zha" or event.kind is not PressKind.HOLD_START:
            return
        ieee = self._ieee_by_device.get(event.source.device_id)
        if ieee is None:
            return
        now = time.monotonic()
        last = self._last_on_use.get(ieee)
        if last is not None and now - last < ON_USE_REQUERY_S:
            return
        self._last_on_use[ieee] = now
        self._enqueue([ieee])

    @callback
    def _on_zha_event(self, event: Event) -> None:
        """Fallback press source for sources without event entities."""
        device_id = event.data.get("device_id")
        if device_id not in self._ieee_by_device:
            return
        if device_id in self._presses.devices_with_events():
            return
        mapped = zha_event_kind(str(event.data.get("command", "")))
        if mapped is None:
            return
        button, kind, count = mapped
        self.core.async_dispatch_press(
            PressEvent(
                SourceRef("zha", device_id), button, PressKind(kind), count, dt_util.utcnow()
            )
        )

    # --------------------------------------------------------- diagnostics

    def diagnostics(self) -> dict[str, Any]:
        app = self._app()
        groups: dict[str, Any] = {}
        if app is not None:
            for gid, group in (getattr(app, "groups", {}) or {}).items():
                groups[f"0x{int(gid):04x}"] = sorted(f"{ieee}/{ep}" for ieee, ep in group.members)
        return {
            "devices": {
                ieee: {
                    "bindings": [r.as_dict() for r in rows],
                    "complete": self._complete.get(ieee),
                    "fetched_at": f.isoformat() if (f := self._fetched.get(ieee)) else None,
                    "error": self._errors.get(ieee),
                }
                for ieee, rows in self._raw.items()
            },
            "groups": groups,
            "pending_queries": list(self._pending),
        }
