"""Adaptive Lighting feature."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.binding_awareness.core import BindingCore
from custom_components.binding_awareness.features.adaptive_lighting import (
    AdaptiveLightingFeature,
    AlSwitch,
    build_al_index,
)
from custom_components.binding_awareness.models import (
    BindingEntry,
    BindingSnapshot,
    PressEvent,
    PressKind,
    SourceRef,
    TargetRef,
)

SRC = SourceRef("matter", "switch")
NOW = datetime(2026, 12, 14, tzinfo=UTC)


def test_index_groups_both_directions():
    switches = [
        AlSwitch("switch.al_a", True, ["light.g_expanded", "light.plain"]),
        AlSwitch("switch.al_b", False, ["light.g_kept"]),
    ]
    groups = {
        "light.g_expanded": ["light.m1", "light.m2"],
        "light.g_kept": ["light.k1"],
        "light.unlisted_group": ["light.plain", "light.other"],
    }
    idx = build_al_index(switches, groups)
    assert idx.plan({"light.m1", "light.plain", "light.k1", "light.unmanaged"}) == {
        "switch.al_a": {"light.m1", "light.plain"},
        "switch.al_b": {"light.g_kept"},
    }
    # Bound to a group entity AL doesn't list, whose member AL manages.
    assert idx.plan({"light.unlisted_group"}) == {"switch.al_a": {"light.plain"}}


class _Provider:
    protocol = "matter"

    def resolve_target(self, target):
        return {"1": "light.a", "2": "light.b", "3": "light.c"}[target.node]


# Mirrors SET_MANUAL_CONTROL_SCHEMA in adaptive-lighting v1.35.1 (const.py).
AL_SCHEMA = vol.Schema(
    {
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("lights", default=[]): cv.entity_ids,
        vol.Optional("manual_control", default=True): vol.Any(
            cv.boolean, vol.In(["brightness", "color"])
        ),
    }
)
# An older AL that only takes a boolean.
OLD_AL_SCHEMA = vol.Schema(
    {
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("lights", default=[]): cv.entity_ids,
        vol.Optional("manual_control", default=True): cv.boolean,
    }
)


async def _setup(
    hass: HomeAssistant,
    kinds=frozenset({PressKind.HOLD_END, PressKind.MULTI}),
    manual_attributes="brightness",
    schema=AL_SCHEMA,
):
    calls: list[ServiceCall] = []

    async def _svc(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("adaptive_lighting", "set_manual_control", _svc, schema)
    core = BindingCore(hass)
    core.providers["matter"] = _Provider()
    core.async_update_snapshot(
        BindingSnapshot(
            SRC,
            [BindingEntry(SRC, 2, 8, "group", 1, {TargetRef("matter", n, 1) for n in "123"})],
            NOW,
            True,
        )
    )
    for light in ("light.a", "light.b"):
        hass.states.async_set(light, "on")
    hass.states.async_set("light.c", "off")
    feature = AdaptiveLightingFeature(hass, core, set(kinds), 1.5, manual_attributes)
    idx = build_al_index(
        [
            AlSwitch("switch.al_1", True, ["light.a", "light.c"]),
            AlSwitch("switch.al_2", True, ["light.b"]),
        ],
        {},
    )
    patcher = patch.object(feature, "_al_index", return_value=idx)
    patcher.start()
    feature.async_start()
    return core, feature, calls, patcher


def press(kind, count=None):
    return PressEvent(SRC, "down", kind, count, dt_util.utcnow())


def advance(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


async def test_hold_marks_exact_lights_per_switch(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass)
    core.async_dispatch_press(press(PressKind.HOLD_START))
    core.async_dispatch_press(press(PressKind.HOLD_END))
    await hass.async_block_till_done()
    assert calls == []  # waits for settle delay
    advance(hass, 2)
    await hass.async_block_till_done()
    # Exact payloads: only the brightness attribute; light.c is off.
    assert sorted((dict(c.data) for c in calls), key=lambda d: d["entity_id"]) == [
        {"entity_id": ["switch.al_1"], "lights": ["light.a"], "manual_control": "brightness"},
        {"entity_id": ["switch.al_2"], "lights": ["light.b"], "manual_control": "brightness"},
    ]
    # Timeout must not fire a second call.
    advance(hass, 15)
    await hass.async_block_till_done()
    assert len(calls) == 2
    p.stop()


async def test_tap_does_not_mark(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass)
    core.async_dispatch_press(press(PressKind.PRESS, 1))
    advance(hass, 20)
    await hass.async_block_till_done()
    assert calls == []
    p.stop()


async def test_multi_marks(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass)
    core.async_dispatch_press(press(PressKind.MULTI, 2))
    advance(hass, 2)
    await hass.async_block_till_done()
    assert len(calls) == 2
    p.stop()


async def test_missing_hold_end_times_out(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass)
    core.async_dispatch_press(press(PressKind.HOLD_START))
    advance(hass, 5)
    await hass.async_block_till_done()
    assert calls == []
    advance(hass, 11)
    await hass.async_block_till_done()
    assert len(calls) == 2
    # A late HOLD_END doesn't mark again.
    core.async_dispatch_press(press(PressKind.HOLD_END))
    advance(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 2
    p.stop()


async def test_no_al_is_noop(hass: HomeAssistant):
    core = BindingCore(hass)
    feature = AdaptiveLightingFeature(hass, core, {PressKind.HOLD_END}, 0)
    assert feature.available is False
    await feature.async_mark(SRC, "test")  # must not raise


async def _hold(hass, core):
    core.async_dispatch_press(press(PressKind.HOLD_START))
    core.async_dispatch_press(press(PressKind.HOLD_END))
    advance(hass, 2)
    await hass.async_block_till_done()


async def test_all_mode_sends_true(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass, manual_attributes="all")
    await _hold(hass, core)
    assert sorted((dict(c.data) for c in calls), key=lambda d: d["entity_id"]) == [
        {"entity_id": ["switch.al_1"], "lights": ["light.a"], "manual_control": True},
        {"entity_id": ["switch.al_2"], "lights": ["light.b"], "manual_control": True},
    ]
    p.stop()


async def test_rejected_value_falls_back_to_true(hass: HomeAssistant, caplog):
    core, feature, calls, p = await _setup(hass, schema=OLD_AL_SCHEMA)
    await _hold(hass, core)
    assert {c.data["manual_control"] for c in calls} == {True}
    assert sorted(c.data["entity_id"][0] for c in calls) == ["switch.al_1", "switch.al_2"]
    assert feature.selective_supported is False
    assert "rejected manual_control='brightness'" in caplog.text
    reasons = [c["reason"] for c in feature.last_calls]
    assert "hold_end_fallback" in reasons
    # Later presses go straight to True without another rejected attempt.
    calls.clear()
    feature.last_calls.clear()
    await _hold(hass, core)
    assert {c["manual_control"] for c in feature.last_calls} == {True}
    assert len(calls) == 2
    p.stop()


async def test_color_already_manual_keeps_all(hass: HomeAssistant):
    core, feature, calls, p = await _setup(hass)
    # AL replaces flags, so a light whose color is already manual must get True.
    hass.states.async_set("switch.al_1", "on", {"manual_control_color": ["light.a"]})
    await _hold(hass, core)
    got = {c.data["entity_id"][0]: c.data["manual_control"] for c in calls}
    assert got == {"switch.al_1": True, "switch.al_2": "brightness"}
    p.stop()
