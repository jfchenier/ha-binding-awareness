"""Protocol providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from ..core import BindingCore
    from ..models import TargetRef


class Provider(ABC):
    """A source of binding snapshots for one protocol."""

    protocol: str

    def __init__(self, hass: HomeAssistant, core: BindingCore) -> None:
        self.hass = hass
        self.core = core

    @classmethod
    @abstractmethod
    def is_available(cls, hass: HomeAssistant) -> bool:
        """Return True if the underlying HA integration is loaded."""

    @abstractmethod
    async def async_start(self) -> None:
        """Subscribe to change events and do the initial full rebuild."""

    @abstractmethod
    async def async_stop(self) -> None:
        """Unsubscribe everything."""

    @abstractmethod
    async def async_refresh(self, device_id: str | None = None) -> None:
        """Rebuild snapshots (one device, or all)."""

    @abstractmethod
    def resolve_target(self, target: TargetRef) -> str | None:
        """Return the HA light entity_id for a target endpoint, if any."""

    @abstractmethod
    def diagnostics(self) -> dict[str, Any]:
        """Return raw provider data for the diagnostics download."""
