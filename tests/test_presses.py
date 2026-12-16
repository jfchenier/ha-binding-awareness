"""Event type normalization and event-entity tracking."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.binding_awareness.models import PressKind
from custom_components.binding_awareness.presses import (
    EventEntityPresses,
    normalize_event_type,
)


def test_normalize():
    assert normalize_event_type("multi_press_1") == (PressKind.PRESS, 1)
    assert normalize_event_type("multi_press_2") == (PressKind.MULTI, 2)
    assert normalize_event_type("long_press") == (PressKind.HOLD_START, None)
    assert normalize_event_type("long_release") == (PressKind.HOLD_END, None)
    assert normalize_event_type("long_press_start") == (PressKind.HOLD_START, None)
    assert normalize_event_type("long_press_end") == (PressKind.HOLD_END, None)
    assert normalize_event_type("single_press") == (PressKind.PRESS, 1)
    assert normalize_event_type("multi_press", {"totalNumberOfPressesCounted": 3}) == (
        PressKind.MULTI,
        3,
    )
    assert normalize_event_type("multi_press_ongoing") is None
    assert normalize_event_type(None) is None


async def test_event_entity_tracking(hass: HomeAssistant):
    entry = MockConfigEntry(domain="matter")
    entry.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("matter", "x")}
    )
    ent = er.async_get(hass).async_get_or_create(
        "event",
        "matter",
        "u1",
        device_id=dev.id,
        original_name="Button (Up)",
        config_entry=entry,
    )
    got = []
    tracker = EventEntityPresses(hass, "matter", "matter", got.append)
    hass.states.async_set(ent.entity_id, "2026-12-14T00:00:00", {"event_type": "multi_press_1"})
    tracker.async_track({dev.id})

    hass.states.async_set(ent.entity_id, "2026-12-14T00:00:01", {"event_type": "long_press"})
    await hass.async_block_till_done()
    # restore after restart: unavailable -> same timestamp -> ignored
    hass.states.async_set(ent.entity_id, "unavailable", {})
    hass.states.async_set(ent.entity_id, "2026-12-14T00:00:01", {"event_type": "long_press"})
    await hass.async_block_till_done()
    hass.states.async_set(ent.entity_id, "2026-12-14T00:00:02", {"event_type": "long_release"})
    await hass.async_block_till_done()

    assert [(e.kind, e.button) for e in got] == [
        (PressKind.HOLD_START, "up"),
        (PressKind.HOLD_END, "up"),
    ]
    assert got[0].source.device_id == dev.id
    tracker.async_stop()
