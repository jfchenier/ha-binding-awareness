"""ZHA provider: parsing, resolution, mocked zigpy queries."""

from types import SimpleNamespace

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.binding_awareness.core import BindingCore
from custom_components.binding_awareness.models import PressEvent, PressKind, SourceRef, TargetRef
from custom_components.binding_awareness.providers import zha as zha_mod
from custom_components.binding_awareness.providers.zha import ZhaProvider
from custom_components.binding_awareness.providers.zha_parse import (
    RawZhaBinding,
    build_entries,
    build_light_index,
    coordinator_bound,
    normalize_binding,
    parse_light_unique_id,
    zha_event_kind,
)

SWITCH = "04:cd:15:ff:fe:db:88:80"  # bathroom Inovelli Blue
COORD = "00:12:4b:00:aa:bb:cc:dd"
BULB1 = "a4:c1:38:00:00:00:00:01"
BULB2 = "a4:c1:38:00:00:00:00:02"
SRC = SourceRef("zha", "dev")


def binding(ep, cluster, *, group=None, ieee=None, dst_ep=None):
    if group is not None:
        dst = SimpleNamespace(addrmode=0x01, nwk=group)
    else:
        dst = SimpleNamespace(addrmode=0x03, ieee=ieee, endpoint=dst_ep)
    return SimpleNamespace(SrcAddress=SWITCH, SrcEndpoint=ep, ClusterId=cluster, DstAddress=dst)


def test_normalize_and_build():
    rows = [
        normalize_binding(binding(2, 6, ieee=COORD, dst_ep=1)),  # coordinator: presses
        normalize_binding(binding(2, 8, ieee=COORD, dst_ep=1)),
        normalize_binding(binding(2, 8, group=0x0002)),
        normalize_binding(binding(2, 6, ieee=BULB2.upper(), dst_ep=11)),
    ]
    assert rows[2] == RawZhaBinding(2, 8, 2, None, None)
    groups = {2: [(BULB1, 11), (COORD, 1), (SWITCH, 1)]}
    entries = build_entries(SRC, SWITCH, rows, lambda g: groups.get(g, []), {COORD})
    assert [(e.kind, e.cluster) for e in entries] == [("group", 8), ("direct", 6)]
    assert entries[0].targets == {TargetRef("zha", BULB1, 11)}
    assert entries[1].targets == {TargetRef("zha", BULB2, 11)}
    assert coordinator_bound(rows, COORD.upper())


def test_light_unique_ids():
    assert parse_light_unique_id(f"{SWITCH}-1") == (SWITCH, 1, None)
    assert parse_light_unique_id("light_zha_group_0x0002") is None
    idx = build_light_index([(f"{BULB1}-11-x", "light.suffixed"), (f"{BULB1}-11", "light.plain")])
    assert idx == {(BULB1, 11): "light.plain"}


def test_zha_event_kinds():
    assert zha_event_kind("button_2_hold") == ("button_2", "hold_start", None)
    assert zha_event_kind("button_2_release") == ("button_2", "hold_end", None)
    assert zha_event_kind("button_1_double") == ("button_1", "multi", 2)
    assert zha_event_kind("move_with_on_off") == ("move_with_on_off", "hold_start", None)
    assert zha_event_kind("step") is None


class FakeZdo:
    def __init__(self, table, fail=False):
        self.table, self.fail, self.calls = table, fail, []

    async def Mgmt_Bind_req(self, index):  # noqa: N802 - zigpy name
        self.calls.append(index)
        if self.fail:
            raise TimeoutError
        page = self.table[index : index + 2]  # 2 rows per page, like real devices
        return [0, len(self.table), index, page]


def fake_device(ieee, *, mains=True, out=(6, 8), table=()):
    return SimpleNamespace(
        ieee=ieee,
        node_desc=SimpleNamespace(is_mains_powered=mains),
        endpoints={0: SimpleNamespace(), 1: SimpleNamespace(out_clusters={c: None for c in out})},
        zdo=FakeZdo(list(table)),
    )


async def test_provider_end_to_end(hass: HomeAssistant, monkeypatch):
    monkeypatch.setattr(zha_mod, "QUERY_SPACING_S", 0)
    switch = fake_device(
        SWITCH,
        table=[
            binding(2, 6, ieee=COORD, dst_ep=1),
            binding(2, 8, ieee=COORD, dst_ep=1),
            binding(2, 8, group=2),
            binding(2, 6, group=2),
        ],
    )
    remote = fake_device("cc:cc:cc:cc:cc:cc:cc:cc", mains=False)  # battery: skipped
    bulb = fake_device(BULB1, out=())
    groups = {2: SimpleNamespace(members={(BULB1, 11): None})}
    app = SimpleNamespace(
        devices={d.ieee: d for d in (switch, remote, bulb)},
        groups=groups,
        state=SimpleNamespace(node_info=SimpleNamespace(ieee=COORD)),
    )

    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    devreg, entreg = dr.async_get(hass), er.async_get(hass)
    sw_dev = devreg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("zha", SWITCH)}
    )
    bulb_dev = devreg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("zha", BULB1)}
    )
    entreg.async_get_or_create(
        "light",
        "zha",
        f"{BULB1}-11",
        device_id=bulb_dev.id,
        suggested_object_id="mirror_1",
        config_entry=entry,
    )
    entreg.async_get_or_create(
        "event",
        "zha",
        f"{SWITCH}-2-button_up",
        device_id=sw_dev.id,
        original_name="Up button",
        config_entry=entry,
    )

    core = BindingCore(hass)
    provider = ZhaProvider(hass, core)
    provider._app = lambda: app
    core.providers["zha"] = provider
    await provider.async_start()
    await provider._worker
    provider.async_rebuild()

    src = SourceRef("zha", sw_dev.id)
    assert core.lights_for(src) == {"light.mirror_1"}
    assert switch.zdo.calls == [0, 2]  # paged
    assert remote.zdo.calls == [] and bulb.zdo.calls == []
    assert core.press_visibility(src) == "event_entities"

    # Group membership change: re-expanded without a device query.
    BULB2_DEV = devreg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("zha", BULB2)}
    )
    entreg.async_get_or_create(
        "light",
        "zha",
        f"{BULB2}-11",
        device_id=BULB2_DEV.id,
        suggested_object_id="mirror_2",
        config_entry=entry,
    )
    groups[2].members[(BULB2, 11)] = None
    provider.async_rebuild()
    assert core.lights_for(src) == {"light.mirror_1", "light.mirror_2"}
    assert switch.zdo.calls == [0, 2]

    # Hold start re-queries at most once per window.
    core.async_dispatch_press(PressEvent(src, "up", PressKind.HOLD_START, None, None))
    core.async_dispatch_press(PressEvent(src, "up", PressKind.HOLD_START, None, None))
    await provider._worker
    assert switch.zdo.calls == [0, 2, 0, 2]

    # A failed read keeps the last good map, flagged incomplete.
    switch.zdo.fail = True
    await provider.async_refresh(sw_dev.id)
    await provider._worker
    provider.async_rebuild()
    assert core.lights_for(src) == {"light.mirror_1", "light.mirror_2"}
    assert core.snapshot(src).complete is False
    assert provider.diagnostics()["devices"][SWITCH]["error"]
    await provider.async_stop()
