"""Closed-loop 9-state Finite State Machine and Shadow Staging for java-forge-mcp."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
    staged_files: Dict[str, StagedFileRecord] = field(default_factory=dict)
    untouched_baselines: Dict[str, str] = field(default_factory=dict)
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

    def snapshot_untouched(self, rel_paths: List[str]) -> None:
        """Record baseline SHA-256 for files that must remain untouched."""
        for rel in rel_paths:
            p = self.target_repo / rel
            if p.exists() and p.is_file():
                self.untouched_baselines[rel] = sha256_file(p)

    def stage_write(self, rel_path: str, content: str) -> StagedFileRecord:
        """Write content to the shadow stage only, never directly to target_repo/src/."""
        norm_rel = rel_path.replace("\\", "/").lstrip("/")
        staged_path = self.files_dir / norm_rel
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        staged_path.write_bytes(data)

        target_path = self.target_repo / norm_rel
        existed = target_path.exists() and target_path.is_file()
        baseline_sha = sha256_file(target_path) if existed else None

        rec = StagedFileRecord(
            rel_path=norm_rel,
            staged_sha256=sha256_bytes(data),
            baseline_sha256=baseline_sha,
            existed_before=existed,
        )
        self.records[norm_rel] = rec
        return rec

    def verify_untouched_zero_diff(self) -> List[str]:
        """Return list of untouched files whose SHA-256 drifted from baseline."""
        drifted: List[str] = []
        for rel, expected_sha in self.untouched_baselines.items():
            p = self.target_repo / rel
            if not p.exists() or sha256_file(p) != expected_sha:
                drifted.append(rel)
        return drifted

    def promote(self) -> List[str]:
        """Atomically promote staged files to target_repo after backing up originals."""
        drifted = self.verify_untouched_zero_diff()
        if drifted:
            raise RuntimeError(f"Untouched files drifted before promotion: {drifted}")

        promoted: List[str] = []
        for norm_rel, rec in self.records.items():
            src = self.files_dir / norm_rel
            dst = self.target_repo / norm_rel
            if sha256_file(src) != rec.staged_sha256:
                raise RuntimeError(f"Staged checksum mismatch for {norm_rel}")
            if dst.exists() and dst.is_file():
                bak = self.backup_dir / norm_rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            promoted.append(norm_rel)
        return promoted

    def rollback(self) -> List[str]:
        """Restore backed-up files and remove newly created files."""
        reverted: List[str] = []
        for norm_rel, rec in self.records.items():
            dst = self.target_repo / norm_rel
            bak = self.backup_dir / norm_rel
            if rec.existed_before and bak.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, dst)
                reverted.append(norm_rel)
            elif not rec.existed_before and dst.exists():
                dst.unlink()
                reverted.append(norm_rel)
        return reverted


class PipelineFSM:
    """Deterministic 9-state closed-loop orchestrator with ROLLBACK and DLQ_HALT."""

    def __init__(self, target_repo: Path, run_id: Optional[str] = None) -> None:
        self.target_repo = Path(target_repo)
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        self.stage = ShadowStage(self.target_repo, self.run_id)
        self.state_file = self.stage.stage_dir / "pipeline_state.json"
        self.record = PipelineRecord(
            run_id=self.run_id,
            target_repo=str(self.target_repo),
        )
        self._save()

    def _save(self) -> None:
        payload = {
            "run_id": self.record.run_id,
            "target_repo": self.record.target_repo,
            "current_state": self.record.current_state,
            "history": self.record.history,
            "staged_files": {k: asdict(v) for k, v in self.stage.records.items()},
            "untouched_baselines": self.stage.untouched_baselines,
            "error": self.record.error,
            "committed": self.record.committed,
            "rolled_back": self.record.rolled_back,
        }
        self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def run(
        self,
        handlers: Optional[Dict[PipelineState, Callable[["PipelineFSM"], Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        handlers = handlers or {}
        for state in ORDERED_STATES:
            self.record.current_state = state.value
            self._save()
            t0 = time.time()
            try:
                fn = handlers.get(state)
                result = fn(self) if fn is not None else {"status": "ok", "skipped": True}
                if state == PipelineState.ATOMIC_COMMIT and not self.record.committed:
                    promoted = self.stage.promote()
                    self.record.committed = True
                    result = {**result, "promoted": promoted}
                self.record.history.append(
                    {
                        "state": state.value,
                        "status": "passed",
                        "duration_s": round(time.time() - t0, 4),
                        "result": result,
                    }
                )
                self._save()
            except Exception as exc:
                self.record.error = f"{state.value}: {exc}"
                self.record.history.append(
                    {
                        "state": state.value,
                        "status": "failed",
                        "duration_s": round(time.time() - t0, 4),
                        "error": str(exc),
                    }
                )
                self.record.current_state = PipelineState.ROLLBACK.value
                self._save()
                reverted = self.stage.rollback()
                self.record.rolled_back = True
                self.record.history.append(
                    {
                        "state": PipelineState.ROLLBACK.value,
                        "status": "passed",
                        "reverted": reverted,
                    }
                )
                self.record.current_state = PipelineState.DLQ_HALT.value
                self._save()
                return {
                    "ok": False,
                    "run_id": self.run_id,
                    "state": self.record.current_state,
                    "error": self.record.error,
                    "state_file": str(self.state_file),
                }

        return {
            "ok": True,
            "run_id": self.run_id,
            "state": self.record.current_state,
            "committed": self.record.committed,
            "state_file": str(self.state_file),
        }


def forge_run_pipeline(
    target_repo: str,
    staged_writes: Optional[Dict[str, str]] = None,
    untouched_files: Optional[List[str]] = None,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run the 9-state closed-loop pipeline on target_repo with shadow staging."""
    fsm = PipelineFSM(Path(target_repo), run_id=run_id)
    if untouched_files:
        fsm.stage.snapshot_untouched(untouched_files)

    def _codegen(f: PipelineFSM) -> Dict[str, Any]:
        written: List[str] = []
        for rel, content in (staged_writes or {}).items():
            f.stage.stage_write(rel, content)
            written.append(rel)
        return {"staged": written}

    return fsm.run(handlers={PipelineState.EXECUTE_CODEGEN: _codegen})
