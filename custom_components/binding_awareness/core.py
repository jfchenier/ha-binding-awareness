"""BindingCore: merges provider snapshots into a switch -> lights map."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from .const import DIMMING_CLUSTERS
from .models import BindingSnapshot, PressEvent, SourceRef, TargetRef

if TYPE_CHECKING:
    from .providers import Provider

_LOGGER = logging.getLogger(__name__)

PressCallback = Callable[[PressEvent], None]
MapChangedCallback = Callable[[set[SourceRef]], None]


@dataclass
class ResolvedSource:
    """Cached resolution of one source's snapshot."""

    lights_by_cluster: dict[int | None, set[str]] = field(default_factory=dict)
    unresolved: set[TargetRef] = field(default_factory=set)
    groups: set[int] = field(default_factory=set)
    empty_groups: set[int] = field(default_factory=set)

    def lights(self, clusters: Iterable[int | None]) -> set[str]:
        out: set[str] = set()
        for cluster in clusters:
            out |= self.lights_by_cluster.get(cluster, set())
        return out


class BindingCore:
    """Holds the binding map and dispatches events to features."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.providers: dict[str, Provider] = {}
        self._snapshots: dict[SourceRef, BindingSnapshot] = {}
        self._resolved: dict[SourceRef, ResolvedSource] = {}
        self._reverse: dict[str, set[SourceRef]] = {}
        self._press_visibility: dict[SourceRef, str] = {}
        self._press_subs: list[PressCallback] = []
        self._map_subs: list[MapChangedCallback] = []

    # ------------------------------------------------------------------ API

    @property
    def sources(self) -> set[SourceRef]:
        return set(self._snapshots)

    def snapshot(self, source: SourceRef) -> BindingSnapshot | None:
        return self._snapshots.get(source)

    def lights_for(
        self,
        source: SourceRef,
        clusters: Iterable[int | None] = DIMMING_CLUSTERS,
    ) -> set[str]:
        """Return the light entity ids a source controls."""
        if (resolved := self._resolved.get(source)) is None:
            return set()
        return resolved.lights(clusters)

    def sources_for(self, light_entity_id: str) -> set[SourceRef]:
        """Reverse lookup: which sources control this light (dimming clusters)."""
        return set(self._reverse.get(light_entity_id, set()))

    def resolved(self, source: SourceRef) -> ResolvedSource | None:
        return self._resolved.get(source)

    def press_visibility(self, source: SourceRef) -> str:
        return self._press_visibility.get(source, "unknown")

    @callback
    def async_subscribe_presses(self, cb: PressCallback) -> CALLBACK_TYPE:
        self._press_subs.append(cb)
        return lambda: self._press_subs.remove(cb)

    @callback
    def async_subscribe_map_changed(self, cb: MapChangedCallback) -> CALLBACK_TYPE:
        self._map_subs.append(cb)
        return lambda: self._map_subs.remove(cb)

    # ----------------------------------------------------- provider inputs

    @callback
    def async_set_press_visibility(self, source: SourceRef, visibility: str) -> None:
        self._press_visibility[source] = visibility

    @callback
    def async_dispatch_press(self, event: PressEvent) -> None:
        _LOGGER.debug("Press %s", event)
        for cb in list(self._press_subs):
            try:
                cb(event)
            except Exception:  # noqa: BLE001 - one feature must not break others
                _LOGGER.exception("Press subscriber failed for %s", event)

    @callback
    def async_replace_protocol(self, protocol: str, snapshots: Iterable[BindingSnapshot]) -> None:
        """Replace every snapshot of a protocol with a fresh set."""
        new = {s.source: s for s in snapshots}
        old_sources = {s for s in self._snapshots if s.protocol == protocol}
        changed: set[SourceRef] = set()
        for source in old_sources - new.keys():
            self._snapshots.pop(source)
            changed.add(source)
        for source, snap in new.items():
            self._snapshots[source] = snap
            changed.add(source)
        self._finish_update(changed)

    @callback
    def async_update_snapshot(self, snapshot: BindingSnapshot) -> None:
        """Insert or replace one snapshot.

        An incomplete snapshot never replaces a complete one: the last good
        data is kept and flagged incomplete instead.
        """
        prev = self._snapshots.get(snapshot.source)
        if not snapshot.complete and prev is not None and prev.complete:
            prev.complete = False
            snapshot = prev
        self._snapshots[snapshot.source] = snapshot
        self._finish_update({snapshot.source})

    @callback
    def async_mark_stale(self, protocol: str, stale: bool) -> None:
        for source, snap in self._snapshots.items():
            if source.protocol == protocol:
                snap.stale = stale

    @callback
    def async_reresolve(self) -> None:
        """Re-run entity resolution (e.g. after entity registry changes)."""
        self._finish_update(set(self._snapshots))

    # ------------------------------------------------------------ internals

    def _resolve(self, snapshot: BindingSnapshot) -> ResolvedSource:
        provider = self.providers.get(snapshot.source.protocol)
        out = ResolvedSource()
        for entry in snapshot.entries:
            if entry.group_id is not None:
                out.groups.add(entry.group_id)
                if not entry.targets:
                    out.empty_groups.add(entry.group_id)
            bucket = out.lights_by_cluster.setdefault(entry.cluster, set())
            for target in entry.targets:
                entity_id = provider.resolve_target(target) if provider else None
                if entity_id is None:
                    out.unresolved.add(target)
                else:
                    bucket.add(entity_id)
        return out

    def _finish_update(self, changed: set[SourceRef]) -> None:
        before = {s: self._resolved.get(s) for s in changed}
        for source in changed:
            if (snap := self._snapshots.get(source)) is None:
                self._resolved.pop(source, None)
            else:
                self._resolved[source] = self._resolve(snap)
        self._rebuild_reverse()
        really_changed = {s for s in changed if before.get(s) != self._resolved.get(s)} | {
            s for s in changed if s not in self._snapshots
        }
        _LOGGER.debug(
            "Binding map rebuilt: %d sources, %d changed",
            len(self._snapshots),
            len(really_changed),
        )
        for cb in list(self._map_subs):
            try:
                cb(changed)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Map-changed subscriber failed")

    def _rebuild_reverse(self) -> None:
        reverse: dict[str, set[SourceRef]] = {}
        for source, resolved in self._resolved.items():
            for light in resolved.lights(DIMMING_CLUSTERS):
                reverse.setdefault(light, set()).add(source)
        self._reverse = reverse

    # ---------------------------------------------------------- reporting

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for source, snap in self._snapshots.items():
            resolved = self._resolved.get(source, ResolvedSource())
            out[source.device_id] = {
                "protocol": source.protocol,
                "lights": sorted(resolved.lights(DIMMING_CLUSTERS)),
                "all_lights": sorted(
                    set().union(*resolved.lights_by_cluster.values())
                    if resolved.lights_by_cluster
                    else set()
                ),
                "groups": sorted(resolved.groups),
                "empty_groups": sorted(resolved.empty_groups),
                "unresolved_targets": sorted(
                    (t.as_dict() for t in resolved.unresolved),
                    key=lambda t: (t["node"], t["endpoint"]),
                ),
                "press_visibility": self.press_visibility(source),
                "last_refresh": snap.fetched_at.isoformat(),
                "complete": snap.complete,
                "stale": snap.stale,
                "entries": [e.as_dict() for e in snap.entries],
            }
        return out
