"""Device registry helpers that work across HA versions."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


def find_device(hass: HomeAssistant, domain: str, identifier: str) -> dr.DeviceEntry | None:
    """Return another integration's device by its identifier.

    HA 2026.x made identifiers unique per config entry only and deprecated
    ``async_get_device(identifiers=...)`` in favour of
    ``async_get_device_by_identifier(identifier, config_entry_id)``.
    """
    dev_reg = dr.async_get(hass)
    ident = (domain, identifier)
    if hasattr(dev_reg, "async_get_device_by_identifier"):
        for entry in hass.config_entries.async_entries(domain):
            if (
                device := dev_reg.async_get_device_by_identifier(ident, entry.entry_id)
            ) is not None:
                return device
        return None
    return dev_reg.async_get_device(identifiers={ident})
