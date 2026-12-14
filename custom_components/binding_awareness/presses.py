"""Normalize HA event entities into PressEvents.

Both the Matter and ZHA integrations expose button presses as ``event.*``
entities. Observed event types on this system:

* Matter Generic Switch (Inovelli White): ``multi_press_N``, ``long_press``,
  ``long_release`` (plus ``initial_press`` / ``short_release`` on other devices).
* ZHA Inovelli Blue: ``single_press``, ``multi_press``, ``long_press_start``,
  ``long_press_end``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .models import PressEvent, PressKind, Protocol, SourceRef

_LOGGER = logging.getLogger(__name__)

_MULTI_N = re.compile(r"^multi_press_(\d+)$")

_FIXED: dict[str, tuple[PressKind, int | None]] = {
    # Matter
    "initial_press": (PressKind.PRESS, 1),
    "short_release": (PressKind.PRESS, 1),
    "long_press": (PressKind.HOLD_START, None),
    "long_release": (PressKind.HOLD_END, None),
    "multi_press_complete": (PressKind.MULTI, None),
    # ZHA
    "single_press": (PressKind.PRESS, 1),
    "multi_press": (PressKind.MULTI, None),
    "long_press_start": (PressKind.HOLD_START, None),
    "long_press_end": (PressKind.HOLD_END, None),
}

# Ignored: intermediate events that are always followed by a final one.
_IGNORED = {"multi_press_ongoing"}


def normalize_event_type(
    event_type: str | None, attributes: dict | None = None
) -> tuple[PressKind, int | None] | None:
    """Map an event entity's event_type to (kind, count)."""
    if not event_type or event_type in _IGNORED:
        return None
    if (m := _MULTI_N.match(event_type)) is not None:
        count = int(m.group(1))
        return (PressKind.PRESS, 1) if count == 1 else (PressKind.MULTI, count)
    if event_type in _FIXED:
        kind, count = _FIXED[event_type]
        if kind is PressKind.MULTI and count is None and attributes:
            count = attributes.get("totalNumberOfPressesCounted")
        return kind, count
    return None


_BUTTON_HINTS = (("up", "up"), ("down", "down"), ("config", "config"))


def button_name(entity: er.RegistryEntry) -> str:
    """Best-effort button label from the entity registry entry."""
    text = " ".join(
        filter(None, [entity.original_name, entity.translation_key, entity.entity_id])
    ).lower()
    for needle, label in _BUTTON_HINTS:
        if re.search(rf"\b{needle}\b", text) or f"_{needle}" in text:
            return label
    return entity.original_name or entity.entity_id


class EventEntityPresses:
    """Track event entities of one integration platform and emit PressEvents."""

    def __init__(
        self,
        hass: HomeAssistant,
        protocol: Protocol,
        platform: str,
        dispatch: Callable[[PressEvent], None],
    ) -> None:
        self.hass = hass
        self.protocol = protocol
        self.platform = platform
        self._dispatch = dispatch
        self._unsub: CALLBACK_TYPE | None = None
        self._entities: dict[str, tuple[str, str]] = {}  # entity_id -> (device_id, button)

    def devices_with_events(self) -> set[str]:
        return {device_id for device_id, _ in self._entities.values()}

    @callback
    def async_track(self, device_ids: set[str]) -> None:
        """(Re)subscribe to event entities belonging to ``device_ids``."""
        registry = er.async_get(self.hass)
        entities: dict[str, tuple[str, str]] = {}
        for entry in registry.entities.values():
            if (
                entry.domain == "event"
                and entry.platform == self.platform
                and entry.device_id in device_ids
                and entry.disabled_by is None
            ):
                entities[entry.entity_id] = (entry.device_id, button_name(entry))
        if entities.keys() == self._entities.keys() and self._unsub is not None:
            self._entities = entities
            return
        self.async_stop()
        self._entities = entities
        if entities:
            self._unsub = async_track_state_change_event(
                self.hass, list(entities), self._on_state_change
            )

    @callback
    def async_stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    @callback
    def _on_state_change(self, event: Event[EventStateChangedData]) -> None:
        old = event.data["old_state"]
        new = event.data["new_state"]
        if new is None or old is None:
            return
        # Restores after a restart / reconnect re-set the same timestamp or come
        # back from unavailable: those are not presses.
        if old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) or new.state in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            return
        if old.state == new.state:
            return
        info = self._entities.get(new.entity_id)
        if info is None:
            return
        norm = normalize_event_type(new.attributes.get("event_type"), dict(new.attributes))
        if norm is None:
            return
        kind, count = norm
        device_id, button = info
        self._dispatch(
            PressEvent(
                source=SourceRef(self.protocol, device_id),
                button=button,
                kind=kind,
                count=count,
                time=dt_util.utcnow(),
            )
        )
