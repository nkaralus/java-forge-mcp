"""Atomic `.cascade_java/` SHA-256 transaction journal & residual invariance.

Lifecycle:
  BEGIN -> SHA-256 backup in .cascade_java/<run_id>/ -> stage writes
        -> Verdict.still_valid(reg) (TOCTOU) -> atomic os.replace
        -> verify (residual == 0 outside target paths, optional Stage 1/2)
        -> COMMITTED | ROLLED_BACK

Logs structured JSONL audit records to `.cascade_java/journal.jsonl`.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from subnetbus import Registry, Verdict


class CascadeError(RuntimeError):
    """Raised loudly on TOCTOU invalidation, residual violation, or rollback."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree(root: Path, ignore_dirs: Set[str]) -> Dict[str, str]:
    """Hash all files under `root` (excluding `ignore_dirs`) for residual invariance."""
    snap: Dict[str, str] = {}
    if not root.exists():
        return snap
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ignore_dirs]
        for fn in filenames:
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            snap[rel] = sha256_file(p)
    return snap


@dataclass
class CascadeTransaction:
    """Atomic batch write transaction with SHA-256 backup, TOCTOU check, and rollback."""

    repo_root: Path
    target_paths: Iterable[str]
    verdict: Optional[Verdict] = None
    registry: Optional[Registry] = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    ignore_dirs: Set[str] = field(default_factory=lambda: {".cascade_java", ".git", "build", "run", ".gradle"})

    def __post_init__(self) -> None:
        self.repo_root = Path(self.repo_root).resolve()
        self.targets: Set[str] = {Path(p).as_posix().lstrip("./") for p in self.target_paths}
        self.cascade_dir = self.repo_root / ".cascade_java"
        self.run_dir = self.cascade_dir / self.run_id
        self.journal_path = self.cascade_dir / "journal.jsonl"
        self._staged: Dict[str, bytes] = {}
        self._backups: Dict[str, Optional[Path]] = {}
        self._before_hashes: Dict[str, str] = {}
        self.state: str = "INIT"

    def _log(self, event: str, detail: Optional[Dict[str, Any]] = None) -> None:
        self.cascade_dir.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "event": event,
            "state": self.state,
            "targets": sorted(self.targets),
            "detail": detail or {},
        }
        with self.journal_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def begin(self) -> "CascadeTransaction":
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._before_hashes = _snapshot_tree(self.repo_root, self.ignore_dirs)
        for rel in sorted(self.targets):
            abs_p = self.repo_root / rel
            if abs_p.is_file():
                bak = self.run_dir / "backup" / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(abs_p, bak)
                self._backups[rel] = bak
            else:
                self._backups[rel] = None
        self.state = "BEGIN"
        self._log("BEGIN", {"backed_up": [k for k, v in self._backups.items() if v is not None]})
        return self

    def stage(self, rel_path: str, content: "bytes | str") -> None:
        rel = Path(rel_path).as_posix().lstrip("./")
        if rel not in self.targets:
            raise CascadeError(f"Path {rel!r} is outside declared transaction targets")
        data = content.encode("utf-8") if isinstance(content, str) else content
        self._staged[rel] = data
        self._log("STAGE", {"path": rel, "sha256": sha256_bytes(data)})

    def commit(self, verify_fn: Optional[Callable[[], None]] = None) -> None:
        """Apply staged writes atomically, run verification, and roll back on any failure."""
        if self.state != "BEGIN":
            raise CascadeError(f"Cannot commit from state {self.state!r}")

        if self.verdict is not None and self.registry is not None:
            if not self.verdict.still_valid(self.registry):
                self.state = "ROLLED_BACK"
                self._log("TOCTOU_FAILED")
                raise CascadeError("TOCTOU: Verdict.still_valid(registry) returned False")

        try:
            for rel, data in self._staged.items():
                dest = self.repo_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp_file = self.run_dir / f"stage_{uuid.uuid4().hex[:8]}"
                tmp_file.write_bytes(data)
                os.replace(tmp_file, dest)

            # Enforce residual == 0 outside declared target paths
            after_hashes = _snapshot_tree(self.repo_root, self.ignore_dirs)
            changed_outside = [
                p for p in set(self._before_hashes) | set(after_hashes)
                if p not in self.targets and self._before_hashes.get(p) != after_hashes.get(p)
            ]
            if changed_outside:
                raise CascadeError(f"Residual invariance violated outside targets: {changed_outside}")

            if verify_fn is not None:
                verify_fn()

            self.state = "COMMITTED"
            self._log("COMMITTED", {"written": sorted(self._staged)})
        except Exception as exc:
            self.rollback(reason=str(exc))
            raise

    def rollback(self, reason: str = "") -> None:
        """Restore all backed-up files and remove newly created target files."""
        for rel, bak in self._backups.items():
            dest = self.repo_root / rel
            if bak is not None and bak.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, dest)
            elif bak is None and dest.exists():
                dest.unlink()
        self.state = "ROLLED_BACK"
        self._log("ROLLED_BACK", {"reason": reason})
