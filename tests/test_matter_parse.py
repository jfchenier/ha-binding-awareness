"""Matter Binding / GroupTable parsing and snapshot building."""

from custom_components.binding_awareness.models import SourceRef, TargetRef
from custom_components.binding_awareness.providers.matter import (
    build_entries,
    parse_light_unique_id,
)
from custom_components.binding_awareness.providers.matter_parse import (
    group_members,
    parse_binding_list,
    parse_group_table,
)

SRC = SourceRef("matter", "dev-switch")


def test_parse_binding_tag_keys_and_fabric_filter():
    raw = [
        {"1": 12, "3": 1, "4": 8, "254": 1},
        {"2": 0x1001, "4": 8, "254": 1},
        {"1": 99, "3": 1, "254": 2},  # other fabric
    ]
    out = parse_binding_list(raw, source_endpoint=2, fabric_index=1)
    assert [(b.node, b.group, b.endpoint, b.cluster) for b in out] == [
        (12, None, 1, 8),
        (None, 0x1001, None, 8),
    ]


def test_parse_binding_named_keys():
    raw = [{"node": 5, "endpoint": 1, "cluster": None, "fabricIndex": 3}]
    out = parse_binding_list(raw, 1, 3)
    assert out[0].node == 5 and out[0].cluster is None


def test_parse_group_table():
    raw = [
        {"1": 0x1001, "2": [1], "3": "Kitchen", "254": 1},
        {"1": 0x2002, "2": [1, 2], "254": 2},
    ]
    assert parse_group_table(raw, 1) == {0x1001: {1}}


def test_group_expansion_and_own_endpoint_exclusion():
    group_tables = {
        10: {0x1001: {1}},
        11: {0x1001: {1}},
        20: {0x1001: {1}},  # the switch itself is in the group (its load)
        30: {0x2002: {1}},
    }
    assert group_members(group_tables, 0x1001) == {(10, 1), (11, 1), (20, 1)}
    bindings = {
        2: [{"2": 0x1001, "4": 8, "254": 1}, {"2": 0x1001, "4": 6, "254": 1}],
        3: [{"1": 20, "3": 1, "254": 1}, {"1": 30, "3": 1, "254": 1}],
    }
    entries = build_entries(SRC, 20, bindings, group_tables, 1)
    group_entries = [e for e in entries if e.kind == "group"]
    assert {e.cluster for e in group_entries} == {6, 8}
    for e in group_entries:
        assert e.targets == {TargetRef("matter", "10", 1), TargetRef("matter", "11", 1)}
    direct = [e for e in entries if e.kind == "direct"]
    assert len(direct) == 1  # own node dropped
    assert direct[0].targets == {TargetRef("matter", "30", 1)}


def test_empty_group():
    entries = build_entries(SRC, 1, {1: [{"2": 7, "254": 1}]}, {}, 1)
    assert entries[0].group_id == 7 and entries[0].targets == set()


def test_parse_light_unique_id():
    fab = "00000000DEADBEEF"
    assert parse_light_unique_id(
        fab, f"{fab}-000000000000000C-MatterNodeDevice-1-MatterLight-6-0"
    ) == (12, 1)
    assert parse_light_unique_id(fab, f"{fab}-000000000000000C-5-5-MatterLight-6-0") == (12, 5)
    assert parse_light_unique_id(fab, "OTHER-000000000000000C-MatterNodeDevice-1-x-6-0") is None


def test_real_dump_large_bedroom():
    import json
    from pathlib import Path

    data = json.loads((Path(__file__).parent / "fixtures/matter_large_bedroom.json").read_text())
    sw, bulb = data["switch_node"], data["bulb_node"]
    tables = {
        sw: parse_group_table(data["switch"]["0/63/1"], data["switch"]["0/62/5"]),
        bulb: parse_group_table(data["bulb"]["0/63/1"], data["bulb"]["0/62/5"]),
    }
    entries = build_entries(SRC, sw, {2: data["switch"]["2/30/0"]}, tables, 2)
    assert [(e.kind, e.group_id, e.cluster) for e in entries] == [("group", 6, 8), ("group", 6, 6)]
    assert all(e.targets == {TargetRef("matter", str(bulb), 1)} for e in entries)
    # Wrong fabric (Google's) sees nothing.
    assert build_entries(SRC, sw, {2: data["switch"]["2/30/0"]}, tables, 1) == []
    assert parse_light_unique_id(
        "B6F01A71A78EA9B0", "B6F01A71A78EA9B0-000000000000005D-MatterNodeDevice-1-MatterLight-6-0"
    ) == (93, 1)
