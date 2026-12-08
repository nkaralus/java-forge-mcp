"""NeoForge 1.21.1 multi-block ship & terrain safety laws, enforced as a pure-CPU pre-flight validator.

Laws (each has a negative test):
  L1 `setBlock` flags for bulk ship moves are exactly UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS (2|16|32 = 50):
     no neighbour updates (no physics cascade), no drops while blocks are in transit, clients are told.
  L2 Swept-AABB dry run: every moving block, swept along the whole move vector, must not enter a terrain-solid cell.
  L3 Landing Slab dock isolation: dock slabs are terrain, never part of the moving set, and the ship may not be swept through them
     unless the move is the declared undock (`allow_dock_contact`) and the ship starts resting on them.
  L4 Undo snapshot: a `StructureTemplate` snapshot must cover the union of the source and destination bounds before any block moves.

The validator only reads a `ShipMovePlan`; it never touches a world. Java source gets a lightweight lint for L1 (`lint_ship_flags`).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

Vec = Tuple[int, int, int]

# net.minecraft.world.level.block.Block flag constants (1.21.1)
UPDATE_NEIGHBORS = 1
UPDATE_CLIENTS = 2
UPDATE_INVISIBLE = 4
UPDATE_IMMEDIATE = 8
UPDATE_KNOWN_SHAPE = 16
UPDATE_SUPPRESS_DROPS = 32
UPDATE_MOVE_BY_PISTON = 64
UPDATE_ALL = UPDATE_NEIGHBORS | UPDATE_CLIENTS
SHIP_MOVE_FLAGS = UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS      # 50


class StructureLawError(ValueError):
    """Raised loudly on any violated law; `violations` lists every one found (not just the first)."""

    def __init__(self, violations: List[str]):
        self.violations = violations
        super().__init__("structure law violation: " + "; ".join(violations))


@dataclass
class ShipMovePlan:
    blocks: Set[Vec]                                   # ship blocks at the source position
    delta: Vec                                         # whole-block translation of the move
    set_block_flags: int = SHIP_MOVE_FLAGS
    terrain_solid: Set[Vec] = field(default_factory=set)   # solid cells that are NOT the ship (dry-run view of the world)
    dock_slabs: Set[Vec] = field(default_factory=set)      # Landing Slab positions
    allow_dock_contact: bool = False                       # True only for an undock move that starts on the slabs
    undo_snapshot: Optional[Dict[str, Vec]] = None         # {"min": (x,y,z), "max": (x,y,z)} inclusive bounds of the StructureTemplate


def _bounds(cells: Iterable[Vec]) -> Tuple[Vec, Vec]:
    cs = list(cells)
    return (min(c[0] for c in cs), min(c[1] for c in cs), min(c[2] for c in cs)), \
           (max(c[0] for c in cs), max(c[1] for c in cs), max(c[2] for c in cs))


def swept_cells(blocks: Iterable[Vec], delta: Vec) -> Set[Vec]:
    """Every cell a block of the set occupies at any whole-block step of the move (start and end included).

    Moving one cell at a time along the dominant axis order is conservative for an axis-aligned whole-block move: a block can only
    pass through cells on the straight line segment, so the voxel line of each block is the swept volume.
    """
    steps = max(abs(delta[0]), abs(delta[1]), abs(delta[2]))
    out: Set[Vec] = set()
    for (x, y, z) in blocks:
        if steps == 0:
            out.add((x, y, z))
            continue
        for i in range(steps + 1):
            t = i / steps
            out.add((x + round(delta[0] * t), y + round(delta[1] * t), z + round(delta[2] * t)))
            # also cover the two neighbouring cells the rounded line can clip at a corner
            out.add((x + math.floor(delta[0] * t), y + math.floor(delta[1] * t), z + math.floor(delta[2] * t)))
            out.add((x + math.ceil(delta[0] * t), y + math.ceil(delta[1] * t), z + math.ceil(delta[2] * t)))
    return out


def validate_ship_move(plan: ShipMovePlan) -> None:
    """Check L1-L4. Raises StructureLawError with every violation; returns None when the plan is safe."""
    v: List[str] = []
    if not plan.blocks:
        v.append("L2: empty ship block set (nothing to validate: refusing to pass vacuously)")
        raise StructureLawError(v)

    if plan.set_block_flags != SHIP_MOVE_FLAGS:
        v.append(f"L1: setBlock flags {plan.set_block_flags} != UPDATE_CLIENTS|UPDATE_KNOWN_SHAPE|UPDATE_SUPPRESS_DROPS ({SHIP_MOVE_FLAGS})")

    if plan.blocks & plan.dock_slabs:
        v.append(f"L3: Landing Slab cells are part of the moving ship: {sorted(plan.blocks & plan.dock_slabs)[:3]}")

    swept = swept_cells(plan.blocks, plan.delta)
    hits = swept & plan.terrain_solid
    if hits:
        v.append(f"L2: swept AABB hits terrain at {sorted(hits)[:3]} ({len(hits)} cells)")
    dock_hits = swept & plan.dock_slabs
    if dock_hits and not plan.allow_dock_contact:
        v.append(f"L3: ship sweeps through Landing Slabs {sorted(dock_hits)[:3]} without an undock declaration")
    if plan.allow_dock_contact and plan.dock_slabs:
        if not any((x, y - 1, z) in plan.dock_slabs for (x, y, z) in plan.blocks):
            v.append("L3: allow_dock_contact set but no ship block rests on a Landing Slab")

    snap = plan.undo_snapshot
    if not snap or "min" not in snap or "max" not in snap:
        v.append("L4: no StructureTemplate undo snapshot recorded before the move")
    else:
        dst = {(x + plan.delta[0], y + plan.delta[1], z + plan.delta[2]) for (x, y, z) in plan.blocks}
        lo, hi = _bounds(plan.blocks | dst)
        smin, smax = tuple(snap["min"]), tuple(snap["max"])
        if any(smin[i] > lo[i] or smax[i] < hi[i] for i in range(3)):
            v.append(f"L4: undo snapshot {smin}..{smax} does not cover source+destination {lo}..{hi}")
    if v:
        raise StructureLawError(v)


_RE_SET_BLOCK = re.compile(r"\b(?:setBlock|setBlockAndUpdate|removeBlock|destroyBlock)\s*\(([^;]*)\)\s*;")
_RE_SHIP_FILE = re.compile(r"(ship|hull|assemble|dock|landing|airship)", re.IGNORECASE)


def lint_ship_flags(rel_path: str, text: str) -> List[str]:
    """Java lint for L1 in ship-moving files: `Block.UPDATE_ALL`, bare numeric flags or `setBlockAndUpdate` while moving ship blocks."""
    if not rel_path.endswith(".java") or not _RE_SHIP_FILE.search(rel_path):
        return []
    out: List[str] = []
    for m in _RE_SET_BLOCK.finditer(text):
        call, args = m.group(0), m.group(1)
        line = text.count("\n", 0, m.start()) + 1
        if call.lstrip().startswith("setBlockAndUpdate"):
            out.append(f"{rel_path}:{line} L1: setBlockAndUpdate uses UPDATE_ALL (neighbour physics cascade): use setBlock with ship-move flags")
        elif "UPDATE_ALL" in args:
            out.append(f"{rel_path}:{line} L1: Block.UPDATE_ALL in a ship move: use UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS")
        elif call.lstrip().startswith("setBlock") and not all(f in args for f in ("UPDATE_CLIENTS", "UPDATE_KNOWN_SHAPE", "UPDATE_SUPPRESS_DROPS")):
            out.append(f"{rel_path}:{line} L1: setBlock in a ship file lacks UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS")
    return out


def plan_from_dict(d: Dict[str, object]) -> ShipMovePlan:
    """Build a ShipMovePlan from the JSON a pipeline plan item carries under `ship_move`."""
    def cells(key: str) -> Set[Vec]:
        return {tuple(int(n) for n in c) for c in d.get(key, [])}   # type: ignore[arg-type, union-attr]
    return ShipMovePlan(
        blocks=cells("blocks"),
        delta=tuple(int(n) for n in d["delta"]),                    # type: ignore[arg-type, index]
        set_block_flags=int(d.get("set_block_flags", -1)),          # a missing flag value must fail L1, never default to safe
        terrain_solid=cells("terrain_solid"),
        dock_slabs=cells("dock_slabs"),
        allow_dock_contact=bool(d.get("allow_dock_contact", False)),
        undo_snapshot=d.get("undo_snapshot"),                       # type: ignore[arg-type]
    )
