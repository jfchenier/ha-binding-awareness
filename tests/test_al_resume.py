"""Resume adaptive brightness when AL's target crosses the manual level."""

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from custom_components.binding_awareness.features.al_resume import AlResumeFeature

SW = "switch.adaptive_lighting_indoor"
AL_SCHEMA = vol.Schema(
    {
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("lights", default=[]): cv.entity_ids,
        vol.Optional("manual_control", default=True): vol.Any(
            cv.boolean, vol.In(["brightness", "color"])
        ),
    }
)


async def _setup(hass: HomeAssistant, schema=AL_SCHEMA):
    calls: list[ServiceCall] = []

    async def _svc(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("adaptive_lighting", "set_manual_control", _svc, schema)
    feature = AlResumeFeature(hass)
    feature.async_start()
    return feature, calls


def al(hass, pct, manual=(), color=(), state="on"):
    hass.states.async_set(
        SW,
        state,
        {
            "brightness_pct": pct,
            "manual_control_brightness": list(manual),
            "manual_control_color": list(color),
        },
    )


def light(hass, entity, brightness, state="on"):
    hass.states.async_set(entity, state, {"brightness": brightness} if state == "on" else {})


async def test_release_when_target_falls_through_manual_level(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)  # dimmed to 40 %
    al(hass, 100, manual=["light.a"])  # afternoon: AL wants 100 %
    await hass.async_block_till_done()
    al(hass, 60, manual=["light.a"])  # evening, still above
    await hass.async_block_till_done()
    assert calls == []
    al(hass, 35, manual=["light.a"])  # night: now below the manual level
    await hass.async_block_till_done()
    assert [dict(c.data) for c in calls] == [
        {"entity_id": [SW], "lights": ["light.a"], "manual_control": False}
    ]
    assert feature.last_releases[-1]["target"] == round(255 * 35 / 100)
    feature.async_stop()


async def test_release_when_target_rises_through_manual_level(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 230)  # brightened to 90 % at night
    al(hass, 10, manual=["light.a"])
    await hass.async_block_till_done()
    al(hass, 95, manual=["light.a"])  # morning
    await hass.async_block_till_done()
    assert len(calls) == 1 and calls[0].data["manual_control"] is False
    feature.async_stop()


async def test_user_moving_the_light_never_releases(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)
    al(hass, 80, manual=["light.a"])  # target 204
    await hass.async_block_till_done()
    # The user brightens past the target: only the light moved.
    light(hass, "light.a", 250)
    await hass.async_block_till_done()
    assert calls == []
    # Next AL update with an unchanged target: the light is now above it, no release.
    al(hass, 79, manual=["light.a"])
    await hass.async_block_till_done()
    assert calls == []
    # AL's target later rises through the new level: release.
    al(hass, 100, manual=["light.a"])
    await hass.async_block_till_done()
    assert len(calls) == 1
    feature.async_stop()


async def test_lights_not_overridden_are_ignored(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)
    al(hass, 100)
    await hass.async_block_till_done()
    al(hass, 10)
    await hass.async_block_till_done()
    assert calls == []
    feature.async_stop()


async def test_color_override_is_kept(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)
    light(hass, "light.b", 102)
    al(hass, 100, manual=["light.a", "light.b"], color=["light.b"])
    await hass.async_block_till_done()
    al(hass, 20, manual=["light.a", "light.b"], color=["light.b"])
    await hass.async_block_till_done()
    got = sorted((tuple(c.data["lights"]), c.data["manual_control"]) for c in calls)
    assert got == [(("light.a",), False), (("light.b",), "color")]
    feature.async_stop()


async def test_target_reaching_level_counts(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)  # 40 %
    al(hass, 80, manual=["light.a"])
    await hass.async_block_till_done()
    al(hass, 40, manual=["light.a"])  # meets it exactly
    await hass.async_block_till_done()
    assert len(calls) == 1
    feature.async_stop()


async def test_off_light_and_off_switch_do_nothing(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)
    al(hass, 100, manual=["light.a"])
    await hass.async_block_till_done()
    light(hass, "light.a", 0, state="off")
    al(hass, 10, manual=["light.a"])
    await hass.async_block_till_done()
    assert calls == []
    al(hass, 10, manual=["light.a"], state="off")
    await hass.async_block_till_done()
    assert calls == []
    feature.async_stop()


async def test_color_rejected_falls_back_to_false(hass: HomeAssistant):
    old = vol.Schema(
        {
            vol.Optional("entity_id"): cv.entity_ids,
            vol.Optional("lights", default=[]): cv.entity_ids,
            vol.Optional("manual_control", default=True): cv.boolean,
        }
    )
    feature, calls = await _setup(hass, schema=old)
    light(hass, "light.b", 102)
    al(hass, 100, manual=["light.b"], color=["light.b"])
    await hass.async_block_till_done()
    al(hass, 20, manual=["light.b"], color=["light.b"])
    await hass.async_block_till_done()
    assert [c.data["manual_control"] for c in calls] == [False]
    feature.async_stop()


async def test_first_sighting_never_releases(hass: HomeAssistant):
    """After a restart AL re-detects overrides; a light already near the target stays."""
    feature, calls = await _setup(hass)
    light(hass, "light.a", 192)
    al(hass, 75, manual=["light.a"])  # target 191: already "met" on first sight
    await hass.async_block_till_done()
    al(hass, 75, manual=["light.a"])  # same target again
    await hass.async_block_till_done()
    assert calls == []
    feature.async_stop()


async def test_one_call_per_crossing(hass: HomeAssistant):
    feature, calls = await _setup(hass)
    light(hass, "light.a", 102)
    al(hass, 100, manual=["light.a"])
    await hass.async_block_till_done()
    al(hass, 30, manual=["light.a"])
    await hass.async_block_till_done()
    # AL hasn't processed the release yet and publishes more updates.
    al(hass, 30, manual=["light.a", "light.b"])
    al(hass, 29, manual=["light.a"])
    await hass.async_block_till_done()
    assert len(calls) == 1
    # AL drops it; a new override later is tracked again from scratch.
    al(hass, 29, manual=[])
    al(hass, 29, manual=["light.a"])
    await hass.async_block_till_done()
    assert len(calls) == 1
    feature.async_stop()


async def test_restart_with_dim_lamp_keeps_override(hass: HomeAssistant):
    """The branch lamp case: lamp at 63, AL target 192, overrides re-detected."""
    feature, calls = await _setup(hass)
    for n in "12345":
        light(hass, f"light.l{n}", 63)
    for k in range(1, 6):
        al(hass, 75, manual=[f"light.l{n}" for n in "12345"[:k]])
    al(hass, 74, manual=[f"light.l{n}" for n in "12345"])
    await hass.async_block_till_done()
    assert calls == []
    feature.async_stop()
