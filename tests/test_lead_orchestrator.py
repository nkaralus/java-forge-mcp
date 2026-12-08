"""Tests for the Lead Orchestrator upgrade in java-forge-mcp."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from java_forge_mcp.cascade.pipeline_fsm import (
    PipelineFSM,
    PipelineState,
    forge_run_pipeline,
)
from java_forge_mcp.cascade.structure_guards import validate_structure_code
from java_forge_mcp.cascade.symbol_atlas import (
    assert_preflight_clean,
    build_symbol_atlas,
    lint_staged_files,
)
from java_forge_mcp.harness.rag_promoter import (
    promote_cora_memory,
    promote_verified_pattern,
)
from java_forge_mcp.telemetry.router_gpu_lock import (
    GPULockManager,
    GPULockState,
    generate_models_ini,
)


def test_pipeline_fsm_happy_path_and_shadow_staging(tmp_path: Path) -> None:
    untouched = tmp_path / "Untouched.java"
    untouched.write_text("class Untouched {}", encoding="utf-8")

    res = forge_run_pipeline(
        str(tmp_path),
        staged_writes={"src/main/java/TestMod.java": "public class TestMod {}"},
        untouched_files=["Untouched.java"],
        run_id="run_test_ok",
    )
    assert res["ok"] is True
    assert res["committed"] is True
    assert (tmp_path / "src/main/java/TestMod.java").read_text(encoding="utf-8") == "public class TestMod {}"
    state_data = json.loads((tmp_path / ".cascade_java/run_test_ok/pipeline_state.json").read_text(encoding="utf-8"))
    assert state_data["current_state"] == PipelineState.RAG_MEMORY_COMMIT.value
    assert state_data["committed"] is True


def test_pipeline_fsm_rollback_and_dlq_halt_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "src/Existing.java"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("original", encoding="utf-8")

    fsm = PipelineFSM(tmp_path, run_id="run_test_fail")

    def _codegen(f: PipelineFSM):
        f.stage.stage_write("src/Existing.java", "mutated")
        return {"staged": ["src/Existing.java"]}

    def _fail_ast(f: PipelineFSM):
        raise RuntimeError("AST gate failed")

    res = fsm.run(
        handlers={
            PipelineState.EXECUTE_CODEGEN: _codegen,
            PipelineState.STATIC_AST_GATE: _fail_ast,
        }
    )
    assert res["ok"] is False
    assert res["state"] == PipelineState.DLQ_HALT.value
    assert target.read_text(encoding="utf-8") == "original"


def test_symbol_atlas_and_preflight_linter(tmp_path: Path) -> None:
    atlas = build_symbol_atlas(output_path=tmp_path / "atlas.json")
    assert "/api/write" in atlas["routes"]
    assert "/api/cora/mind" in atlas["routes"]

    bad_files = {
        "data/mod/recipes/test.json": "{}",
        "src/Bad.java": "PlatformBridgeState x; new ResourceLocation(\"a\", \"b\"); String u = \"/api/notes\";",
    }
    violations = lint_staged_files(bad_files, atlas=atlas)
    rules = {v.rule for v in violations}
    assert "PLURAL_DATAPACK_FOLDER" in rules
    assert "HALLUCINATED_CLASS" in rules
    assert "LEGACY_120_API" in rules
    assert "DEAD_ENDPOINT" in rules

    with pytest.raises(ValueError):
        assert_preflight_clean(bad_files, atlas=atlas)


def test_router_models_ini_and_gpu_lock(tmp_path: Path) -> None:
    ini_text = generate_models_ini(tmp_path / "models.ini")
    assert "models-max = 1" in ini_text
    assert "fold-system = true" in ini_text

    mgr = GPULockManager(vram_threshold_mb=800)
    with pytest.raises(RuntimeError):
        mgr.transition(GPULockState.MC_CLIENT, vram_mb=1200)
    assert mgr.transition(GPULockState.MC_CLIENT, vram_mb=500) == GPULockState.MC_CLIENT
    reclaimed = mgr.reclaim_resident_brain(brain_url="http://127.0.0.1:59999/health")
    assert reclaimed["state"] == GPULockState.RESIDENT_BRAIN_4B.value


def test_structure_guards() -> None:
    bad = validate_structure_code("level.setBlock(pos, state, 3); AABB box = new AABB(pos);")
    assert bad.ok is False
    assert len(bad.missing_laws) >= 3

    good = validate_structure_code(
        "StructureTemplate tpl; level.setBlock(pos, state, Block.UPDATE_CLIENTS | Block.UPDATE_KNOWN_SHAPE | Block.UPDATE_SUPPRESS_DROPS); AABB dryRun = box;"
    )
    assert good.ok is True


def test_rag_promoter_endpoints() -> None:
    calls = []

    def _mock_post(url: str, payload: dict) -> int:
        calls.append((url, payload))
        return 200

    r1 = promote_verified_pattern("TestNote", "Body", post_fn=_mock_post)
    assert r1["ok"] is True
    assert calls[0][0].endswith("/api/write")
    assert calls[0][1]["tag"] == "java-forge-verified"

    r2 = promote_cora_memory("Cora remembers", post_fn=_mock_post)
    assert r2["ok"] is True
    assert calls[1][0].endswith("/api/cora/mind")
    assert calls[1][1]["channel"] == "engineering"
