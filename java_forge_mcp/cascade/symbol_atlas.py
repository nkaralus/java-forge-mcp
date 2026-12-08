"""Offline NeoForge 1.21.1 Symbol & Route Atlas + Pre-Flight Static Linter."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


HALLUCINATED_CLASSES = (
    "PlatformBridgeState",
    "CoraHologramHands",
)

LEGACY_120_PATTERNS = (
    (r"\bnew\s+ResourceLocation\s*\(", "Use ResourceLocation.fromNamespaceAndPath(...) or ResourceLocation.parse(...) in NeoForge 1.21.1"),
)

PLURAL_DATAPACK_FOLDERS = (
    "recipes/",
    "loot_tables/",
    "tags/blocks/",
    "tags/items/",
    "advancements/",
)

DEAD_ENDPOINTS = (
    "/api/notes",
)

MULE_RAG_ROUTES = [
    "/api/write",
    "/api/cora/mind",
]

_CLASS_RE = re.compile(r"\b(?:public\s+)?(?:abstract\s+|final\s+)?(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)")
_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.MULTILINE)


@dataclass
class LintViolation:
    file: str
    rule: str
    message: str


def build_symbol_atlas(
    air_ship_java_dir: Optional[Path] = None,
    forge_models_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a local JSON symbol & route atlas from air-ship-java, ~/.forge_models.json, and Mule RAG routes."""
    symbols: List[str] = []
    if air_ship_java_dir is not None and Path(air_ship_java_dir).exists():
        for java_file in Path(air_ship_java_dir).rglob("*.java"):
            try:
                text = java_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            pkg_m = _PKG_RE.search(text)
            pkg = pkg_m.group(1) if pkg_m else ""
            for cls_m in _CLASS_RE.finditer(text):
                cls_name = cls_m.group(1)
                symbols.append(f"{pkg}.{cls_name}" if pkg else cls_name)

    models_info: Dict[str, Any] = {}
    fm_path = forge_models_path or (Path.home() / ".forge_models.json")
    if fm_path.exists():
        try:
            data = json.loads(fm_path.read_text(encoding="utf-8"))
            models_info = {
                "target": data.get("target", {}),
                "workers": list(data.get("workers", {}).keys()),
            }
        except Exception:
            models_info = {}

    atlas: Dict[str, Any] = {
        "schema": "java-forge-atlas/1",
        "symbols": sorted(set(symbols)),
        "routes": list(MULE_RAG_ROUTES),
        "blocked_classes": list(HALLUCINATED_CLASSES),
        "blocked_endpoints": list(DEAD_ENDPOINTS),
        "blocked_datapack_folders": list(PLURAL_DATAPACK_FOLDERS),
        "models": models_info,
    }

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(atlas, indent=2), encoding="utf-8")

    return atlas


def lint_staged_files(
    staged_files: Dict[str, str],
    atlas: Optional[Dict[str, Any]] = None,
) -> List[LintViolation]:
    """Run pre-flight static checks before javac. Returns a list of LintViolation."""
    violations: List[LintViolation] = []
    blocked_classes = (atlas or {}).get("blocked_classes", HALLUCINATED_CLASSES)
    blocked_endpoints = (atlas or {}).get("blocked_endpoints", DEAD_ENDPOINTS)
    blocked_folders = (atlas or {}).get("blocked_datapack_folders", PLURAL_DATAPACK_FOLDERS)

    for rel_path, content in staged_files.items():
        norm = rel_path.replace("\\", "/")

        for folder in blocked_folders:
            if f"/{folder}" in f"/{norm}" or norm.startswith(folder):
                violations.append(
                    LintViolation(
                        file=norm,
                        rule="PLURAL_DATAPACK_FOLDER",
                        message=f"NeoForge 1.21.1 requires singular datapack folder instead of '{folder}'",
                    )
                )

        for cls in blocked_classes:
            if re.search(rf"\b{re.escape(cls)}\b", content):
                violations.append(
                    LintViolation(
                        file=norm,
                        rule="HALLUCINATED_CLASS",
                        message=f"Blocked hallucinated class '{cls}'",
                    )
                )

        for pattern, msg in LEGACY_120_PATTERNS:
            if re.search(pattern, content):
                violations.append(
                    LintViolation(
                        file=norm,
                        rule="LEGACY_120_API",
                        message=msg,
                    )
                )

        for endpoint in blocked_endpoints:
            if endpoint in content:
                violations.append(
                    LintViolation(
                        file=norm,
                        rule="DEAD_ENDPOINT",
                        message=f"Dead endpoint '{endpoint}' is not allowed; use /api/write or /api/cora/mind",
                    )
                )

    return violations


def assert_preflight_clean(staged_files: Dict[str, str], atlas: Optional[Dict[str, Any]] = None) -> None:
    """Raise ValueError if any pre-flight lint violation is found."""
    violations = lint_staged_files(staged_files, atlas=atlas)
    if violations:
        details = "; ".join(f"{v.file} [{v.rule}]: {v.message}" for v in violations)
        raise ValueError(f"Pre-flight static lint failed: {details}")
