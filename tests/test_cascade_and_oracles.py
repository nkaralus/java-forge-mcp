"""Negative-first tests for Phase 3: cascade journal, geometric oracles, java_emitter, gradle_runner."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from java_forge_mcp.cascade.geometric_oracle import (
    GeometricOracleError,
    SwingTwistJoint,
    assert_bilateral_symmetry,
    assert_gwn_watertight,
    assert_load_path_connected,
)
from java_forge_mcp.cascade.gradle_runner import GradleError, commit_with_gradle_gate
from java_forge_mcp.cascade.journal import CascadeError, CascadeTransaction
from java_forge_mcp.harness.java_emitter import (
    EmitterError,
    emit_java_class,
    lint_datapack_path,
    lint_neoforge_java,
)
from java_forge_mcp.telemetry.subnetbus_core import ForgeBus


def _unit_cube() -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    verts = [
        (-1.0, -1.0, -1.0),
        (1.0, -1.0, -1.0),
        (1.0, 1.0, -1.0),
        (-1.0, 1.0, -1.0),
        (-1.0, -1.0, 1.0),
        (1.0, -1.0, 1.0),
        (1.0, 1.0, 1.0),
        (-1.0, 1.0, 1.0),
    ]
    # Outward-facing CCW triangles
    faces = [
        (0, 2, 1), (0, 3, 2),  # -Z
        (4, 5, 6), (4, 6, 7),  # +Z
        (0, 1, 5), (0, 5, 4),  # -Y
        (2, 3, 7), (2, 7, 6),  # +Y
        (0, 4, 7), (0, 7, 3),  # -X
        (1, 2, 6), (1, 6, 5),  # +X
    ]
    return verts, faces


# --------------------------------------------------------------------------- 1. GWN
def test_gwn_watertight_passes_and_flipped_normal_rejected() -> None:
    verts, faces = _unit_cube()
    assert_gwn_watertight(verts, faces, inside_points=[(0.0, 0.0, 0.0)], outside_points=[(3.0, 0.0, 0.0)])

    # Flip one face normal -> w_S(0) != 1.0
    flipped = list(faces)
    a, b, c = flipped[0]
    flipped[0] = (a, c, b)
    with pytest.raises(GeometricOracleError, match="GWN inside check failed"):
        assert_gwn_watertight(verts, flipped, inside_points=[(0.0, 0.0, 0.0)])


# --------------------------------------------------------------------------- 2. Bilateral Symmetry
def test_bilateral_symmetry_rejects_asymmetric_rib() -> None:
    verts, _ = _unit_cube()
    assert_bilateral_symmetry(verts)

    asym = list(verts) + [(0.75, 0.0, 0.0)]  # missing (-0.75, 0.0, 0.0)
    with pytest.raises(GeometricOracleError, match="Bilateral symmetry drift"):
        assert_bilateral_symmetry(asym)


# --------------------------------------------------------------------------- 3. U*-Index Load-Path
def test_load_path_rejects_floating_mount() -> None:
    nodes = ["keel", "rib_1", "helm", "floating_cannon"]
    edges = [("keel", "rib_1"), ("rib_1", "helm")]
    with pytest.raises(GeometricOracleError, match="Floating structural mounts"):
        assert_load_path_connected(nodes, edges, keel_root="keel", required_mounts=["helm", "floating_cannon"])

    assert_load_path_connected(nodes, edges + [("rib_1", "floating_cannon")], keel_root="keel", required_mounts=["helm", "floating_cannon"])


# --------------------------------------------------------------------------- 4. Swing-Twist Envelope
def test_swing_twist_clamps_excess_twist_and_swing() -> None:
    joint = SwingTwistJoint(swing_max_x=0.3, swing_max_y=0.3, twist_max=0.4)
    # Pure 90-deg twist around Z (> 0.4 rad)
    half = math.radians(45)
    q_over_twist = (math.cos(half), 0.0, 0.0, math.sin(half))
    clamped = joint.clamp(q_over_twist)
    angle = 2.0 * math.acos(min(1.0, abs(clamped[0])))
    assert angle == pytest.approx(0.4, abs=1e-5)


# --------------------------------------------------------------------------- 5. Java Emitter Lints
def test_java_emitter_blocks_think_resource_location_blocking_and_plural_dirs(tmp_path: Path) -> None:
    with pytest.raises(EmitterError, match="<think>"):
        lint_neoforge_java("<think>hmm</think>class A {}")
    with pytest.raises(EmitterError, match="ResourceLocation"):
        lint_neoforge_java('var id = new ResourceLocation("mod", "helm");')
    with pytest.raises(EmitterError, match="main-thread blocking"):
        lint_neoforge_java("future.join();")
    with pytest.raises(EmitterError, match="Plural data-pack"):
        lint_datapack_path("src/main/resources/data/airship/recipes/helm.json")

    # Happy path with fake :8080
    bus = ForgeBus(tmp_path)
    code = emit_java_class(
        "Create HelmBlock",
        "src/main/java/com/example/HelmBlock.java",
        bus,
        post_fn=lambda u, b: {"choices": [{"message": {"content": "public class HelmBlock {}"}}]},
    )
    assert "HelmBlock" in code


# --------------------------------------------------------------------------- 6. CascadeTransaction & Gradle Rollback
def test_cascade_rolls_back_on_compile_failure_and_logs_jsonl(tmp_path: Path) -> None:
    target_rel = "src/main/java/Helm.java"
    target_abs = tmp_path / target_rel
    target_abs.parent.mkdir(parents=True, exist_ok=True)
    target_abs.write_text("class Helm { int v = 1; }", encoding="utf-8")

    # Untouched file to verify residual == 0
    other_abs = tmp_path / "README.md"
    other_abs.write_text("original", encoding="utf-8")

    gradlew = tmp_path / ("gradlew.bat" if os.name == "nt" else "gradlew")
    gradlew.write_text("@echo off\n", encoding="utf-8")

    tx = CascadeTransaction(tmp_path, [target_rel]).begin()
    tx.stage(target_rel, "class Helm { BROKEN SYNTAX }")

    def failing_gradle(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="error: ';' expected")

    with pytest.raises(GradleError, match="compileJava"):
        commit_with_gradle_gate(tx, run_gametest=False, runner=failing_gradle)

    # Original file restored, residual == 0, journal.jsonl has ROLLED_BACK
    assert target_abs.read_text(encoding="utf-8") == "class Helm { int v = 1; }"
    assert other_abs.read_text(encoding="utf-8") == "original"
    assert tx.state == "ROLLED_BACK"
    events = [json.loads(line)["event"] for line in tx.journal_path.read_text(encoding="utf-8").splitlines()]
    assert "BEGIN" in events and "STAGE" in events and "ROLLED_BACK" in events


def test_cascade_rejects_unstaged_target_path(tmp_path: Path) -> None:
    tx = CascadeTransaction(tmp_path, ["src/A.java"]).begin()
    with pytest.raises(CascadeError, match="outside declared transaction targets"):
        tx.stage("src/B.java", "class B {}")
