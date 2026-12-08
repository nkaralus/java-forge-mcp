"""Closed-loop 9-state Finite State Machine and Shadow Staging for java-forge-mcp (fail closed).

PLAN_DECOMPOSE -> PREFLIGHT_SYMBOL_CHECK -> EXECUTE_CODEGEN -> STATIC_AST_GATE -> COMPILE_AND_DATAGEN -> VISUAL_RENDER_GATE
-> GAMETEST_EXECUTION_GATE -> ATOMIC_COMMIT -> RAG_MEMORY_COMMIT, with ROLLBACK then DLQ_HALT on any failure.

Rules enforced here:
* Nothing is written to the target repo before ATOMIC_COMMIT: edits live in `.cascade_java/<run_id>/files/` with SHA-256 records.
* Every gate state (preflight, AST, compile, visual, gametest) FAILS if it has no handler. A gate can only be bypassed by naming it in
  `skip_gates`, and the bypass is written to the history as `skipped` (never silently passed).
* Paths obey the same write fence as ForgeBus (`WRITE_ALLOW` / `WRITE_DENY` from subnetbus_core): no traversal, no absolute paths.
* Residual invariance: the whole repo tree is hashed at the start; before and after promotion nothing outside the staged targets may differ.
* A failure after promotion restores the backups; a failed run is appended to `.cascade_java/dlq.jsonl`.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional

from java_forge_mcp.cascade.journal import _snapshot_tree
from java_forge_mcp.telemetry.subnetbus_core import WRITE_ALLOW, WRITE_DENY


class PipelineState(str, Enum):
    PLAN_DECOMPOSE = "PLAN_DECOMPOSE"
    PREFLIGHT_SYMBOL_CHECK = "PREFLIGHT_SYMBOL_CHECK"
    EXECUTE_CODEGEN = "EXECUTE_CODEGEN"
    STATIC_AST_GATE = "STATIC_AST_GATE"
    COMPILE_AND_DATAGEN = "COMPILE_AND_DATAGEN"
    VISUAL_RENDER_GATE = "VISUAL_RENDER_GATE"
    GAMETEST_EXECUTION_GATE = "GAMETEST_EXECUTION_GATE"
    ATOMIC_COMMIT = "ATOMIC_COMMIT"
    RAG_MEMORY_COMMIT = "RAG_MEMORY_COMMIT"
    ROLLBACK = "ROLLBACK"
    DLQ_HALT = "DLQ_HALT"


ORDERED_STATES: List[PipelineState] = [
    PipelineState.PLAN_DECOMPOSE,
    PipelineState.PREFLIGHT_SYMBOL_CHECK,
    PipelineState.EXECUTE_CODEGEN,
    PipelineState.STATIC_AST_GATE,
    PipelineState.COMPILE_AND_DATAGEN,
    PipelineState.VISUAL_RENDER_GATE,
    PipelineState.GAMETEST_EXECUTION_GATE,
    PipelineState.ATOMIC_COMMIT,
    PipelineState.RAG_MEMORY_COMMIT,
]

GATE_STATES = frozenset({
    PipelineState.PREFLIGHT_SYMBOL_CHECK,
    PipelineState.STATIC_AST_GATE,
    PipelineState.COMPILE_AND_DATAGEN,
    PipelineState.VISUAL_RENDER_GATE,
    PipelineState.GAMETEST_EXECUTION_GATE,
})

RESIDUAL_IGNORE = {".cascade_java", ".git", "build", "run", ".gradle", "run-gametest"}
OVERLAY_IGNORE = RESIDUAL_IGNORE | {"airship concept"}


class PipelineError(RuntimeError):
    """Raised loudly for an unconfigured gate, a fenced path, or a residual-invariance violation."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_write_path(rel_path: str) -> str:
    """Normalise and fence a repo-relative write path (ForgeBus write allow/deny lists, no traversal). Returns the posix path."""
    raw = rel_path.replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise PipelineError(f"absolute or empty path refused: {rel_path!r}")
    norm = PurePosixPath(raw).as_posix()
    if ".." in PurePosixPath(norm).parts:
        raise PipelineError(f"path traversal refused: {rel_path!r}")
    if any(fnmatch.fnmatch(norm, pat) for pat in WRITE_DENY):
        raise PipelineError(f"path is write-denied: {norm!r}")
    if not any(fnmatch.fnmatch(norm, pat) for pat in WRITE_ALLOW):
        raise PipelineError(f"path is outside the write allow-list {list(WRITE_ALLOW)}: {norm!r}")
    return norm


@dataclass
class StagedFileRecord:
    rel_path: str
    staged_sha256: str
    baseline_sha256: Optional[str] = None
    existed_before: bool = False


@dataclass
class PipelineRecord:
    run_id: str
    target_repo: str
    current_state: str = PipelineState.PLAN_DECOMPOSE.value
    history: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    committed: bool = False
    rolled_back: bool = False


class ShadowStage:
    """Stages edits in .cascade_java/<run_id>/ with SHA-256 verification and atomic promotion."""

    def __init__(self, target_repo: Path, run_id: str) -> None:
        self.target_repo = Path(target_repo)
        self.run_id = run_id
        self.stage_dir = self.target_repo / ".cascade_java" / run_id
        self.files_dir = self.stage_dir / "files"
        self.backup_dir = self.stage_dir / "backup"
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.records: Dict[str, StagedFileRecord] = {}
        self.untouched_baselines: Dict[str, str] = {}
        self.promoted: List[str] = []   # rollback only touches files this stage actually promoted

    def snapshot_untouched(self, rel_paths: List[str]) -> None:
        """Record baseline SHA-256 for files that must remain untouched. A named file that does not exist is an error."""
        for rel in rel_paths:
            p = self.target_repo / rel
            if not p.is_file():
                raise PipelineError(f"untouched file does not exist: {rel}")
            self.untouched_baselines[rel.replace("\\", "/")] = sha256_file(p)

    def stage_write(self, rel_path: str, content: str) -> StagedFileRecord:
        """Write content to the shadow stage only, never directly to the target repo."""
        norm_rel = check_write_path(rel_path)
        staged_path = self.files_dir / norm_rel
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        staged_path.write_bytes(data)

        target_path = self.target_repo / norm_rel
        existed = target_path.is_file()
        rec = StagedFileRecord(
            rel_path=norm_rel,
            staged_sha256=sha256_bytes(data),
            baseline_sha256=sha256_file(target_path) if existed else None,
            existed_before=existed,
        )
        self.records[norm_rel] = rec
        return rec

    def verify_staged_checksums(self) -> None:
        for rel, rec in self.records.items():
            p = self.files_dir / rel
            if not p.is_file() or sha256_file(p) != rec.staged_sha256:
                raise PipelineError(f"staged checksum mismatch for {rel}")

    def verify_untouched_zero_diff(self) -> List[str]:
        """Return untouched files whose SHA-256 drifted from baseline."""
        drifted: List[str] = []
        for rel, expected_sha in self.untouched_baselines.items():
            p = self.target_repo / rel
            if not p.is_file() or sha256_file(p) != expected_sha:
                drifted.append(rel)
        return drifted

    def promote(self) -> List[str]:
        """Back up originals, then copy staged files into the target repo. Checksums are verified first and after."""
        drifted = self.verify_untouched_zero_diff()
        if drifted:
            raise PipelineError(f"untouched files drifted before promotion: {drifted}")
        self.verify_staged_checksums()
        for rel, rec in self.records.items():
            dst = self.target_repo / rel
            if dst.is_file() and sha256_file(dst) != rec.baseline_sha256:
                raise PipelineError(f"{rel} changed in the repo since it was staged (baseline drift)")

        promoted: List[str] = []
        for rel, rec in self.records.items():
            src = self.files_dir / rel
            dst = self.target_repo / rel
            if dst.is_file():
                bak = self.backup_dir / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            self.promoted.append(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".forge_tmp")
            shutil.copy2(src, tmp)
            tmp.replace(dst)
            if sha256_file(dst) != rec.staged_sha256:
                raise PipelineError(f"post-promotion checksum mismatch for {rel}")
            promoted.append(rel)
        return promoted

    def rollback(self) -> List[str]:
        """Restore backed-up files and remove newly created files; verify restored hashes."""
        reverted: List[str] = []
        for rel, rec in self.records.items():
            if rel not in self.promoted:
                continue
            dst = self.target_repo / rel
            bak = self.backup_dir / rel
            if rec.existed_before and bak.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, dst)
                if rec.baseline_sha256 and sha256_file(dst) != rec.baseline_sha256:
                    raise PipelineError(f"rollback hash mismatch for {rel}")
                reverted.append(rel)
            elif not rec.existed_before and dst.is_file():
                dst.unlink()
                reverted.append(rel)
        return reverted


Handler = Callable[["PipelineFSM"], Dict[str, Any]]


class PipelineFSM:
    """Deterministic 9-state closed-loop orchestrator with ROLLBACK and DLQ_HALT."""

    def __init__(self, target_repo: Path, run_id: Optional[str] = None, skip_gates: Optional[Iterable[str]] = None) -> None:
        self.target_repo = Path(target_repo)
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        self.stage = ShadowStage(self.target_repo, self.run_id)
        self.state_file = self.stage.stage_dir / "pipeline_state.json"
        self.dlq_file = self.target_repo / ".cascade_java" / "dlq.jsonl"
        self.skip_gates = {PipelineState(s) for s in (skip_gates or [])}
        bad = self.skip_gates - GATE_STATES
        if bad:
            raise PipelineError(f"only gate states can be skipped, got {sorted(s.value for s in bad)}")
        self.record = PipelineRecord(run_id=self.run_id, target_repo=str(self.target_repo))
        self.overlay: Optional[Path] = None
        self._tree_before: Dict[str, str] = {}
        self._save()

    def _save(self) -> None:
        payload = {
            "run_id": self.record.run_id,
            "target_repo": self.record.target_repo,
            "current_state": self.record.current_state,
            "history": self.record.history,
            "skipped_gates": sorted(s.value for s in self.skip_gates),
            "staged_files": {k: asdict(v) for k, v in self.stage.records.items()},
            "untouched_baselines": self.stage.untouched_baselines,
            "error": self.record.error,
            "committed": self.record.committed,
            "rolled_back": self.record.rolled_back,
        }
        tmp = self.state_file.with_name(self.state_file.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def make_overlay(self) -> Path:
        """Scratch copy of the repo with the staged files applied: compile and GameTest run here, never in the real tree."""
        if self.overlay is not None:
            return self.overlay
        dst = self.stage.stage_dir / "overlay"
        shutil.copytree(self.target_repo, dst, ignore=shutil.ignore_patterns(*OVERLAY_IGNORE))
        for rel in self.stage.records:
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.stage.files_dir / rel, out)
        self.overlay = dst
        return dst

    def _residual_outside_targets(self) -> List[str]:
        after = _snapshot_tree(self.target_repo, RESIDUAL_IGNORE)
        return sorted(
            p for p in set(self._tree_before) | set(after)
            if p not in self.stage.records and self._tree_before.get(p) != after.get(p)
        )

    def _fail(self, state: PipelineState, t0: float, exc: Exception) -> Dict[str, Any]:
        self.record.error = f"{state.value}: {exc}"
        self.record.history.append({"state": state.value, "status": "failed", "duration_s": round(time.time() - t0, 4), "error": str(exc)})
        self.record.current_state = PipelineState.ROLLBACK.value
        self._save()
        rollback_error: Optional[str] = None
        reverted: List[str] = []
        try:
            reverted = self.stage.rollback()
            leftover = self._residual_outside_targets() if self._tree_before else []
            if leftover:
                rollback_error = f"residual differs outside targets after rollback: {leftover}"
        except Exception as rb_exc:  # noqa: BLE001 - reported loudly in the record and the DLQ entry
            rollback_error = f"rollback failed: {rb_exc}"
        self.record.rolled_back = rollback_error is None
        self.record.committed = False
        self.record.history.append({"state": PipelineState.ROLLBACK.value, "status": "passed" if rollback_error is None else "failed",
                                    "reverted": reverted, "error": rollback_error})
        self.record.current_state = PipelineState.DLQ_HALT.value
        self._save()
        self.dlq_file.parent.mkdir(parents=True, exist_ok=True)
        with self.dlq_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"run_id": self.run_id, "failed_state": state.value, "error": str(exc),
                                "rollback_error": rollback_error, "reverted": reverted}) + "\n")
        return {"ok": False, "run_id": self.run_id, "state": self.record.current_state, "failed_state": state.value,
                "error": self.record.error, "rollback_error": rollback_error, "state_file": str(self.state_file)}

    def run(self, handlers: Optional[Dict[PipelineState, Handler]] = None) -> Dict[str, Any]:
        handlers = handlers or {}
        self._tree_before = _snapshot_tree(self.target_repo, RESIDUAL_IGNORE)
        for state in ORDERED_STATES:
            self.record.current_state = state.value
            self._save()
            t0 = time.time()
            try:
                fn = handlers.get(state)
                if state in GATE_STATES and fn is None and state not in self.skip_gates:
                    raise PipelineError(f"gate {state.value} has no handler and was not explicitly skipped (fail closed)")
                if state in self.skip_gates:
                    self.record.history.append({"state": state.value, "status": "skipped", "reason": "explicit skip_gates"})
                    self._save()
                    continue
                result = fn(self) if fn is not None else {"status": "ok", "noop": True}
                if state == PipelineState.ATOMIC_COMMIT:
                    self.stage.verify_staged_checksums()
                    pre = self._residual_outside_targets()
                    if pre:
                        raise PipelineError(f"residual differs outside targets before promotion: {pre}")
                    promoted = self.stage.promote()
                    self.record.committed = True
                    post = self._residual_outside_targets()
                    if post:
                        raise PipelineError(f"residual differs outside targets after promotion: {post}")
                    result = {**result, "promoted": promoted}
                self.record.history.append({"state": state.value, "status": "passed", "duration_s": round(time.time() - t0, 4), "result": result})
                self._save()
            except Exception as exc:  # noqa: BLE001 - every failure rolls back, is recorded and DLQ'd
                return self._fail(state, t0, exc)

        return {"ok": True, "run_id": self.run_id, "state": self.record.current_state, "committed": self.record.committed,
                "skipped_gates": sorted(s.value for s in self.skip_gates), "state_file": str(self.state_file)}


# ----------------------------------------------------------------------------- default gate handlers
_SHIP_FILE = re.compile(r"(ship|hull|assembl|dock|landing)", re.IGNORECASE)
_VISUAL_PATH = re.compile(r"(^|/)(assets/.+/(textures|models|blockstates)/|.*\.(png|geo\.json|bbmodel))")


def default_handlers(
    staged_writes: Dict[str, str],
    *,
    run_datagen: bool = False,
    gradle_runner: Optional[Callable[..., Any]] = None,
    gpu_lock: Optional[Any] = None,
    visual_gate: Optional[Handler] = None,
    rag_post_fn: Optional[Callable[[str, Dict[str, Any]], int]] = None,
    rag_db_path: Optional[Path] = None,
) -> Dict[PipelineState, Handler]:
    """Real gates. Imports are local so importing the FSM never pulls in GPU/model code."""
    from java_forge_mcp.cascade.gradle_runner import run_gradle_task
    from java_forge_mcp.cascade.structure_guards import validate_structure_code
    from java_forge_mcp.cascade.symbol_atlas import assert_preflight_clean, build_symbol_atlas
    from java_forge_mcp.harness.rag_promoter import promote_verified_pattern

    def plan(f: PipelineFSM) -> Dict[str, Any]:
        if not staged_writes:
            raise PipelineError("empty plan: no files to write")
        return {"files": sorted(check_write_path(p) for p in staged_writes)}

    def preflight(f: PipelineFSM) -> Dict[str, Any]:
        atlas = build_symbol_atlas(
            air_ship_java_dir=f.target_repo / "src",
            output_path=f.stage.stage_dir / "symbol_atlas.json",
        )
        assert_preflight_clean({check_write_path(p): c for p, c in staged_writes.items()}, atlas=atlas)
        return {"atlas_symbols": len(atlas["symbols"]), "routes": atlas["routes"]}

    def codegen(f: PipelineFSM) -> Dict[str, Any]:
        for rel, content in staged_writes.items():
            f.stage.stage_write(rel, content)
        return {"staged": sorted(f.stage.records)}

    def static_ast(f: PipelineFSM) -> Dict[str, Any]:
        f.stage.verify_staged_checksums()
        shadow = {rel: (f.stage.files_dir / rel).read_text(encoding="utf-8") for rel in f.stage.records}
        assert_preflight_clean(shadow)
        problems: List[str] = []
        for rel, text in shadow.items():
            if rel.endswith(".java") and _SHIP_FILE.search(Path(rel).name):
                res = validate_structure_code(text)
                problems += [f"{rel}: {m}" for m in res.missing_laws]
        if problems:
            raise PipelineError("structure laws violated: " + "; ".join(problems))
        return {"files_checked": len(shadow)}

    def compile_and_datagen(f: PipelineFSM) -> Dict[str, Any]:
        overlay = f.make_overlay()
        out = {"compileJava": run_gradle_task(overlay, "compileJava", runner=gradle_runner)["ok"]}
        if run_datagen:
            out["runData"] = run_gradle_task(overlay, "runData", runner=gradle_runner, free_vram=True)["ok"]
        return out

    def visual(f: PipelineFSM) -> Dict[str, Any]:
        if any(_VISUAL_PATH.search(p) for p in f.stage.records):
            if visual_gate is None:
                raise PipelineError("visual assets were staged but no visual gate is configured (use skip_gates to bypass explicitly)")
            return visual_gate(f)
        return {"status": "not_applicable", "reason": "no texture/model/blockstate files staged"}

    def gametest(f: PipelineFSM) -> Dict[str, Any]:
        from java_forge_mcp.telemetry.model_registry import VramLease, free_all_vram, load_manifest
        from java_forge_mcp.telemetry.router_gpu_lock import GPULockManager, GPULockState
        lock = gpu_lock or GPULockManager(
            free_fn=free_all_vram,
            reclaim_fn=lambda: VramLease().reclaim_brain(load_manifest()),
        )
        overlay = f.make_overlay()
        lock.transition(GPULockState.MC_CLIENT)          # free_all_vram() then nvidia-smi < 800 MB, else raises
        try:
            res = run_gradle_task(overlay, "runGameTestServer", runner=gradle_runner, free_vram=False)
        finally:
            brain = lock.reclaim_resident_brain()         # always give Cora's :8082 brain back
        return {"runGameTestServer": res["ok"], "brain": brain}

    def rag_commit(f: PipelineFSM) -> Dict[str, Any]:
        promo = promote_verified_pattern(
            title=f"Pipeline {f.run_id}",
            content="Files promoted by forge_run_pipeline:\n" + "\n".join(sorted(f.stage.records)),
            metadata={"run_id": f.run_id, "skipped_gates": sorted(s.value for s in f.skip_gates)},
            post_fn=rag_post_fn,
            db_path=rag_db_path,
        )
        # The code is already committed and verified: an offline RAG is reported, not rolled back over.
        return {"backend": promo.get("backend"), "mule_rag_ok": promo.get("backend") == "mule_rag"}

    return {
        PipelineState.PLAN_DECOMPOSE: plan,
        PipelineState.PREFLIGHT_SYMBOL_CHECK: preflight,
        PipelineState.EXECUTE_CODEGEN: codegen,
        PipelineState.STATIC_AST_GATE: static_ast,
        PipelineState.COMPILE_AND_DATAGEN: compile_and_datagen,
        PipelineState.VISUAL_RENDER_GATE: visual,
        PipelineState.GAMETEST_EXECUTION_GATE: gametest,
        PipelineState.RAG_MEMORY_COMMIT: rag_commit,
    }


def forge_run_pipeline(
    target_repo: str,
    staged_writes: Optional[Dict[str, str]] = None,
    untouched_files: Optional[List[str]] = None,
    run_id: Optional[str] = None,
    skip_gates: Optional[List[str]] = None,
    run_datagen: bool = False,
    *,
    gradle_runner: Optional[Callable[..., Any]] = None,
    gpu_lock: Optional[Any] = None,
    visual_gate: Optional[Handler] = None,
    rag_post_fn: Optional[Callable[[str, Dict[str, Any]], int]] = None,
    rag_db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run the 9-state closed-loop pipeline on target_repo with shadow staging. Gates fail closed unless named in skip_gates."""
    writes = staged_writes or {}
    fsm = PipelineFSM(Path(target_repo), run_id=run_id, skip_gates=skip_gates)
    if untouched_files:
        fsm.stage.snapshot_untouched(untouched_files)
    return fsm.run(handlers=default_handlers(
        writes, run_datagen=run_datagen, gradle_runner=gradle_runner, gpu_lock=gpu_lock,
        visual_gate=visual_gate, rag_post_fn=rag_post_fn, rag_db_path=rag_db_path,
    ))
