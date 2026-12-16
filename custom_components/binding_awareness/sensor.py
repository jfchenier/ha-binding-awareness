"""Diagnostic sensor per source device: number of bound lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BindingAwarenessConfigEntry
from .const import DIMMING_CLUSTERS
from .core import BindingCore
from .models import SourceRef


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BindingAwarenessConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    core = entry.runtime_data.core
    known: dict[SourceRef, BoundLightsSensor] = {}

    @callback
    def _on_map_changed(changed: set[SourceRef]) -> None:
        new = []
        for source in core.sources:
            if source not in known:
                sensor = BoundLightsSensor(hass, core, source)
                known[source] = sensor
                new.append(sensor)
        if new:
            async_add_entities(new)
        for source in changed:
            if (sensor := known.get(source)) is not None and sensor.hass is not None:
                sensor.async_write_ha_state()

    entry.async_on_unload(core.async_subscribe_map_changed(_on_map_changed))
    _on_map_changed(core.sources)


class BoundLightsSensor(SensorEntity):
    """Number of lights a switch is bound to."""

    _attr_has_entity_name = True
    _attr_translation_key = "bound_lights"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, core: BindingCore, source: SourceRef) -> None:
        self._core = core
        self._source = source
        self._attr_unique_id = f"{source.protocol}_{source.device_id}_bound_lights"
        # Attach to the switch's own device (owned by Matter / ZHA). Setting
        # device_entry links without creating a device; a DeviceInfo with the
        # other integration's identifiers would create a duplicate device.
        self.device_entry = dr.async_get(hass).async_get(source.device_id)

    @property
    def available(self) -> bool:
        return self._core.snapshot(self._source) is not None

    @property
    def native_value(self) -> int:
        return len(self._core.lights_for(self._source))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snap = self._core.snapshot(self._source)
        resolved = self._core.resolved(self._source)
        if snap is None or resolved is None:
            return {}
        return {
            "lights": sorted(resolved.lights(DIMMING_CLUSTERS)),
            "groups": sorted(resolved.groups),
            "unresolved_targets": [
                f"{t.protocol}:{t.node}/{t.endpoint}"
                for t in sorted(resolved.unresolved, key=lambda t: (t.node, t.endpoint))
            ],
            "press_visibility": self._core.press_visibility(self._source),
            "last_refresh": snap.fetched_at.isoformat(),
            "complete": snap.complete,
            "stale": snap.stale,
        }
