import pytest
from java_forge_mcp.harness.blueprint_compiler import BlueprintError, load_catalog, to_ascii, to_mermaid, validate

CAT = load_catalog()
GOOD = {"nodes": [{"id": "cap", "type": "vehicle.capture", "params": {"max_blocks": 4500}},
                  {"id": "rnd", "type": "vehicle.render_blockstate"}, {"id": "ev", "type": "event.player_interact"}],
        "edges": [{"from": "ev.then", "to": "cap.do"}, {"from": "ev.pos", "to": "cap.origin"},
                  {"from": "cap.then", "to": "rnd.do"}, {"from": "cap.vehicle", "to": "rnd.vehicle"}]}


def bad(bp, frag):
    with pytest.raises(BlueprintError) as ei:
        validate(bp, CAT)
    assert any(frag in e for e in ei.value.errors), ei.value.errors


def test_catalog_loads():
    assert "vehicle.dock_90" in CAT["nodes"]


def test_good_graph_and_views():
    validate(GOOD, CAT)
    assert "cap" in to_ascii(GOOD, CAT) and to_mermaid(GOOD, CAT).startswith("flowchart")


def test_type_mismatch():
    bad({**GOOD, "edges": [{"from": "ev.pos", "to": "rnd.vehicle"}]}, "type mismatch")


def test_unknown_type_and_pin():
    bad({"nodes": [{"id": "a", "type": "nope"}], "edges": []}, "unknown node type")
    bad({**GOOD, "edges": [{"from": "ev.zzz", "to": "cap.do"}]}, "unknown pin")


def test_capture_limit_and_locked_param():
    bad({"nodes": [{"id": "c", "type": "vehicle.capture", "params": {"max_blocks": 4501}}], "edges": []}, "exceeds max")
    bad({"nodes": [{"id": "r", "type": "vehicle.render_blockstate", "params": {"non_full_blockstate": False}}], "edges": []}, "locked")


def test_exec_cycle():
    bp = {"nodes": [{"id": "a", "type": "vehicle.level_hold"}, {"id": "b", "type": "vehicle.level_hold"}],
          "edges": [{"from": "a.then", "to": "b.do"}, {"from": "b.then", "to": "a.do"}]}
    bad(bp, "cycle")
