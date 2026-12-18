"""Config entry diagnostics download."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import BindingAwarenessConfigEntry

# Fabric ids / network keys. Group names and node ids are kept: they're what
# you need to debug a binding.
TO_REDACT = {"fabric", "network_key", "ipk", "epoch_key", "epochKey0", "epochKey1", "epochKey2"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BindingAwarenessConfigEntry
) -> dict[str, Any]:
    rt = entry.runtime_data
    return {
        "options": dict(entry.options),
        "map": rt.core.as_dict(),
        "providers": {
            p.protocol: async_redact_data(p.diagnostics(), TO_REDACT) for p in rt.providers
        },
        "adaptive_lighting": {
            "enabled": rt.al is not None,
            "available": rt.al.available if rt.al else False,
            "manual_attributes": rt.al.manual_attributes if rt.al else None,
            "selective_supported": rt.al.selective_supported if rt.al else None,
            "last_calls": rt.al.last_calls if rt.al else [],
            "resume_on_cross": rt.al_resume is not None,
            "last_releases": rt.al_resume.last_releases if rt.al_resume else [],
        },
    }
