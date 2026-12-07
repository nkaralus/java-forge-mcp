"""InvokeAI texture pipeline with NEAREST downscaling and RGBA/palette checks.

Wired to `C:\\InvokeAI` / `.forge_models.json` (`image` worker on :9090).
Enforces NeoForge 1.21.1 texture rules:
- Output sizes: 16x16, 32x32, or 64x64 PNG only.
- Downscaling: `PIL.Image.Resampling.NEAREST` only (no bilinear/bicubic blur).
- Rejects 1x1 or uniform solid-colour images and missing-texture magenta (#FF00FF).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from PIL import Image

from java_forge_mcp.telemetry.model_registry import INVOKEAI_URL, load_manifest

ALLOWED_SIZES = frozenset({16, 32, 64})
MAGENTA_RGB = (255, 0, 255)


class TextureError(RuntimeError):
    """Raised loudly when texture generation or validation fails."""


def resolve_invokeai_url(manifest_path: Optional[Path] = None) -> str:
    """Read InvokeAI URL from `.forge_models.json`, falling back to INVOKEAI_URL."""
    try:
        m = load_manifest(manifest_path)
        img_worker = m.get("workers", {}).get("image", {})
        return str(img_worker.get("backend_url") or INVOKEAI_URL)
    except Exception:
        return INVOKEAI_URL


def check_rgba_and_palette(img: Image.Image) -> None:
    """Validate RGBA mode, non-uniformity (no 1x1/solid stub), and no missing-texture magenta."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if w not in ALLOWED_SIZES or h not in ALLOWED_SIZES or w != h:
        raise TextureError(f"Texture size {w}x{h} not in allowed square sizes {sorted(ALLOWED_SIZES)}")

    pixels = list(rgba.getdata())
    unique_colors = set(pixels)
    if len(unique_colors) <= 1:
        raise TextureError("Texture is a uniform solid-colour stub (rejected)")

    opaque_rgb = {(r, g, b) for (r, g, b, a) in unique_colors if a > 0}
    if opaque_rgb == {MAGENTA_RGB}:
        raise TextureError("Texture is missing-texture magenta (#FF00FF)")


def downscale_nearest(src: Image.Image, target_size: int = 16) -> Image.Image:
    """Downscale an image to 16x16, 32x32, or 64x64 using NEAREST resampling only."""
    if target_size not in ALLOWED_SIZES:
        raise TextureError(f"target_size must be one of {sorted(ALLOWED_SIZES)}, got {target_size}")
    rgba = src.convert("RGBA")
    resized = rgba.resize((target_size, target_size), Image.Resampling.NEAREST)
    check_rgba_and_palette(resized)
    return resized


def _default_invokeai_fetch(url: str, prompt: str, timeout: float = 60.0) -> bytes:
    """Query InvokeAI health and enqueue/fetch a generated PNG."""
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/v1/app/version", timeout=5.0) as r:
            if r.status != 200:
                raise TextureError(f"InvokeAI (:9090) returned HTTP {r.status}")
    except (urllib.error.URLError, OSError) as e:
        raise TextureError(f"InvokeAI (:9090) offline: {e}") from None

    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/v1/images/",
        data=json.dumps({"prompt": prompt}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, OSError) as e:
        raise TextureError(f"InvokeAI generation failed: {e}") from None


def generate_texture(
    prompt: str,
    out_path: Path,
    *,
    target_size: int = 16,
    manifest_path: Optional[Path] = None,
    fetch_fn: Optional[Callable[[str, str], bytes]] = None,
    source_image: Optional[Path] = None,
) -> Path:
    """Generate (or ingest) a texture, downscale with NEAREST, validate RGBA, and save PNG."""
    if source_image is not None:
        if not source_image.is_file():
            raise TextureError(f"Source image not found: {source_image}")
        with Image.open(source_image) as im:
            out_img = downscale_nearest(im, target_size=target_size)
    else:
        url = resolve_invokeai_url(manifest_path)
        fetcher = fetch_fn or _default_invokeai_fetch
        raw_bytes = fetcher(url, prompt)
        from io import BytesIO
        with Image.open(BytesIO(raw_bytes)) as im:
            out_img = downscale_nearest(im, target_size=target_size)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(out_path, format="PNG")
    return out_path
