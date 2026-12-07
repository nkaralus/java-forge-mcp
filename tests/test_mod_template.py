"""Verification tests for Phase 4 mod_template/ and grimoire/java_snippets/."""
from __future__ import annotations

import json
from pathlib import Path

from java_forge_mcp.harness.java_emitter import lint_datapack_path, lint_neoforge_java

ROOT = Path(__file__).resolve().parent.parent
MOD_TEMPLATE = ROOT / "mod_template"


def test_mod_template_gradle_and_toml_exist() -> None:
    for rel in (
        "build.gradle",
        "gradle.properties",
        "settings.gradle",
        "src/main/resources/META-INF/neoforge.mods.toml",
    ):
        assert (MOD_TEMPLATE / rel).is_file(), f"Missing {rel}"
    props = (MOD_TEMPLATE / "gradle.properties").read_text(encoding="utf-8")
    assert "minecraft_version=1.21.1" in props


def test_mod_template_java_files_pass_neoforge_lint() -> None:
    java_files = list((MOD_TEMPLATE / "src/main/java").rglob("*.java"))
    assert len(java_files) >= 6
    for jf in java_files:
        src = jf.read_text(encoding="utf-8")
        lint_neoforge_java(src)


def test_telemetry_bridge_uses_virtual_threads_and_8082() -> None:
    tb = (MOD_TEMPLATE / "src/main/java/com/axiom/forgeai/telemetry/TelemetryBridge.java").read_text(
        encoding="utf-8"
    )
    assert "newVirtualThreadPerTaskExecutor" in tb
    assert "127.0.0.1:8082" in tb
    assert "server.execute" in tb
    assert "crash_telemetry.jsonl" in tb


def test_ssvdag_tiers_and_singular_datapack_json() -> None:
    dag = (MOD_TEMPLATE / "src/main/java/com/axiom/forgeai/airship/AirshipVoxelDAG.java").read_text(
        encoding="utf-8"
    )
    for tier in ("4500", "485", "1606", "3724"):
        assert tier in dag

    data_jsons = list((MOD_TEMPLATE / "src/main/resources/data").rglob("*.json"))
    assert len(data_jsons) == 3
    for dj in data_jsons:
        rel = dj.relative_to(MOD_TEMPLATE).as_posix()
        lint_datapack_path(rel)
        json.loads(dj.read_text(encoding="utf-8"))


def test_java_snippet_template_exists_and_lints() -> None:
    tpl = ROOT / "java_forge_mcp/grimoire/java_snippets/telemetry_bridge.java.tpl"
    assert tpl.is_file()
    rendered = tpl.read_text(encoding="utf-8").replace("{{CLASS_NAME}}", "CrewBrainHook")
    lint_neoforge_java(rendered)
