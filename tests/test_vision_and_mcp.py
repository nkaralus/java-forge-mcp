"""Negative-first tests for Phase 2 vision/ and mcp/server.py."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from java_forge_mcp.mcp.server import (
    forge_compile_blueprint,
    forge_generate_texture,
    forge_get_grimoire,
    forge_inspect_mesh,
)
from java_forge_mcp.telemetry.subnetbus_core import ForgeBus, GateRejected
from java_forge_mcp.vision.gemma_auditor import AuditError, audit_image, parse_defect_card
from java_forge_mcp.vision.render_som_multiview import (
    COMPOSITE_SIZE,
    QUADRANT_SIZE,
    RenderError,
    SocketAnchor,
    render_som_multiview,
)
from java_forge_mcp.vision.slicer_envelope import (
    AABB3D,
    EnvelopeViolation,
    check_keepout_clearance,
    slice_plane,
)
from java_forge_mcp.vision.texture_pipeline import (
    TextureError,
    check_rgba_and_palette,
    downscale_nearest,
    generate_texture,
)


# --------------------------------------------------------------------------- render_som_multiview
def test_render_som_missing_mesh_raises(tmp_path: Path) -> None:
    with pytest.raises(RenderError, match="Mesh file not found"):
        render_som_multiview(tmp_path / "missing.glb", tmp_path / "out.png")


def test_render_som_missing_blender_raises(tmp_path: Path) -> None:
    mesh = tmp_path / "helm.glb"
    mesh.write_bytes(b"glTF")
    with pytest.raises(RenderError, match="Blender executable not found"):
        render_som_multiview(mesh, tmp_path / "out.png", blender_bin=str(tmp_path / "no_blender.exe"))


def test_render_som_composite_with_fake_blender(tmp_path: Path) -> None:
    mesh = tmp_path / "helm.glb"
    mesh.write_bytes(b"glTF")
    fake_blender = tmp_path / "blender.exe"
    fake_blender.write_bytes(b"")

    def fake_runner(argv, **kwargs):
        script_text = Path(argv[3]).read_text(encoding="utf-8")
        # Extract temp output dir from the generated script
        for line in script_text.splitlines():
            if "scene.render.filepath" in line:
                out_dir = Path(line.split("os.path.join(")[1].split(",")[0].strip("'\""))
                for name in ("FRONT", "SIDE", "TOP", "ISO"):
                    Image.new("RGBA", (QUADRANT_SIZE, QUADRANT_SIZE), (120, 120, 130, 255)).save(
                        out_dir / f"{name}.png"
                    )
                break
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    out = render_som_multiview(
        mesh,
        tmp_path / "som.png",
        anchors=[SocketAnchor("helm_pivot", (0.0, 0.0, 0.5))],
        blender_bin=str(fake_blender),
        runner=fake_runner,
    )
    with Image.open(out) as im:
        assert im.size == (COMPOSITE_SIZE, COMPOSITE_SIZE)


# --------------------------------------------------------------------------- slicer_envelope
def test_aabb3d_inverted_and_bad_axis_rejected() -> None:
    with pytest.raises(ValueError, match="inverted"):
        AABB3D((1.0, 0.0, 0.0), (0.0, 1.0, 1.0), label="bad")
    with pytest.raises(ValueError, match="axis must be"):
        slice_plane([], "w", 0.0)


def test_keepout_clearance_rejects_overlap_and_allows_clear() -> None:
    helm = AABB3D((0.0, 0.0, 0.0), (1.0, 1.0, 1.0), label="helm")
    bulkhead = AABB3D((1.2, 0.0, 0.0), (2.0, 1.0, 1.0), label="bulkhead")
    with pytest.raises(EnvelopeViolation, match="violates keep-out"):
        check_keepout_clearance(helm, [bulkhead], min_clearance=0.5)
    check_keepout_clearance(helm, [bulkhead], min_clearance=0.1)


def test_slice_plane_returns_cross_sections() -> None:
    hull = AABB3D((-2.0, 0.0, -1.0), (2.0, 3.0, 1.0), label="hull")
    slices = slice_plane([hull], "y", 1.5)
    assert len(slices) == 1
    assert slices[0].u_range == (-2.0, 2.0)
    assert slices[0].v_range == (-1.0, 1.0)


# --------------------------------------------------------------------------- gemma_auditor
def test_parse_defect_card_rejects_bad_json_and_missing_verdict() -> None:
    with pytest.raises(AuditError, match="invalid JSON"):
        parse_defect_card("not json")
    with pytest.raises(AuditError, match="missing required 'verdict'"):
        parse_defect_card('{"defects": []}')


def test_audit_image_folds_system_and_parses_pass(tmp_path: Path) -> None:
    img = tmp_path / "som.png"
    Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(img)
    bus = ForgeBus(tmp_path)
    captured = {}

    def fake_post(url, body):
        captured["messages"] = body["messages"]
        return {"choices": [{"message": {"content": '{"verdict": "PASS", "defects": []}'}}]}

    card = audit_image(img, bus, post_fn=fake_post)
    assert card.passed is True
    assert all(m["role"] != "system" for m in captured["messages"])


# --------------------------------------------------------------------------- texture_pipeline
def test_texture_rejects_solid_stub_magenta_and_bad_size() -> None:
    solid = Image.new("RGBA", (16, 16), (100, 100, 100, 255))
    with pytest.raises(TextureError, match="uniform solid-colour"):
        check_rgba_and_palette(solid)

    magenta = Image.new("RGBA", (16, 16), (255, 0, 255, 255))
    magenta.putpixel((0, 0), (255, 0, 255, 0))  # transparent + magenta
    with pytest.raises(TextureError, match="magenta"):
        check_rgba_and_palette(magenta)

    with pytest.raises(TextureError, match="target_size"):
        downscale_nearest(solid, target_size=24)


def test_texture_nearest_downscale_and_save(tmp_path: Path) -> None:
    src = Image.new("RGBA", (64, 64), (40, 80, 120, 255))
    for x in range(4):
        for y in range(4):
            src.putpixel((x, y), (200, 180, 60, 255))
    src_path = tmp_path / "src.png"
    src.save(src_path)

    out_path = generate_texture("brass helm", tmp_path / "helm.png", target_size=16, source_image=src_path)
    with Image.open(out_path) as im:
        assert im.size == (16, 16)
        assert im.mode == "RGBA"


# --------------------------------------------------------------------------- mcp/server.py
def test_mcp_grimoire_and_compile_blueprint() -> None:
    cat = forge_get_grimoire(category="vehicle")
    assert cat["target"] == "NeoForge 1.21.1"
    assert any(n["id"] == "vehicle.capture" for n in cat["nodes"])

    bp = {
        "nodes": [
            {"id": "tick", "type": "event.tick"},
            {"id": "cap", "type": "vehicle.capture", "params": {"max_blocks": 1606}},
        ],
        "edges": [{"from": "tick.then", "to": "cap.do"}],
    }
    res = forge_compile_blueprint(json.dumps(bp), fmt="ascii")
    assert res["ok"] is True
    assert "vehicle.capture" in res["topology"]


def test_mcp_write_fence_blocks_build_dir(tmp_path: Path) -> None:
    with pytest.raises(GateRejected, match="GI_3"):
        forge_inspect_mesh(
            mesh_path=str(tmp_path / "helm.glb"),
            out_rel_path="build/evil.png",
            repo_path=str(tmp_path),
        )
    with pytest.raises(GateRejected, match="GI_3"):
        forge_generate_texture(
            prompt="brass",
            out_rel_path="build/evil.png",
            repo_path=str(tmp_path),
        )
