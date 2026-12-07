"""engine-telemetry-bus (subnetbus) + mule-protocol wiring (Phase 1).

One fail-closed pipeline for every model-originated task:
  raw model text -> MuleValidator (shape, slots, op allow-list, task must equal what the harness expected)
                 -> GI_1 (target/ref exist) -> GI_2 (stay in 10.2.1.0/24, no traversal) -> GI_3 (PathGuard + write fence + bounds)
Raw model text never reaches a gate: only the validated block does. Gates are re-checked via `Verdict.still_valid` before commit.

Limitation: subnetbus AABB is 2-D (x, y, w, h). Bounds here are a plan-view footprint; 3-D clearance is Phase 4.
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from mule import MuleValidator
from mule.prompt import build_messages
from subnetbus import AABB, Action, PathGuard, Registry, Verdict, check_all, lexical_segments
from subnetbus.errors import BusError

FORGE_SUBNET = "10.2.1.0/24"
OPS = frozenset({"emit_java", "emit_resource_json", "emit_texture", "compile_blueprint", "audit_wireframe", "audit_texture",
                 "write_file", "rollback"})
STANDARD_EXCLUDES = ("untyped_variables", "relative_paths_up_tree", "cross_subnet_queries", "freeform_code_blocks",
                     "synthetic_transactions")

# Write fence (mirrors air-ship-java/.agy/mcp.json). Reads are not fenced here; the PathGuard still confines them to the root.
WRITE_ALLOW = ("src/**", "docs/**", "build.gradle", "settings.gradle", "gradle.properties", "README.md")
WRITE_DENY = ("build/**", "run/**", ".gradle/**", ".cascade_java/**", "gradle/wrapper/**", "gradlew", "gradlew.bat", "*.jar", ".git/**")
FENCED_OPS = frozenset({"write", "create", "overwrite", "chmod", "delete", "rmdir", "move"})

WORKERS = {"%Coder": "worker", "%Eyes": "worker", "%Brain": "worker", "%Image": "worker"}


class GateRejected(Exception):
    def __init__(self, gate: str, code: str, detail: str = ""):
        super().__init__(f"{gate} {code}: {detail}")
        self.gate, self.code, self.detail = gate, code, detail


class TaskRejected(Exception):
    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _match(rel: str, pats: Iterable[str]) -> bool:
    for p in pats:
        if p.endswith("/**"):
            if rel == p[:-3] or rel.startswith(p[:-2]):
                return True
        elif p.startswith("*."):                       # extension pattern: any depth
            if fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], p):
                return True
        elif fnmatch.fnmatchcase(rel, p):
            return True
    return False


def fence_check(rel: str, op: str) -> None:
    """Deny-first write fence. Raises GateRejected('GI_3', ...)."""
    if op not in FENCED_OPS:
        return
    norm = "/".join(lexical_segments(rel))          # raises PathError on traversal / absolute / reserved names
    if _match(norm, WRITE_DENY):
        raise GateRejected("GI_3", "FENCE_DENY", norm)
    if not _match(norm, WRITE_ALLOW):
        raise GateRejected("GI_3", "FENCE_NOT_ALLOWED", norm)


def build_registry(repo_root: Optional[Path] = None) -> Registry:
    """The forge subnet with the four workers (and optionally the mod repo) allocated above the reserved .1-.9 range."""
    reg = Registry()
    reg.add_subnet(FORGE_SUBNET, label="java-forge")
    for name, kind in WORKERS.items():
        reg.allocate(name, FORGE_SUBNET, kind=kind, solid=False)
    if repo_root is not None:
        reg.allocate("%Repo", FORGE_SUBNET, kind="repo", solid=False)
    return reg


class ForgeBus:
    """Registry + PathGuard + Mule validator for one mod repository."""

    def __init__(self, repo_root: "str | os.PathLike", *, mountpoints: Optional[Iterable[str]] = None,
                 allowed_ops: Iterable[str] = OPS):
        self.root = Path(repo_root)
        self.registry = build_registry(self.root)
        self.guard = PathGuard(self.root, mountpoints=mountpoints)
        self.validator = MuleValidator(allowed_ops=set(allowed_ops), require_standard_exclusions=True)

    def expected(self, frame_id: str, op: str, target: str = "%Repo") -> Dict[str, str]:
        """The task the HARNESS asked for. A model reply must equal this on subnet/op/target/ref."""
        node = self.registry.get(target)
        if node is None:
            raise GateRejected("GI_1", "UNKNOWN_TARGET", target)
        return {"frame_id": frame_id, "subnet": FORGE_SUBNET, "op": op, "target": target, "ref": node.ip}

    def messages(self, intent: str, worker: str, frame_id: str, op: str, target: str = "%Repo") -> List[Dict[str, str]]:
        """Chat messages for a worker. Gemma (:8081, '%Eyes') has no system role, so fold_system=True there."""
        exp = self.expected(frame_id, op, target)
        return build_messages(intent, fold_system=(worker == "%Eyes"), **exp)

    def validate_reply(self, raw: str, expect: Mapping[str, str]) -> Dict[str, Any]:
        ok, block, errs = self.validator.validate_raw(raw, expect=dict(expect))
        if not ok:
            raise TaskRejected(errs)
        return block

    def gate(self, block: Mapping[str, Any], paths: Sequence[str] = (), fs_op: Optional[str] = None,
             bounds: Optional[AABB] = None, refs: Sequence[str] = ()) -> Verdict:
        """GI_1..GI_3 on a VALIDATED block. Returns the passing Verdict; raises GateRejected on the first failure."""
        if block.get("subnet") != FORGE_SUBNET:
            raise GateRejected("GI_2", "WRONG_SUBNET", str(block.get("subnet")))
        action = Action(refs=tuple(refs), paths=tuple(paths), fs_op=fs_op, proposed_bounds=bounds)
        try:
            for p in paths:
                fence_check(p, fs_op or "")
            verdict = check_all(self.registry, block, action, fs_guard=self.guard)
        except BusError as e:
            raise GateRejected("GI_3", e.code, e.detail) from None
        if not verdict.ok:
            f = verdict.failed
            raise GateRejected(f.gate, f.code, f.detail)
        return verdict

    def commit_still_valid(self, verdict: Verdict) -> bool:
        """TOCTOU: call immediately before the write. False means the registry changed since the gates passed."""
        return verdict.still_valid(self.registry)

    def admit(self, raw: str, expect: Mapping[str, str], paths: Sequence[str] = (), fs_op: Optional[str] = None,
              bounds: Optional[AABB] = None) -> Verdict:
        """The whole pipeline: Mule validation, then the three gates."""
        return self.gate(self.validate_reply(raw, expect), paths, fs_op, bounds)
