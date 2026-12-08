"""NeoForge 1.21.1 Multi-Block Ship & Terrain Safety Guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List


REQUIRED_SETBLOCK_FLAGS = (
    "UPDATE_CLIENTS",
    "UPDATE_KNOWN_SHAPE",
    "UPDATE_SUPPRESS_DROPS",
)

STRUCTURE_LAWS = {
    "setblock_flags": "Block.UPDATE_CLIENTS | Block.UPDATE_KNOWN_SHAPE | Block.UPDATE_SUPPRESS_DROPS",
    "swept_aabb_dry_run": "Perform swept AABB dry-run collision check before moving multi-block ship",
    "landing_slab_isolation": "Isolate Landing Slab dock region before terrain/structure placement",
    "undo_snapshot": "Capture StructureTemplate undo snapshot prior to mutating world blocks",
}


@dataclass
class StructureGuardResult:
    ok: bool
    missing_laws: List[str]


def validate_structure_code(code: str) -> StructureGuardResult:
    """Pre-flight validator for multi-block ship & terrain mutation code."""
    missing: List[str] = []
    if "setBlock" in code:
        for flag in REQUIRED_SETBLOCK_FLAGS:
            if flag not in code:
                missing.append(f"Missing {flag} in setBlock call")
        if "StructureTemplate" not in code:
            missing.append("Missing StructureTemplate undo snapshot")
    if "AABB" in code and "dryRun" not in code and "dry_run" not in code:
        missing.append("Missing swept AABB dry-run check")
    return StructureGuardResult(ok=len(missing) == 0, missing_laws=missing)
