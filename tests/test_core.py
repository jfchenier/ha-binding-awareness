"""BindingCore: resolution, cluster filtering, reverse lookup, incomplete snapshots."""

from datetime import UTC, datetime

from homeassistant.core import HomeAssistant

from custom_components.binding_awareness.core import BindingCore
from custom_components.binding_awareness.models import (
    BindingEntry,
    BindingSnapshot,
    SourceRef,
    TargetRef,
)

NOW = datetime(2026, 12, 14, tzinfo=UTC)
A = SourceRef("matter", "switch-a")
B = SourceRef("matter", "switch-b")


class FakeProvider:
    protocol = "matter"

    def __init__(self, table):
        self.table = table

    def resolve_target(self, target):
        return self.table.get((target.node, target.endpoint))


def t(node, ep=1):
    return TargetRef("matter", str(node), ep)


def snap(source, entries, complete=True):
    return BindingSnapshot(source, entries, NOW, complete)


async def test_resolution_and_filters(hass: HomeAssistant):
    core = BindingCore(hass)
    core.providers["matter"] = FakeProvider({("1", 1): "light.one", ("2", 1): "light.two"})
    changed = []
    core.async_subscribe_map_changed(changed.append)
    core.async_replace_protocol(
        "matter",
        [
            snap(
                A,
                [
                    BindingEntry(A, 2, 8, "group", 5, {t(1), t(2), t(9)}),
                    BindingEntry(A, 2, 0x0300, "direct", None, {t(3)}),  # color only
                ],
            ),
            snap(B, [BindingEntry(B, 2, None, "direct", None, {t(2)})]),
        ],
    )
    assert core.lights_for(A) == {"light.one", "light.two"}
    assert core.resolved(A).unresolved == {t(9), t(3)}
    assert core.resolved(A).groups == {5}
    assert core.sources_for("light.two") == {A, B}
    assert changed and changed[-1] == {A, B}

    # Rebinding: B disappears, A changes; no restart needed.
    core.async_replace_protocol(
        "matter", [snap(A, [BindingEntry(A, 2, 8, "direct", None, {t(1)})])]
    )
    assert core.lights_for(A) == {"light.one"}
    assert core.lights_for(B) == set()
    assert core.sources_for("light.two") == set()


async def test_incomplete_keeps_last_good(hass: HomeAssistant):
    core = BindingCore(hass)
    core.providers["matter"] = FakeProvider({("1", 1): "light.one"})
    core.async_update_snapshot(snap(A, [BindingEntry(A, 1, None, "direct", None, {t(1)})]))
    core.async_update_snapshot(snap(A, [], complete=False))
    assert core.lights_for(A) == {"light.one"}
    assert core.snapshot(A).complete is False
    assert core.as_dict()["switch-a"]["complete"] is False
