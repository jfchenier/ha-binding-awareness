"""Bound lights sensor attaches to the switch's own device."""

from datetime import UTC, datetime

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.binding_awareness.const import DOMAIN
from custom_components.binding_awareness.models import BindingSnapshot, SourceRef


async def test_sensor_links_to_switch_device_and_cleans_leftovers(hass: HomeAssistant):
    devreg, entreg = dr.async_get(hass), er.async_get(hass)
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    switch = devreg.async_get_or_create(
        config_entry_id=matter.entry_id, identifiers={("matter", "deviceid_X-1-MatterNodeDevice")}
    )

    entry = MockConfigEntry(domain=DOMAIN, options={"enable_matter": False, "enable_zha": False})
    entry.add_to_hass(hass)
    # A leftover duplicate device created by 0.1/0.2 on HA 2026.x (identifiers are
    # per config entry there; this test HA would merge, so use a distinct one).
    leftover = devreg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("matter", "leftover")}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert devreg.async_get(leftover.id) is None

    core = entry.runtime_data.core
    core.async_update_snapshot(
        BindingSnapshot(SourceRef("matter", switch.id), [], datetime.now(UTC), True)
    )
    await hass.async_block_till_done()

    ent = next(e for e in entreg.entities.values() if e.platform == DOMAIN)
    assert ent.device_id == switch.id
    assert dr.async_entries_for_config_entry(devreg, entry.entry_id) == []
    assert devreg.async_get(switch.id).config_entries == {matter.entry_id}
    assert hass.states.get(ent.entity_id).state == "0"
