"""Binding Awareness: know which lights a bound switch controls."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    CALLBACK_TYPE,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_AL_ENABLED,
    CONF_AL_MANUAL_ATTRIBUTES,
    CONF_AL_MARK_KINDS,
    CONF_AL_RESUME_ON_CROSS,
    CONF_AL_SETTLE_DELAY,
    CONF_ENABLE_MATTER,
    CONF_ENABLE_ZHA,
    CONF_REFRESH_INTERVAL,
    DEFAULT_AL_MANUAL_ATTRIBUTES,
    DEFAULT_AL_MARK_KINDS,
    DEFAULT_AL_RESUME_ON_CROSS,
    DEFAULT_AL_SETTLE_DELAY,
    DEFAULT_REFRESH_INTERVAL_HOURS,
    DOMAIN,
    SERVICE_GET_BINDINGS,
    SERVICE_REFRESH,
)
from .core import BindingCore
from .features.adaptive_lighting import AdaptiveLightingFeature
from .features.al_resume import AlResumeFeature
from .models import PressKind
from .providers import Provider
from .providers.matter import MatterProvider
from .providers.zha import ZhaProvider

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class RuntimeData:
    core: BindingCore
    providers: list[Provider] = field(default_factory=list)
    al: AdaptiveLightingFeature | None = None
    al_resume: AlResumeFeature | None = None
    unsubs: list[CALLBACK_TYPE] = field(default_factory=list)


type BindingAwarenessConfigEntry = ConfigEntry[RuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions (once, independent of config entries)."""

    def _runtime() -> RuntimeData | None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        return entries[0].runtime_data if entries else None

    async def _refresh(call: ServiceCall) -> None:
        if (rt := _runtime()) is None:
            return
        device_id = call.data.get("device_id")
        for provider in rt.providers:
            await provider.async_refresh(device_id)

    async def _get_bindings(call: ServiceCall) -> ServiceResponse:
        if (rt := _runtime()) is None:
            return {"sources": {}}
        return {"sources": rt.core.as_dict()}

    hass.services.async_register(
        DOMAIN,
        SERVICE_REFRESH,
        _refresh,
        schema=vol.Schema({vol.Optional("device_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_BINDINGS,
        _get_bindings,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BindingAwarenessConfigEntry) -> bool:
    _async_remove_own_devices(hass, entry)
    opts = entry.options
    core = BindingCore(hass)
    rt = RuntimeData(core=core)
    entry.runtime_data = rt

    if opts.get(CONF_ENABLE_MATTER, True) and MatterProvider.is_available(hass):
        rt.providers.append(MatterProvider(hass, core))
    if opts.get(CONF_ENABLE_ZHA, True) and ZhaProvider.is_available(hass):
        rt.providers.append(ZhaProvider(hass, core))
    for provider in rt.providers:
        core.providers[provider.protocol] = provider

    if opts.get(CONF_AL_ENABLED, True):
        kinds = {PressKind(k) for k in opts.get(CONF_AL_MARK_KINDS, DEFAULT_AL_MARK_KINDS)}
        rt.al = AdaptiveLightingFeature(
            hass,
            core,
            kinds,
            float(opts.get(CONF_AL_SETTLE_DELAY, DEFAULT_AL_SETTLE_DELAY)),
            opts.get(CONF_AL_MANUAL_ATTRIBUTES, DEFAULT_AL_MANUAL_ATTRIBUTES),
        )
        rt.al.async_start()
    if opts.get(CONF_AL_RESUME_ON_CROSS, DEFAULT_AL_RESUME_ON_CROSS):
        rt.al_resume = AlResumeFeature(hass)
        rt.al_resume.async_start()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    for provider in rt.providers:
        try:
            await provider.async_start()
        except Exception:  # noqa: BLE001 - one provider must not block the others
            _LOGGER.exception("Failed to start %s provider", provider.protocol)

    hours = float(opts.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL_HOURS))

    async def _periodic(_now) -> None:
        for provider in rt.providers:
            await provider.async_refresh()

    rt.unsubs.append(async_track_time_interval(hass, _periodic, timedelta(hours=hours)))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _async_remove_own_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove devices this entry created by mistake in 0.1/0.2.

    Those versions attached sensors with a DeviceInfo carrying the switch's
    identifiers, which since HA 2026.x creates a separate device. This
    integration never owns devices, so any device whose only config entry is
    this one is such a leftover.
    """
    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if set(device.config_entries) == {entry.entry_id}:
            dev_reg.async_remove_device(device.id)


async def _async_reload(hass: HomeAssistant, entry: BindingAwarenessConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BindingAwarenessConfigEntry) -> bool:
    rt = entry.runtime_data
    for unsub in rt.unsubs:
        unsub()
    if rt.al:
        rt.al.async_stop()
    if rt.al_resume:
        rt.al_resume.async_stop()
    for provider in rt.providers:
        await provider.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
