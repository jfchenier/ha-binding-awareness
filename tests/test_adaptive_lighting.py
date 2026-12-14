"""Adaptive Lighting feature."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant, ServiceCall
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


async def _setup(hass: HomeAssistant, kinds=frozenset({PressKind.HOLD_END, PressKind.MULTI})):
    calls: list[ServiceCall] = []

    async def _svc(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("adaptive_lighting", "set_manual_control", _svc)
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
    feature = AdaptiveLightingFeature(hass, core, set(kinds), 1.5)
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
    got = {c.data["entity_id"]: c.data["lights"] for c in calls}
    assert got == {"switch.al_1": ["light.a"], "switch.al_2": ["light.b"]}  # light.c is off
    assert all(c.data["manual_control"] is True for c in calls)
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
