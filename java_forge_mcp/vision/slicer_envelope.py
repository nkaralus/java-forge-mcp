"""X/Y/Z planar slicing and 3-D keep-out clearance envelopes (Phase 2/3).

Complements `subnetbus` 2-D plan-view AABB bounds with 3-D axis-aligned
bounding boxes, X/Y/Z planar cross-section slicing, and swept keep-out
clearance checks for multi-block vehicles, helms, and cannons.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Sequence, Tuple


class EnvelopeViolation(ValueError):
    """Raised loudly when geometry violates a keep-out or clearance envelope."""


@dataclass(frozen=True)
class AABB3D:
    """Axis-aligned 3-D bounding box in block/voxel coordinates."""

    min_xyz: Tuple[float, float, float]
    max_xyz: Tuple[float, float, float]
    label: str = ""

    def __post_init__(self) -> None:
        for i, axis in enumerate(("x", "y", "z")):
            if self.min_xyz[i] > self.max_xyz[i]:
                raise ValueError(f"AABB3D {self.label!r} inverted on {axis}: {self.min_xyz[i]} > {self.max_xyz[i]}")

    def expanded(self, margin: float) -> "AABB3D":
        if margin < 0:
            raise ValueError(f"margin must be >= 0, got {margin}")
        return AABB3D(
            (self.min_xyz[0] - margin, self.min_xyz[1] - margin, self.min_xyz[2] - margin),
            (self.max_xyz[0] + margin, self.max_xyz[1] + margin, self.max_xyz[2] + margin),
            label=self.label,
        )

    def intersects(self, other: "AABB3D") -> bool:
        return all(
            self.min_xyz[i] < other.max_xyz[i] and self.max_xyz[i] > other.min_xyz[i]
            for i in range(3)
        )

    def contains_point(self, xyz: Tuple[float, float, float]) -> bool:
        return all(self.min_xyz[i] <= xyz[i] <= self.max_xyz[i] for i in range(3))


@dataclass(frozen=True)
class PlanarSlice:
    """2-D cross-section of a 3-D box cut by an X, Y, or Z plane."""

    axis: str
    coord: float
    u_range: Tuple[float, float]
    v_range: Tuple[float, float]
    label: str


def slice_plane(boxes: Iterable[AABB3D], axis: str, coord: float) -> List[PlanarSlice]:
    """Return 2-D cross-sections of all boxes intersecting `axis == coord`."""
    ax = axis.lower()
    idx_map = {"x": 0, "y": 1, "z": 2}
    if ax not in idx_map:
        raise ValueError(f"axis must be 'x', 'y', or 'z', got {axis!r}")
    idx = idx_map[ax]
    other = [i for i in range(3) if i != idx]

    slices: List[PlanarSlice] = []
    for box in boxes:
        if box.min_xyz[idx] <= coord <= box.max_xyz[idx]:
            slices.append(
                PlanarSlice(
                    axis=ax,
                    coord=coord,
                    u_range=(box.min_xyz[other[0]], box.max_xyz[other[0]]),
                    v_range=(box.min_xyz[other[1]], box.max_xyz[other[1]]),
                    label=box.label,
                )
            )
    return slices


def check_keepout_clearance(
    subject: AABB3D,
    keepouts: Sequence[AABB3D],
    *,
    min_clearance: float = 0.0,
) -> None:
    """Fail closed if `subject` (expanded by `min_clearance`) intersects any keep-out."""
    swept = subject.expanded(min_clearance)
    for ko in keepouts:
        if swept.intersects(ko):
            raise EnvelopeViolation(
                f"{subject.label or 'subject'} violates keep-out {ko.label or 'zone'} "
                f"(clearance={min_clearance})"
            )
