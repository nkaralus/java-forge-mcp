"""Tests for Phase 6: Cora dual-form companion, emotions JSON, Mule slot brain, and RAG idea keeper."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from java_forge_mcp.harness.blueprint_compiler import load_catalog
from java_forge_mcp.harness.cora_mind_bridge import (
    CoraSlotError,
    retrieve_cora_ideas,
    save_cora_idea,
    validate_cora_slot,
)
from java_forge_mcp.harness.java_emitter import lint_neoforge_java
from java_forge_mcp.harness.rag_promoter import promote_verified_pattern

ROOT = Path(__file__).resolve().parent.parent


def test_cora_reference_images_and_emotions_json_exist() -> None:
    assert (ROOT / "docs/assets/cora/cora_bot.jpg").is_file()
    assert (ROOT / "docs/assets/cora/cora_human_form_holograph.jpg").is_file()

    emo_path = ROOT / "mod_template/src/main/resources/data/forgeai/cora/cora_emotions.json"
    data = json.loads(emo_path.read_text(encoding="utf-8"))
    for mood in ("IDLE_SMILE", "CURIOUS", "FOCUSED_SCAN", "BUILDING_HYPED", "PROUD", "ALERT_WARNING"):
        assert mood in data["moods"]


def test_cora_grimoire_nodes_registered() -> None:
    cat = load_catalog()
    for nid, ip in (
        ("Event_OnCoraChat", "10.2.1.32"),
        ("Action_CoraSetEmotionAndForm", "10.2.1.33"),
        ("Action_CoraSaveOrRunIdea", "10.2.1.34"),
    ):
        assert nid in cat["nodes"]
        assert cat["nodes"][nid]["subnet_ip"] == ip


def test_cora_slot_validator_rejects_prose_and_bad_ops() -> None:
    with pytest.raises(CoraSlotError, match="Prose/markdown"):
        validate_cora_slot('```json\n{"mood": "IDLE_SMILE"}\n```')
    with pytest.raises(CoraSlotError, match="Disallowed Cora action_op"):
        validate_cora_slot(
            json.dumps({"mood": "CURIOUS", "form": "DRONE", "reply": "hi", "action_op": "DROP_TABLE"})
        )

    ok = validate_cora_slot(
        json.dumps(
            {
                "mood": "BUILDING_HYPED",
                "form": "HOLOGRAM",
                "reply": "Switching to hologram and saving idea.",
                "action_op": "SAVE_IDEA_TO_RAG",
                "idea_tag": "broadside_v2",
            }
        )
    )
    assert ok["form"] == "HOLOGRAM"
    assert ok["action_op"] == "SAVE_IDEA_TO_RAG"


def test_cora_mind_rag_is_isolated_from_engineering_docs(tmp_path: Path) -> None:
    db = tmp_path / "rag.sqlite"
    promote_verified_pattern("HelmBlock", "class HelmBlock {}", db_path=db)
    save_cora_idea("airship_deck", "Add brass railing around the helm.", db_path=db)

    ideas = retrieve_cora_ideas("helm", db_path=db)
    assert len(ideas) == 1
    assert ideas[0]["tags"] == ["cora-mind"]
    assert "brass railing" in ideas[0]["content"]


def test_cora_java_files_and_snippet_pass_neoforge_lint() -> None:
    cora_dir = ROOT / "mod_template/src/main/java/com/axiom/forgeai/cora"
    java_files = list(cora_dir.glob("*.java"))
    assert len(java_files) == 5
    for jf in java_files:
        lint_neoforge_java(jf.read_text(encoding="utf-8"))

    tpl = ROOT / "java_forge_mcp/grimoire/java_snippets/cora/cora_companion.java.tpl"
    lint_neoforge_java(tpl.read_text(encoding="utf-8").replace("{{CLASS_NAME}}", "CoraHook"))
