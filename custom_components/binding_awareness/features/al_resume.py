"""Resume adaptive brightness when Adaptive Lighting's target crosses the manual level.

A light whose brightness was overridden (it is listed in an AL switch's
``manual_control_brightness`` attribute) stays where the user left it. When the
AL target brightness reaches that level, from either side, the override is
released and AL takes over again. Example: dimmed to 40 % in the afternoon
while AL wants 100 %; at night AL's target falls to 40 % and keeps going down,
and the light follows it.

AL facts (adaptive-lighting v1.35.1, switch.py):
* The main switch exposes ``brightness_pct`` (the current target for all its
  lights; ``round(255 * brightness_pct / 100)`` is what it sends) and the
  ``manual_control_brightness`` / ``manual_control_color`` light lists.
* ``set_manual_control`` with ``false`` resets the lights and adapts them now.
  ``"color"`` *replaces* the flags with color only, so brightness resumes at
  the next interval while color stays manual.

Only a change of the AL target can release a light. A change of the light
itself (the user dims again) just records which side of the target it is on.
A light is never released the first time it is seen overridden (for example
right after a restart, when AL re-detects overrides): its side is recorded
first, and only a later target move that meets or crosses it releases it.
After a release the light is left alone until AL drops it from its manual
list, so one crossing sends one call.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID, EVENT_STATE_CHANGED, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError

from ..const import AL_DOMAIN, AL_SERVICE_SET_MANUAL_CONTROL

_LOGGER = logging.getLogger(__name__)

ATTR_TARGET_PCT = "brightness_pct"
ATTR_MANUAL_BRIGHTNESS = "manual_control_brightness"
ATTR_MANUAL_COLOR = "manual_control_color"
# Within this many brightness steps (0-255) the target counts as reached.
TOLERANCE = 3


def _side(target: int, current: int) -> int:
    """+1 if the target is above the light, -1 below, 0 when they meet."""
    diff = target - current
    if abs(diff) <= TOLERANCE:
        return 0
    return 1 if diff > 0 else -1


def _target(state: State) -> int | None:
    pct = state.attributes.get(ATTR_TARGET_PCT)
    if not isinstance(pct, (int, float)):
        return None
    return round(255 * pct / 100)


class AlResumeFeature:
    """Release brightness overrides once AL's target crosses the light's level."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # (AL switch, light) -> (side of the target, target) when last recorded.
        self._sides: dict[tuple[str, str], tuple[int, int]] = {}
        # (AL switch, light) released and not yet dropped from AL's manual list.
        self._released: set[tuple[str, str]] = set()
        # light -> AL switches whose manual_control_brightness lists it.
        self._lights: dict[str, set[str]] = {}
        self._unsub: CALLBACK_TYPE | None = None
        self.last_releases: list[dict[str, Any]] = []

    @callback
    def async_start(self) -> None:
        self._unsub = self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._on_state)
        for state in self.hass.states.async_all("switch"):
            if ATTR_MANUAL_BRIGHTNESS in state.attributes:
                self._on_switch(state)

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        self._sides.clear()
        self._released.clear()
        self._lights.clear()

    # ------------------------------------------------------------ events

    @callback
    def _on_state(self, event: Event) -> None:
        entity_id: str = event.data["entity_id"]
        new: State | None = event.data.get("new_state")
        if entity_id.startswith("switch."):
            if new is not None and ATTR_MANUAL_BRIGHTNESS in new.attributes:
                self._on_switch(new)
            elif new is None or new.state != STATE_ON:
                self._forget_switch(entity_id)
        elif entity_id in self._lights:
            self._on_light(entity_id, new)

    @callback
    def _forget_switch(self, switch: str) -> None:
        for key in [k for k in self._sides if k[0] == switch]:
            del self._sides[key]
        self._released = {k for k in self._released if k[0] != switch}
        for light, switches in list(self._lights.items()):
            switches.discard(switch)
            if not switches:
                del self._lights[light]

    @callback
    def _on_light(self, light: str, new: State | None) -> None:
        """The light itself changed: only re-record its side, never release."""
        for switch in self._lights.get(light, ()):
            sw = self.hass.states.get(switch)
            if sw is None:
                continue
            self._record(switch, light, sw, new)

    @callback
    def _record(self, switch: str, light: str, sw: State, light_state: State | None) -> int | None:
        target = _target(sw)
        current = self._brightness(light_state)
        if target is None or current is None:
            self._sides.pop((switch, light), None)
            return None
        side = _side(target, current)
        if side:
            self._sides[(switch, light)] = (side, target)
        else:
            # Sitting on the target after the user's own change: wait for a new side.
            self._sides.pop((switch, light), None)
        return side

    @staticmethod
    def _brightness(state: State | None) -> int | None:
        if state is None or state.state != STATE_ON:
            return None
        value = state.attributes.get("brightness")
        return int(value) if isinstance(value, (int, float)) else None

    @callback
    def _on_switch(self, sw: State) -> None:
        """AL's switch changed (new target or new manual lists): check crossings."""
        switch = sw.entity_id
        if sw.state != STATE_ON:
            self._forget_switch(switch)
            return
        manual = set(sw.attributes.get(ATTR_MANUAL_BRIGHTNESS) or ())
        color_manual = set(sw.attributes.get(ATTR_MANUAL_COLOR) or ())
        # Drop lights AL no longer considers overridden.
        for key in [k for k in self._sides if k[0] == switch and k[1] not in manual]:
            del self._sides[key]
        self._released = {k for k in self._released if k[0] != switch or k[1] in manual}
        for light, switches in list(self._lights.items()):
            if light not in manual:
                switches.discard(switch)
                if not switches:
                    del self._lights[light]
        target = _target(sw)
        release: list[str] = []
        for light in sorted(manual):
            self._lights.setdefault(light, set()).add(switch)
            key = (switch, light)
            if key in self._released:
                continue
            current = self._brightness(self.hass.states.get(light))
            if target is None or current is None:
                continue
            side = _side(target, current)
            recorded = self._sides.get(key)
            if recorded is None:
                # First sighting: only record. Never release here.
                if side:
                    self._sides[key] = (side, target)
                continue
            before, before_target = recorded
            if target == before_target or side == before:
                continue
            # AL's target moved onto or past the light's level.
            release.append(light)
        if release:
            for light in release:
                self._sides.pop((switch, light), None)
                self._released.add((switch, light))
            self.hass.async_create_task(self._async_release(switch, release, color_manual, target))

    # ------------------------------------------------------------ action

    async def _async_release(
        self, switch: str, lights: list[str], color_manual: set[str], target: int | None
    ) -> None:
        keep_color = sorted(set(lights) & color_manual)
        plain = sorted(set(lights) - color_manual)
        if plain:
            await self._call(switch, plain, False, target)
        if keep_color:
            await self._call(switch, keep_color, "color", target)

    async def _call(
        self, switch: str, lights: list[str], value: bool | str, target: int | None
    ) -> None:
        data = {ATTR_ENTITY_ID: switch, "lights": lights, "manual_control": value}
        _LOGGER.debug("AL target %s reached manual level; %s", target, data)
        self.last_releases = [*self.last_releases[-19:], {"target": target, **data}]
        try:
            await self.hass.services.async_call(
                AL_DOMAIN, AL_SERVICE_SET_MANUAL_CONTROL, data, blocking=True
            )
        except (vol.Invalid, ServiceValidationError) as err:
            if value is False:
                _LOGGER.exception("set_manual_control failed for %s", data)
                return
            _LOGGER.warning(
                "Adaptive Lighting rejected manual_control=%r (%s); releasing with false",
                value,
                err,
            )
            await self._call(switch, lights, False, target)
        except Exception:  # noqa: BLE001 - AL errors must not crash us
            _LOGGER.exception("set_manual_control failed for %s", data)
