"""Headless Gradle runner (compileJava + runGameTestServer) inside CascadeTransaction.

Enforces:
- `before_run_client()` (`free_all_vram()`) before launching `runGameTestServer`.
- Automatic `.cascade_java/` rollback if `compileJava` or `runGameTestServer` fails.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from java_forge_mcp.cascade.journal import CascadeTransaction
from java_forge_mcp.telemetry.model_registry import before_run_client


class GradleError(RuntimeError):
    """Raised loudly when Gradle wrapper is missing or a Gradle task fails."""


def run_gradle_task(
    repo_root: Path,
    task: str,
    *,
    runner: Optional[Callable[..., Any]] = None,
    free_vram: bool = False,
    timeout: int = 600,
) -> Dict[str, Any]:
    """Run a Gradle task headlessly; optionally free all VRAM first."""
    if free_vram:
        before_run_client()

    gradlew = repo_root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if not gradlew.is_file():
        raise GradleError(f"Gradle wrapper not found: {gradlew}")

    run_fn = runner or subprocess.run
    proc = run_fn(
        [str(gradlew), task, "--no-daemon"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise GradleError(
            f"Gradle `{task}` failed (exit {proc.returncode}): {proc.stderr or proc.stdout}"
        )
    return {"ok": True, "task": task, "stdout": proc.stdout, "stderr": proc.stderr}


def commit_with_gradle_gate(
    tx: CascadeTransaction,
    *,
    run_gametest: bool = False,
    runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Commit staged files in `tx` and verify with compileJava (and optionally runGameTestServer).

    If either Gradle stage fails, `CascadeTransaction.commit()` automatically rolls back
    all modified/created files and logs `ROLLED_BACK` to `.cascade_java/journal.jsonl`.
    """
    results: Dict[str, Any] = {}

    def _verify() -> None:
        results["compileJava"] = run_gradle_task(
            tx.repo_root, "compileJava", runner=runner, free_vram=False
        )
        if run_gametest:
            results["runGameTestServer"] = run_gradle_task(
                tx.repo_root, "runGameTestServer", runner=runner, free_vram=True
            )

    tx.commit(verify_fn=_verify)
    return results
