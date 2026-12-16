"""Adaptive Lighting manual-control feature.

When a bound switch is held (dimming) or multi-tapped, mark exactly the lights
it is bound to as manually controlled, so Adaptive Lighting stops reverting
them until they're turned off.

AL notes (verified against adaptive-lighting main, switch.py):
* ``set_manual_control`` without ``entity_id`` only works when all given lights
  belong to exactly one AL switch (or only one of several is on); otherwise it
  raises ServiceValidationError.
* With ``entity_id`` it applies ``switch._resolve_lights(lights)`` *without*
  filtering to that switch's own lights.
So we group lights per AL switch ourselves and always pass ``entity_id`` with
only that switch's lights.

Selective marking (verified against adaptive-lighting v1.35.1):
* ``SET_MANUAL_CONTROL_SCHEMA`` accepts ``manual_control`` as a boolean or one
  of ``"brightness"`` / ``"color"`` (``vol.In``).
* ``manual_control_event_attribute_to_flags`` maps ``"brightness"`` to
  ``LightControlAttributes.BRIGHTNESS`` and ``True`` to ``ALL``.
* ``set_manual_control_attributes`` *replaces* a light's flags, so a light
  whose color is already manual (listed in the switch's
  ``manual_control_color`` attribute) is sent ``True`` to keep both.
* The switch exposes ``manual_control_brightness`` / ``manual_control_color``
  state attributes listing lights per flag.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from ..const import (
    AL_DOMAIN,
    AL_MANUAL_ALL,
    AL_MANUAL_BRIGHTNESS,
    AL_SERVICE_SET_MANUAL_CONTROL,
    DEFAULT_AL_MANUAL_ATTRIBUTES,
    HOLD_TIMEOUT,
)
from ..core import BindingCore
from ..models import PressEvent, PressKind, SourceRef

_LOGGER = logging.getLogger(__name__)


@dataclass
class AlSwitch:
    """One Adaptive Lighting instance."""

    entity_id: str
    expand_light_groups: bool
    lights: list[str]


@dataclass
class AlIndex:
    """light entity_id -> list of (AL switch entity_id, entity to mark)."""

    by_light: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    def add(self, light: str, switch: str, mark: str) -> None:
        pairs = self.by_light.setdefault(light, [])
        if (switch, mark) not in pairs:
            pairs.append((switch, mark))

    def plan(self, lights: set[str]) -> dict[str, set[str]]:
        """Group lights into {AL switch: entities to mark}. Unmanaged lights drop out."""
        out: dict[str, set[str]] = {}
        for light in lights:
            for switch, mark in self.by_light.get(light, ()):
                out.setdefault(switch, set()).add(mark)
        return out


def build_al_index(switches: list[AlSwitch], group_members: dict[str, list[str]]) -> AlIndex:
    """Build the light -> AL switch index.

    ``group_members`` maps light-group entity ids to their member entity ids.
    * A light listed directly maps to itself.
    * A group listed in AL with expand_light_groups=True: AL tracks members,
      so each member maps to itself (and the group to itself).
    * A group listed with expand_light_groups=False: AL tracks the group, so
      each member maps to the group entity.
    * A bound *group* entity whose members AL lists maps to those members.
    """
    index = AlIndex()
    for sw in switches:
        managed: set[str] = set()
        for light in sw.lights:
            members = group_members.get(light)
            if members:
                index.add(light, sw.entity_id, light)
                for member in members:
                    index.add(
                        member,
                        sw.entity_id,
                        member if sw.expand_light_groups else light,
                    )
                    managed.add(member)
            else:
                index.add(light, sw.entity_id, light)
                managed.add(light)
        # Reverse direction: a group (not listed in AL) whose members are managed.
        for group, members in group_members.items():
            if group in sw.lights:
                continue
            marks = [m for m in members if m in managed]
            for m in marks:
                index.add(group, sw.entity_id, m)
    return index


@dataclass
class _HoldState:
    started: datetime
    timeout_unsub: CALLBACK_TYPE | None = None
    settle_unsub: CALLBACK_TYPE | None = None
    marked: bool = False


class AdaptiveLightingFeature:
    """Marks bound lights as manually controlled in Adaptive Lighting."""

    def __init__(
        self,
        hass: HomeAssistant,
        core: BindingCore,
        mark_kinds: set[PressKind],
        settle_delay: float,
        manual_attributes: str = DEFAULT_AL_MANUAL_ATTRIBUTES,
    ) -> None:
        self.hass = hass
        self.core = core
        self.mark_kinds = mark_kinds
        self.settle_delay = settle_delay
        self.manual_attributes = manual_attributes
        # Set to False once AL rejects a selective value; then we always send True.
        self.selective_supported = True
        self._holds: dict[SourceRef, _HoldState] = {}
        self._pending: dict[SourceRef, CALLBACK_TYPE] = {}
        self._unsub: CALLBACK_TYPE | None = None
        self.last_calls: list[dict[str, Any]] = []

    @property
    def available(self) -> bool:
        return self.hass.services.has_service(AL_DOMAIN, AL_SERVICE_SET_MANUAL_CONTROL)

    @callback
    def async_start(self) -> None:
        self._unsub = self.core.async_subscribe_presses(self._on_press)

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        for hold in self._holds.values():
            self._cancel_hold(hold)
        self._holds.clear()
        for unsub in self._pending.values():
            unsub()
        self._pending.clear()

    # ------------------------------------------------------------ events

    @staticmethod
    def _cancel_hold(hold: _HoldState) -> None:
        for attr in ("timeout_unsub", "settle_unsub"):
            if (unsub := getattr(hold, attr)) is not None:
                unsub()
                setattr(hold, attr, None)

    @callback
    def _on_press(self, event: PressEvent) -> None:
        if event.source not in self.core.sources:
            return
        source = event.source
        if event.kind is PressKind.HOLD_START:
            if PressKind.HOLD_END not in self.mark_kinds:
                return
            if (old := self._holds.pop(source, None)) is not None:
                self._cancel_hold(old)
            hold = _HoldState(started=event.time)
            hold.timeout_unsub = async_call_later(
                self.hass, HOLD_TIMEOUT, callback(lambda _now: self._hold_timeout(source, hold))
            )
            self._holds[source] = hold
            return

        if event.kind is PressKind.HOLD_END:
            hold = self._holds.get(source)
            if PressKind.HOLD_END not in self.mark_kinds:
                if hold:
                    self._cancel_hold(hold)
                    self._holds.pop(source, None)
                return
            if hold is None:
                # HOLD_END without a start (e.g. start was dropped): still a dim.
                hold = _HoldState(started=event.time)
                self._holds[source] = hold
            if hold.marked:
                self._holds.pop(source, None)
                return
            if hold.timeout_unsub:
                hold.timeout_unsub()
                hold.timeout_unsub = None
            hold.settle_unsub = async_call_later(
                self.hass, self.settle_delay, callback(lambda _now: self._settled(source, hold))
            )
            return

        if event.kind in self.mark_kinds:
            # MULTI (and PRESS only if a user explicitly opted in).
            if (unsub := self._pending.pop(source, None)) is not None:
                unsub()
            self._pending[source] = async_call_later(
                self.hass, self.settle_delay, callback(lambda _now: self._pending_fire(source))
            )

    @callback
    def _hold_timeout(self, source: SourceRef, hold: _HoldState) -> None:
        hold.timeout_unsub = None
        if hold.marked or self._holds.get(source) is not hold:
            return
        _LOGGER.debug("No hold end from %s within timeout; marking anyway", source)
        hold.marked = True
        self.hass.async_create_task(self.async_mark(source, "hold_timeout"))

    @callback
    def _settled(self, source: SourceRef, hold: _HoldState) -> None:
        hold.settle_unsub = None
        if self._holds.get(source) is hold:
            self._holds.pop(source)
        if hold.marked:
            return
        hold.marked = True
        self.hass.async_create_task(self.async_mark(source, "hold_end"))

    @callback
    def _pending_fire(self, source: SourceRef) -> None:
        self._pending.pop(source, None)
        self.hass.async_create_task(self.async_mark(source, "multi"))

    # ------------------------------------------------------------ action

    def _al_index(self) -> AlIndex:
        registry = er.async_get(self.hass)
        switches: list[AlSwitch] = []
        for entry in self.hass.config_entries.async_loaded_entries(AL_DOMAIN):
            conf = {**entry.data, **entry.options}
            name = conf.get("name", entry.title)
            switch_id = None
            for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
                if reg.domain == "switch" and reg.unique_id == name:
                    switch_id = reg.entity_id
                    break
            if switch_id is None:
                _LOGGER.debug("No main AL switch found for entry %s", entry.title)
                continue
            switches.append(
                AlSwitch(
                    entity_id=switch_id,
                    expand_light_groups=conf.get("expand_light_groups", True),
                    lights=list(conf.get("lights", [])),
                )
            )
        groups: dict[str, list[str]] = {}
        for state in self.hass.states.async_all("light"):
            members = state.attributes.get(ATTR_ENTITY_ID)
            if isinstance(members, (list, tuple)) and members:
                groups[state.entity_id] = list(members)
        return build_al_index(switches, groups)

    async def async_mark(self, source: SourceRef, reason: str) -> None:
        if not self.available:
            return
        lights = {
            light
            for light in self.core.lights_for(source)
            if (st := self.hass.states.get(light)) is not None and st.state == STATE_ON
        }
        if not lights:
            _LOGGER.debug("%s (%s): no bound lights are on", source.device_id, reason)
            return
        plan = self._al_index().plan(lights)
        for switch, marks in plan.items():
            for value, group in self._split_by_value(switch, marks):
                await self._call(source, reason, switch, group, value)

    def _split_by_value(self, switch: str, marks: set[str]) -> list[tuple[bool | str, list[str]]]:
        """Return [(manual_control value, lights)] for one AL switch."""
        if self.manual_attributes == AL_MANUAL_ALL or not self.selective_supported:
            return [(True, sorted(marks))]
        st = self.hass.states.get(switch)
        color_manual = set(st.attributes.get("manual_control_color") or ()) if st else set()
        keep_all = sorted(marks & color_manual)
        selective = sorted(marks - color_manual)
        out: list[tuple[bool | str, list[str]]] = []
        if selective:
            out.append((AL_MANUAL_BRIGHTNESS, selective))
        if keep_all:
            # AL replaces flags; True keeps the color flag the user already had.
            out.append((True, keep_all))
        return out

    async def _call(
        self, source: SourceRef, reason: str, switch: str, lights: list[str], value: bool | str
    ) -> None:
        data = {ATTR_ENTITY_ID: switch, "lights": lights, "manual_control": value}
        _LOGGER.debug(
            "%s (%s): %s.%s %s",
            source.device_id,
            reason,
            AL_DOMAIN,
            AL_SERVICE_SET_MANUAL_CONTROL,
            data,
        )
        self.last_calls = [
            *self.last_calls[-19:],
            {"source": source.device_id, "reason": reason, **data},
        ]
        try:
            await self.hass.services.async_call(
                AL_DOMAIN, AL_SERVICE_SET_MANUAL_CONTROL, data, blocking=True
            )
        except (vol.Invalid, ServiceValidationError) as err:
            if value is True:
                _LOGGER.exception("set_manual_control failed for %s", data)
                return
            _LOGGER.warning(
                "Adaptive Lighting rejected manual_control=%r (%s). It may be older than "
                "v1.35 or use another attribute name. Falling back to manual_control=true, "
                "which pauses all attributes",
                value,
                err,
            )
            self.selective_supported = False
            await self._call(source, f"{reason}_fallback", switch, lights, True)
        except Exception:  # noqa: BLE001 - AL errors must not crash us
            _LOGGER.exception("set_manual_control failed for %s", data)
