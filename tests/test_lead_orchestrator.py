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
    GpuLockError,
    WorkerHealth,
    generate_models_ini,
    introspect_llama_cli_flags,
    probe_worker_health,
    router_argv,
    workers_from_manifest,
)


SKIP_HEAVY = ["COMPILE_AND_DATAGEN", "VISUAL_RENDER_GATE", "GAMETEST_EXECUTION_GATE"]


def _ok_post(url: str, payload: dict) -> int:
    return 200


def test_pipeline_fsm_happy_path_and_shadow_staging(tmp_path: Path) -> None:
    untouched = tmp_path / "Untouched.java"
    untouched.write_text("class Untouched {}", encoding="utf-8")

    res = forge_run_pipeline(
        str(tmp_path),
        staged_writes={"src/main/java/TestMod.java": "public class TestMod {}"},
        untouched_files=["Untouched.java"],
        run_id="run_test_ok",
        skip_gates=SKIP_HEAVY,
        rag_post_fn=_ok_post,
    )
    assert res["ok"] is True
    assert res["committed"] is True
    assert (tmp_path / "src/main/java/TestMod.java").read_text(encoding="utf-8") == "public class TestMod {}"
    state_data = json.loads((tmp_path / ".cascade_java/run_test_ok/pipeline_state.json").read_text(encoding="utf-8"))
    assert state_data["current_state"] == PipelineState.RAG_MEMORY_COMMIT.value
    assert state_data["committed"] is True
    assert sorted(state_data["skipped_gates"]) == sorted(SKIP_HEAVY)
    skipped = [h for h in state_data["history"] if h["status"] == "skipped"]
    assert {h["state"] for h in skipped} == set(SKIP_HEAVY)          # bypasses are recorded, never silent


def test_unconfigured_gates_fail_closed_and_roll_back(tmp_path: Path) -> None:
    fsm = PipelineFSM(tmp_path, run_id="run_open")
    res = fsm.run(handlers={})                       # no handlers at all: PREFLIGHT must refuse, not pass
    assert res["ok"] is False
    assert res["failed_state"] == PipelineState.PREFLIGHT_SYMBOL_CHECK.value
    assert "fail closed" in res["error"]
    assert not (tmp_path / "src").exists()
    dlq = (tmp_path / ".cascade_java/dlq.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(dlq[-1])["failed_state"] == "PREFLIGHT_SYMBOL_CHECK"


def test_compile_gate_without_gradle_wrapper_rolls_back_without_writing(tmp_path: Path) -> None:
    res = forge_run_pipeline(
        str(tmp_path),
        staged_writes={"src/main/java/A.java": "public class A {}"},
        run_id="run_nogradle",
        skip_gates=["VISUAL_RENDER_GATE", "GAMETEST_EXECUTION_GATE"],
        rag_post_fn=_ok_post,
    )
    assert res["ok"] is False and res["failed_state"] == "COMPILE_AND_DATAGEN"
    assert not (tmp_path / "src/main/java/A.java").exists()          # shadow staging: the repo was never written


@pytest.mark.parametrize("bad", ["../escape.java", "/abs/x.java", "C:/x.java", "build/x.java", ".git/config", "gradlew", "random/x.java"])
def test_staged_path_fence_rejects(tmp_path: Path, bad: str) -> None:
    res = forge_run_pipeline(str(tmp_path), staged_writes={bad: "x"}, run_id="run_fence", skip_gates=SKIP_HEAVY, rag_post_fn=_ok_post)
    assert res["ok"] is False and res["failed_state"] == "PLAN_DECOMPOSE"


def test_preflight_blocks_hallucinated_class_before_any_write(tmp_path: Path) -> None:
    res = forge_run_pipeline(
        str(tmp_path),
        staged_writes={"src/main/java/Bad.java": "class Bad { CoraHologramHands h; }"},
        run_id="run_halluc", skip_gates=SKIP_HEAVY, rag_post_fn=_ok_post,
    )
    assert res["ok"] is False and res["failed_state"] == "PREFLIGHT_SYMBOL_CHECK"
    assert "CoraHologramHands" in res["error"]
    assert not (tmp_path / "src/main/java/Bad.java").exists()


def test_residual_drift_outside_targets_blocks_commit(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    bystander = tmp_path / "docs/notes.md"
    bystander.write_text("v1", encoding="utf-8")

    def _drift(f: PipelineFSM):
        bystander.write_text("changed behind the pipeline's back", encoding="utf-8")
        return {}

    fsm = PipelineFSM(tmp_path, run_id="run_drift", skip_gates=SKIP_HEAVY)
    handlers = {
        PipelineState.EXECUTE_CODEGEN: lambda f: (f.stage.stage_write("src/A.java", "class A {}"), {})[1],
        PipelineState.PREFLIGHT_SYMBOL_CHECK: lambda f: {},
        PipelineState.STATIC_AST_GATE: _drift,
    }
    res = fsm.run(handlers=handlers)
    assert res["ok"] is False and res["failed_state"] == "ATOMIC_COMMIT"
    assert "residual" in res["error"]
    assert not (tmp_path / "src/A.java").exists()


def test_gametest_gate_takes_mc_client_and_always_reclaims_brain(tmp_path: Path) -> None:
    from types import SimpleNamespace
    (tmp_path / ("gradlew.bat" if __import__("os").name == "nt" else "gradlew")).write_text("x", encoding="utf-8")
    calls = []

    def runner(argv, **kw):
        calls.append(argv[1])
        return SimpleNamespace(returncode=1 if argv[1] == "runGameTestServer" else 0, stdout="", stderr="gametest boom")

    lock = GPULockManager(free_fn=lambda: {"ok": True}, reclaim_fn=lambda: calls.append("reclaim"))
    states = []
    orig = lock.transition
    lock.transition = lambda t, vram_mb=None: (states.append(t.value), orig(t, vram_mb=300))[1]
    res = forge_run_pipeline(
        str(tmp_path), staged_writes={"src/main/java/A.java": "public class A {}"}, run_id="run_gt",
        skip_gates=["VISUAL_RENDER_GATE"], gradle_runner=runner, gpu_lock=lock, rag_post_fn=_ok_post,
    )
    assert res["ok"] is False and res["failed_state"] == "GAMETEST_EXECUTION_GATE"
    assert calls == ["compileJava", "runGameTestServer", "reclaim"]      # brain reclaimed even though the gametest failed
    assert states == ["MC_CLIENT"]
    assert not (tmp_path / "src/main/java/A.java").exists()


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
    assert "models-max" not in ini_text and "fold-system" not in ini_text   # llama-server rejects both as preset keys
    assert ini_text.count("\n[") == 3 and "[coder]" in ini_text and "[eyes]" in ini_text and "[brain]" in ini_text
    with pytest.raises(GpuLockError):
        generate_models_ini(models_max=2)

    mgr = GPULockManager(vram_threshold_mb=800)
    with pytest.raises(GpuLockError):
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

    assert set(calls[0][1]) == {"tag", "body"}

    r2 = promote_cora_memory("Cora remembers", post_fn=_mock_post)
    assert r2["ok"] is True
    assert calls[1][0].endswith("/api/cora/mind")
    assert calls[1][1]["channel"] == "insight"
    assert set(calls[1][1]) == {"channel", "body", "source", "importance"}
    assert not any(u.endswith("/api/notes") for u, _ in calls)

    with pytest.raises(ValueError):                     # "engineering" is not a Mule channel
        promote_cora_memory("x", channel="engineering", post_fn=_mock_post)
    with pytest.raises(ValueError):
        promote_cora_memory("x", importance=2.0, post_fn=_mock_post)


def test_rag_offline_fallback_is_flagged_not_claimed(tmp_path: Path) -> None:
    res = promote_verified_pattern("T", "B", rag_url="http://127.0.0.1:19999", db_path=tmp_path / "r.sqlite")
    assert res["backend"] == "sqlite_fallback" and res["mule_rag_ok"] is False


def test_models_ini_from_manifest_and_router_argv_uses_cached_flags(tmp_path: Path) -> None:
    import shutil, sys
    from types import SimpleNamespace
    fake = tmp_path / "llama-server.exe"
    fake.write_bytes(b"binary-v1")
    runs = []

    def runner(argv, **kw):
        runs.append(argv)
        return SimpleNamespace(stdout="--models-preset PATH\n--models-max N\n--port N\n", stderr="")

    flags = introspect_llama_cli_flags(fake, cache_dir=tmp_path, runner=runner)
    assert "--models-max" in flags
    introspect_llama_cli_flags(fake, cache_dir=tmp_path, runner=runner)
    assert len(runs) == 1                                          # second call served from the SHA-256 cache
    fake.write_bytes(b"binary-v2")
    introspect_llama_cli_flags(fake, cache_dir=tmp_path, runner=runner)
    assert len(runs) == 2                                          # a changed binary re-introspects

    old = tmp_path / "old" / "llama-server.exe"
    old.parent.mkdir()
    old.write_bytes(b"old")
    introspect_llama_cli_flags(old, cache_dir=tmp_path, runner=lambda a, **k: SimpleNamespace(stdout="--port N\n", stderr=""))
    with pytest.raises(GpuLockError, match="no router mode"):
        router_argv(old, tmp_path / "m.ini", cache_dir=tmp_path)

    manifest = {"workers": {r: {"status": "FOUND", "gguf_path": f"C:/m/{r}.gguf", "port": p, "model": r, "args": "-ngl 99 -c 4096"}
                            for r, p in (("coder", 8080), ("eyes", 8081), ("brain", 8082))}}
    ini = generate_models_ini(workers=workers_from_manifest(manifest))
    assert "model = C:/m/coder.gguf" in ini and "ngl = 99" in ini and "c = 4096" in ini
    manifest["workers"]["eyes"]["status"] = "MISSING"
    with pytest.raises(GpuLockError, match="eyes"):
        workers_from_manifest(manifest)


def test_probe_three_states_and_unexpected_status() -> None:
    import http.server, threading
    code = {"v": 503}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(code["v"]); self.end_headers()
        def log_message(self, *a): pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/health"
    try:
        assert probe_worker_health(url) == WorkerHealth.WORKER_WARMING
        code["v"] = 200
        assert probe_worker_health(url) == WorkerHealth.WORKER_READY
        code["v"] = 500
        with pytest.raises(GpuLockError):
            probe_worker_health(url)
    finally:
        srv.shutdown()
    assert probe_worker_health(url) == WorkerHealth.WORKER_OFFLINE


def test_gpu_lock_free_hook_is_mandatory_and_exclusive() -> None:
    mgr = GPULockManager(free_fn=lambda: {"ok": False, "still_running": ["llama-server.exe"]})
    with pytest.raises(GpuLockError, match="free_all_vram"):
        mgr.transition(GPULockState.MC_CLIENT, vram_mb=0)
    mgr = GPULockManager(free_fn=lambda: {"ok": True})
    mgr.transition(GPULockState.CODER_8B)
    with pytest.raises(GpuLockError, match="reclaim"):
        mgr.transition(GPULockState.VISION_VLM)


def test_mcp_server_registers_pipeline_and_router_tools() -> None:
    import java_forge_mcp.mcp.server as srv
    assert callable(srv.forge_run_pipeline) and callable(srv.forge_router_plan)
    assert srv._run_pipeline.__module__.endswith("pipeline_fsm")
