"""Tests for Phase 5: Mule RAG promoter, closed-loop self-healing, and repo registration."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from java_forge_mcp.harness.rag_promoter import (
    promote_verified_pattern,
    retrieve_verified_patterns,
)
from java_forge_mcp.harness.self_heal_loop import (
    EscalationError,
    forge_and_heal,
    register_target_repo,
)


def _setup_gradle_repo(tmp_path: Path) -> None:
    gradlew = tmp_path / ("gradlew.bat" if os.name == "nt" else "gradlew")
    gradlew.write_text("@echo off\n", encoding="utf-8")


def test_rag_promoter_sqlite_fallback_and_retrieve(tmp_path: Path) -> None:
    db = tmp_path / "rag.sqlite"
    res = promote_verified_pattern(
        title="HelmBlock NeoForge 1.21.1",
        content="ResourceLocation.fromNamespaceAndPath(\"forgeai\", \"helm\")",
        metadata={"tier": "corvette"},
        rag_url="http://127.0.0.1:19999",  # unreachable -> SQLite fallback
        db_path=db,
    )
    assert res["ok"] is True
    assert res["backend"] == "sqlite_fallback"

    hits = retrieve_verified_patterns("HelmBlock", db_path=db)
    assert len(hits) == 1
    assert "fromNamespaceAndPath" in hits[0]["content"]


def test_self_heal_recovers_on_attempt_2_from_resource_location_error(tmp_path: Path) -> None:
    _setup_gradle_repo(tmp_path)
    db = tmp_path / "rag.sqlite"
    calls = {"n": 0}

    def fake_coder(url, body):
        calls["n"] += 1
        if calls["n"] == 1:
            # Attempt 1: forbidden 1.20 ResourceLocation -> rejected by lint_neoforge_java
            return {"choices": [{"message": {"content": 'var id = new ResourceLocation("a", "b");'}}]}
        # Attempt 2: fixed 1.21.1 ResourceLocation
        return {
            "choices": [
                {"message": {"content": 'var id = ResourceLocation.fromNamespaceAndPath("a", "b");'}}
            ]
        }

    def ok_gradle(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout="BUILD SUCCESSFUL", stderr="")

    res = forge_and_heal(
        tmp_path,
        "src/main/java/com/axiom/forgeai/HelmBlock.java",
        "Create HelmBlock",
        max_retries=3,
        coder_post_fn=fake_coder,
        gradle_runner=ok_gradle,
        db_path=db,
    )
    assert res.ok is True
    assert res.attempts == 2
    assert len(res.errors) == 1
    assert "ResourceLocation" in res.errors[0]


def test_self_heal_escalates_after_max_retries(tmp_path: Path) -> None:
    _setup_gradle_repo(tmp_path)
    db = tmp_path / "rag.sqlite"

    def always_bad_coder(url, body):
        return {"choices": [{"message": {"content": "<think>oops</think>class Bad {}"}}]}

    with pytest.raises(EscalationError, match="exhausted 3 attempts"):
        forge_and_heal(
            tmp_path,
            "src/main/java/com/axiom/forgeai/Bad.java",
            "Create Bad",
            max_retries=3,
            coder_post_fn=always_bad_coder,
            db_path=db,
        )


def test_register_target_repo_writes_mcp_configs(tmp_path: Path) -> None:
    written = register_target_repo(tmp_path)
    assert len(written) == 2
    for p in written:
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data["mcpServers"]["java-forge"]["command"] == "java-forge-mcp"
