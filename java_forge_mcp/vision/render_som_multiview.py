"""Pure-CPU Blender Workbench 2x2 Set-of-Mark (SoM) multi-view renderer.

Renders a 1024x1024 2x2 canonical wireframe-over-clay composite (Front, Side,
Top, Isometric) using `blender --background` with `BLENDER_WORKBENCH` so zero
VRAM is consumed. Overlays Set-of-Mark (SoM) voxel grid ticks and socket
anchors onto the 2x2 quadrants using Pillow.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

QUADRANT_SIZE = 512
COMPOSITE_SIZE = 1024
VIEWS: Tuple[Tuple[str, Tuple[float, float, float]], ...] = (
    ("FRONT", (0.0, -4.0, 0.0)),
    ("SIDE", (4.0, 0.0, 0.0)),
    ("TOP", (0.0, 0.0, 4.0)),
    ("ISO", (3.0, -3.0, 2.5)),
)


class RenderError(RuntimeError):
    """Raised loudly when Blender is missing or headless rendering fails."""


@dataclass(frozen=True)
class SocketAnchor:
    label: str
    xyz: Tuple[float, float, float]


def find_blender(explicit: Optional[str] = None) -> str:
    """Locate the Blender executable or raise RenderError loudly."""
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p)
        raise RenderError(f"Blender executable not found at {explicit!r}")
    env_bin = os.environ.get("BLENDER_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    found = shutil.which("blender")
    if found:
        return found
    raise RenderError("Blender executable not found in PATH or BLENDER_BIN")


def build_blender_script(
    mesh_path: Path,
    out_dir: Path,
    *,
    quadrant_size: int = QUADRANT_SIZE,
) -> str:
    """Generate a self-contained pure-CPU BLENDER_WORKBENCH Python script."""
    mesh_posix = mesh_path.as_posix()
    out_posix = out_dir.as_posix()
    views_json = json.dumps([{"name": name, "loc": list(loc)} for name, loc in VIEWS])
    return f"""import bpy, json, mathutils, os

bpy.ops.wm.read_factory_settings(use_empty=True)
ext = os.path.splitext({mesh_posix!r})[1].lower()
if ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath={mesh_posix!r})
elif ext == ".obj":
    bpy.ops.wm.obj_import(filepath={mesh_posix!r})
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath={mesh_posix!r})
else:
    raise RuntimeError(f"Unsupported mesh format: {{ext}}")

scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "SINGLE"
scene.display.shading.show_object_outline = True
scene.display.shading.show_xray = False
scene.render.resolution_x = {quadrant_size}
scene.render.resolution_y = {quadrant_size}
scene.render.image_settings.file_format = "PNG"

# Force wireframe overlay on all mesh objects
for obj in scene.objects:
    if obj.type == "MESH":
        obj.show_wire = True
        obj.show_all_edges = True

cam_data = bpy.data.cameras.new("SoMCam")
cam_obj = bpy.data.objects.new("SoMCam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

for v in {views_json}:
    cam_obj.location = mathutils.Vector(v["loc"])
    direction = mathutils.Vector((0.0, 0.0, 0.0)) - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.render.filepath = os.path.join({out_posix!r}, f"{{v['name']}}.png")
    bpy.ops.render.render(write_still=True)
"""


def _project_anchor(xyz: Tuple[float, float, float], view_name: str, qsize: int) -> Tuple[int, int]:
    """Project a 3-D voxel/socket coordinate into 2-D quadrant pixel space."""
    x, y, z = xyz
    scale = qsize / 4.0
    cx, cy = qsize // 2, qsize // 2
    if view_name == "FRONT":
        u, v = x, z
    elif view_name == "SIDE":
        u, v = y, z
    elif view_name == "TOP":
        u, v = x, y
    else:  # ISO
        u, v = (x - y) * 0.707, z - (x + y) * 0.35
    px = max(8, min(qsize - 8, int(cx + u * scale)))
    py = max(8, min(qsize - 8, int(cy - v * scale)))
    return px, py


def annotate_quadrant(
    img: Image.Image,
    view_name: str,
    anchors: Sequence[SocketAnchor] = (),
    *,
    grid_step: int = 64,
) -> Image.Image:
    """Draw Set-of-Mark (SoM) voxel grid ticks, view label, and socket anchors."""
    out = img.copy().convert("RGBA")
    draw = ImageDraw.Draw(out)
    w, h = out.size
    font = ImageFont.load_default()

    for gx in range(grid_step, w, grid_step):
        draw.line([(gx, 0), (gx, 6)], fill=(0, 255, 180, 200), width=1)
        draw.line([(gx, h - 6), (gx, h)], fill=(0, 255, 180, 200), width=1)
    for gy in range(grid_step, h, grid_step):
        draw.line([(0, gy), (6, gy)], fill=(0, 255, 180, 200), width=1)
        draw.line([(w - 6, gy), (w, gy)], fill=(0, 255, 180, 200), width=1)

    draw.rectangle([(4, 4), (72, 22)], fill=(0, 0, 0, 180))
    draw.text((8, 7), view_name, fill=(255, 255, 255, 255), font=font)

    for anchor in anchors:
        px, py = _project_anchor(anchor.xyz, view_name, w)
        draw.ellipse([(px - 5, py - 5), (px + 5, py + 5)], outline=(255, 80, 80, 255), width=2)
        draw.text((px + 7, py - 6), anchor.label, fill=(255, 220, 80, 255), font=font)
    return out


def compose_2x2(quadrants: Dict[str, Image.Image], out_path: Path) -> Path:
    """Stitch FRONT, SIDE, TOP, ISO quadrants into a 1024x1024 2x2 PNG."""
    canvas = Image.new("RGBA", (COMPOSITE_SIZE, COMPOSITE_SIZE), (24, 24, 28, 255))
    offsets = {
        "FRONT": (0, 0),
        "SIDE": (QUADRANT_SIZE, 0),
        "TOP": (0, QUADRANT_SIZE),
        "ISO": (QUADRANT_SIZE, QUADRANT_SIZE),
    }
    for name, pos in offsets.items():
        if name not in quadrants:
            raise RenderError(f"Missing rendered quadrant: {name}")
        q = quadrants[name].resize((QUADRANT_SIZE, QUADRANT_SIZE), Image.Resampling.NEAREST)
        canvas.paste(q, pos)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def render_som_multiview(
    mesh_path: Path,
    out_path: Path,
    *,
    anchors: Sequence[SocketAnchor] = (),
    blender_bin: Optional[str] = None,
    runner: Optional[Any] = None,
) -> Path:
    """Run headless CPU Blender Workbench render and emit a 1024x1024 2x2 SoM PNG."""
    if not mesh_path.is_file():
        raise RenderError(f"Mesh file not found: {mesh_path}")
    exe = find_blender(blender_bin)
    run_fn = runner or subprocess.run

    with tempfile.TemporaryDirectory(prefix="java_forge_som_") as tmp:
        tmp_dir = Path(tmp)
        script_path = tmp_dir / "render_som.py"
        script_path.write_text(build_blender_script(mesh_path, tmp_dir), encoding="utf-8")
        proc = run_fn(
            [exe, "--background", "--python", str(script_path)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RenderError(f"Blender failed (exit {proc.returncode}): {proc.stderr or proc.stdout}")

        quadrants: Dict[str, Image.Image] = {}
        for name, _ in VIEWS:
            q_path = tmp_dir / f"{name}.png"
            if not q_path.is_file():
                raise RenderError(f"Blender did not produce quadrant {q_path.name}")
            with Image.open(q_path) as im:
                quadrants[name] = annotate_quadrant(im, name, anchors)
        return compose_2x2(quadrants, out_path)
