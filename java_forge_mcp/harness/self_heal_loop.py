"""Autonomous closed-loop self-healing harness (max_retries=3) & repo registration (Phase 5).

Orchestrates:
  emit_java (:8080) -> CascadeTransaction -> geometric_oracle / gemma_auditor (:8081)
  -> gradle_runner (compileJava + runGameTestServer) -> rag_promoter (:8765 / SQLite)

On failure, queries `retrieve_verified_patterns`, routes a targeted patch request
to Qwen 2.5 Coder 14B (:8080), and retries up to `max_retries=3` before escalating.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from java_forge_mcp.cascade.gradle_runner import commit_with_gradle_gate
from java_forge_mcp.cascade.journal import CascadeTransaction
from java_forge_mcp.harness.java_emitter import emit_java_class
from java_forge_mcp.harness.rag_promoter import promote_verified_pattern, retrieve_verified_patterns
from java_forge_mcp.telemetry.subnetbus_core import ForgeBus


class EscalationError(RuntimeError):
    """Raised when self-healing exhausts `max_retries` and must escalate to a human/orchestrator."""

    def __init__(self, attempts: int, errors: List[str]):
        super().__init__(f"Self-heal exhausted {attempts} attempts; escalating: {errors[-1]}")
        self.attempts = attempts
        self.errors = errors


@dataclass
class HealResult:
    ok: bool
    attempts: int
    rel_path: str
    rag_backend: str = ""
    errors: List[str] = field(default_factory=list)


def forge_and_heal(
    repo_root: Path,
    rel_path: str,
    intent: str,
    *,
    max_retries: int = 3,
    run_gametest: bool = False,
    coder_post_fn: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    gradle_runner: Optional[Callable[..., Any]] = None,
    pre_commit_check: Optional[Callable[[Path], None]] = None,
    db_path: Optional[Path] = None,
) -> HealResult:
    """Run the closed-loop forge -> verify -> heal -> promote pipeline."""
    bus = ForgeBus(repo_root)
    errors: List[str] = []
    current_intent = intent

    for attempt in range(1, max_retries + 1):
        try:
            java_src = emit_java_class(
                current_intent,
                rel_path,
                bus,
                frame_id=f"heal-{attempt}",
                post_fn=coder_post_fn,
            )
            tx = CascadeTransaction(repo_root, [rel_path]).begin()
            tx.stage(rel_path, java_src)

            if pre_commit_check is not None:
                # Run geometric / Gemma pre-checks before Gradle
                def _combined_verify() -> None:
                    pre_commit_check(repo_root / rel_path)
                    commit_with_gradle_gate(tx, run_gametest=run_gametest, runner=gradle_runner)

                # Stage & verify via tx.commit
                tx.commit(verify_fn=lambda: pre_commit_check(repo_root / rel_path))
            else:
                commit_with_gradle_gate(tx, run_gametest=run_gametest, runner=gradle_runner)

            promo = promote_verified_pattern(
                title=f"Verified {Path(rel_path).name}",
                content=java_src,
                metadata={"rel_path": rel_path, "attempts": attempt},
                db_path=db_path,
            )
            return HealResult(
                ok=True,
                attempts=attempt,
                rel_path=rel_path,
                rag_backend=str(promo.get("backend", "")),
                errors=errors,
            )
        except Exception as exc:
            errors.append(f"attempt {attempt}: {exc}")
            hints = retrieve_verified_patterns(Path(rel_path).stem, limit=2, db_path=db_path)
            hint_text = "\n".join(h["content"][:300] for h in hints) if hints else ""
            current_intent = (
                f"{intent}\n\nPrevious attempt failed with:\n{exc}\n"
                + (f"\nVerified reference:\n{hint_text}" if hint_text else "")
            )

    raise EscalationError(max_retries, errors)


def register_target_repo(repo_root: Path) -> List[Path]:
    """Write `.mcp.json` and `.agy/mcp.json` in `repo_root` pointing to `java-forge-mcp`."""
    repo_root = Path(repo_root).resolve()
    if not repo_root.is_dir():
        raise FileNotFoundError(f"Target repo not found: {repo_root}")

    mcp_payload = {
        "mcpServers": {
            "java-forge": {
                "command": "java-forge-mcp",
                "args": [],
                "env": {
                    "JAVA_FORGE_TARGET": "minecraft_java_1_21_1",
                    "JAVA_FORGE_REPO": str(repo_root),
                    "MULE_RAG_URL": "http://127.0.0.1:8765",
                },
            }
        }
    }
    written: List[Path] = []
    for rel in (".mcp.json", ".agy/mcp.json"):
        dest = repo_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(mcp_payload, indent=2) + "\n", encoding="utf-8")
        written.append(dest)
    return written
