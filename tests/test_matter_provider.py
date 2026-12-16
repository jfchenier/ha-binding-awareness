"""MatterProvider against a mocked Matter client."""

from types import SimpleNamespace

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from matter_server.common.models import EventType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.binding_awareness.core import BindingCore
from custom_components.binding_awareness.providers.matter import MatterProvider

FAB = 0x00000000DEADBEEF
FAB_HEX = f"{FAB:016X}"


class FakeClient:
    def __init__(self, nodes):
        self.nodes = nodes
        self.server_info = SimpleNamespace(compressed_fabric_id=FAB)
        self.subs = []

    def get_nodes(self):
        return list(self.nodes.values())

    def subscribe_events(
        self, callback, event_filter=None, node_filter=None, attr_path_filter=None
    ):
        sub = (callback, event_filter, attr_path_filter)
        self.subs.append(sub)
        return lambda: self.subs.remove(sub)

    def fire_attr(self, node_id, path, value):
        self.nodes[node_id].node_data.attributes[path] = value
        for cb, evt, p in list(self.subs):
            if evt == EventType.ATTRIBUTE_UPDATED and p == path:
                cb(evt, value)


def node(node_id, attrs):
    return SimpleNamespace(node_id=node_id, node_data=SimpleNamespace(attributes=attrs))


async def test_provider_end_to_end(hass: HomeAssistant, freezer):
    matter_entry = MockConfigEntry(domain="matter")
    matter_entry.add_to_hass(hass)
    nodes = {
        20: node(
            20,
            {
                "0/62/5": 1,
                "2/30/0": [{"2": 0x1001, "4": 8, "254": 1}],
                "0/63/1": [{"1": 0x1001, "2": [1], "254": 1}],
            },
        ),  # switch (own load in group)
        10: node(10, {"0/62/5": 1, "0/63/1": [{"1": 0x1001, "2": [1], "254": 1}]}),
        11: node(11, {"0/62/5": 1, "0/63/1": []}),
    }
    client = FakeClient(nodes)

    devreg, entreg = dr.async_get(hass), er.async_get(hass)
    ids = {}
    for nid in (20, 10, 11):
        dev = devreg.async_get_or_create(
            config_entry_id=matter_entry.entry_id,
            identifiers={("matter", f"deviceid_{FAB_HEX}-{nid:016X}-MatterNodeDevice")},
        )
        ids[nid] = dev.id
        entreg.async_get_or_create(
            "light",
            "matter",
            f"{FAB_HEX}-{nid:016X}-MatterNodeDevice-1-MatterLight-6-0",
            device_id=dev.id,
            suggested_object_id=f"n{nid}",
            config_entry=matter_entry,
        )

    core = BindingCore(hass)
    provider = MatterProvider(hass, core)
    provider._client = lambda: client  # the real one reads the Matter config entry
    core.providers["matter"] = provider
    await provider.async_start()

    from custom_components.binding_awareness.models import SourceRef

    src = SourceRef("matter", ids[20])
    assert core.lights_for(src) == {"light.n10"}  # own load (node 20) excluded

    # Bulb 11 joins the group: map updates without restart.
    client.fire_attr(11, "0/63/1", [{"1": 0x1001, "2": [1], "254": 1}])
    freezer.tick(3)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert core.lights_for(src) == {"light.n10", "light.n11"}

    diag = provider.diagnostics()
    assert "20" in diag["nodes"] and diag["nodes"]["20"]["bindings"]["2"]
    await provider.async_stop()
    assert client.subs == []
