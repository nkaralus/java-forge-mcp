"""Pre-Gemma mathematical mesh & kinematic regression oracles (Phase 3).

Pure-Python/math oracles that run *before* Gemma 4 (:8081) sees a render:
1. Generalized Winding Number (GWN): solid-angle watertightness & normal orientation.
2. Bilateral Symmetry Drift: port/starboard vertex symmetry check.
3. U*-Index Load-Path Connectivity: unbroken structural path from mounts to keel.
4. Swing-Twist Quaternion Envelope: gimbal-lock-free joint decomposition & clamping.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence, Set, Tuple

Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]  # (w, x, y, z)


class GeometricOracleError(ValueError):
    """Raised loudly when a mesh or joint fails a mathematical regression gate."""


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


# --------------------------------------------------------------------------- 1. Generalized Winding Number (GWN)
def generalized_winding_number(
    query: Vec3,
    vertices: Sequence[Vec3],
    faces: Sequence[Tuple[int, int, int]],
) -> float:
    """Compute exact 3-D Generalized Winding Number w_S(q) via Van Oosterom-Strackee."""
    total_omega = 0.0
    for i0, i1, i2 in faces:
        a = _sub(vertices[i0], query)
        b = _sub(vertices[i1], query)
        c = _sub(vertices[i2], query)
        la, lb, lc = _norm(a), _norm(b), _norm(c)
        if la < 1e-12 or lb < 1e-12 or lc < 1e-12:
            continue
        num = _dot(a, _cross(b, c))
        den = la * lb * lc + _dot(a, b) * lc + _dot(b, c) * la + _dot(c, a) * lb
        total_omega += 2.0 * math.atan2(num, den)
    return total_omega / (4.0 * math.pi)


def assert_gwn_watertight(
    vertices: Sequence[Vec3],
    faces: Sequence[Tuple[int, int, int]],
    *,
    inside_points: Sequence[Vec3] = (),
    outside_points: Sequence[Vec3] = (),
    tol: float = 1e-3,
) -> None:
    """Verify w_S(q) = 1.0 +/- tol inside solid hulls and 0.0 +/- tol outside/in gunports."""
    for q in inside_points:
        w = generalized_winding_number(q, vertices, faces)
        if abs(w - 1.0) > tol:
            raise GeometricOracleError(
                f"GWN inside check failed at {q}: w_S={w:.6f} (expected 1.0 +/- {tol})"
            )
    for q in outside_points:
        w = generalized_winding_number(q, vertices, faces)
        if abs(w) > tol:
            raise GeometricOracleError(
                f"GWN outside/negative-space check failed at {q}: w_S={w:.6f} (expected 0.0 +/- {tol})"
            )


# --------------------------------------------------------------------------- 2. Bilateral Symmetry Drift
def assert_bilateral_symmetry(
    vertices: Sequence[Vec3],
    *,
    axis: int = 0,
    tol: float = 1e-3,
) -> None:
    """Verify every vertex has a mirrored counterpart across `axis == 0` within `tol`."""
    for idx, v in enumerate(vertices):
        if abs(v[axis]) <= tol:
            continue
        mirrored = list(v)
        mirrored[axis] = -mirrored[axis]
        m_tuple = (mirrored[0], mirrored[1], mirrored[2])
        if not any(_norm(_sub(u, m_tuple)) <= tol for u in vertices):
            raise GeometricOracleError(
                f"Bilateral symmetry drift on axis {axis}: vertex[{idx}]={v} has no mirror within {tol}"
            )


# --------------------------------------------------------------------------- 3. U*-Index Load-Path Connectivity
def assert_load_path_connected(
    nodes: Iterable[str],
    edges: Iterable[Tuple[str, str]],
    *,
    keel_root: str = "keel",
    required_mounts: Sequence[str] = (),
) -> None:
    """Verify every heavy mount has an unbroken structural contact path to `keel_root`."""
    adj: Dict[str, Set[str]] = {n: set() for n in nodes}
    if keel_root not in adj:
        raise GeometricOracleError(f"Keel root {keel_root!r} missing from structural graph")
    for u, v in edges:
        adj.setdefault(u, set()).add(v)
        adj.setdefault(v, set()).add(u)

    visited: Set[str] = {keel_root}
    q: deque[str] = deque([keel_root])
    while q:
        cur = q.popleft()
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)

    targets = list(required_mounts) if required_mounts else list(adj.keys())
    floating = [m for m in targets if m not in visited]
    if floating:
        raise GeometricOracleError(f"Floating structural mounts disconnected from {keel_root!r}: {floating}")


# --------------------------------------------------------------------------- 4. Swing-Twist Quaternion Envelope
def _q_norm(q: Quat) -> Quat:
    n = math.sqrt(sum(c * c for c in q))
    if n < 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def _q_mul(a: Quat, b: Quat) -> Quat:
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return (
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    )


def _q_conj(q: Quat) -> Quat:
    return (q[0], -q[1], -q[2], -q[3])


@dataclass(frozen=True)
class SwingTwistJoint:
    """Gimbal-lock-free Swing-Twist joint envelope around local Z twist axis."""

    swing_max_x: float
    swing_max_y: float
    twist_max: float

    def decompose(self, q: Quat) -> Tuple[Quat, Quat]:
        """Decompose unit quaternion q = q_swing * q_twist (twist around Z)."""
        w, x, y, z = _q_norm(q)
        twist = _q_norm((w, 0.0, 0.0, z))
        swing = _q_norm(_q_mul((w, x, y, z), _q_conj(twist)))
        return swing, twist

    def clamp(self, q: Quat) -> Quat:
        """Clamp `q` to the elliptical swing cone and scalar twist limit."""
        swing, twist = self.decompose(q)

        # Clamp twist angle around Z
        tw_w = max(-1.0, min(1.0, twist[0]))
        tw_angle = 2.0 * math.acos(abs(tw_w))
        if tw_angle > self.twist_max and tw_angle > 1e-9:
            sign = 1.0 if twist[3] >= 0 else -1.0
            half = 0.5 * self.twist_max
            twist = (math.cos(half), 0.0, 0.0, sign * math.sin(half))

        # Clamp swing on elliptical cone (swing_max_x, swing_max_y)
        sw_w = max(-1.0, min(1.0, swing[0]))
        sw_angle = 2.0 * math.acos(abs(sw_w))
        if sw_angle > 1e-9:
            s = math.sqrt(max(0.0, 1.0 - sw_w * sw_w))
            ax = swing[1] / s if s > 1e-9 else 0.0
            ay = swing[2] / s if s > 1e-9 else 0.0
            rx = (sw_angle * ax) / max(self.swing_max_x, 1e-9)
            ry = (sw_angle * ay) / max(self.swing_max_y, 1e-9)
            ell = math.sqrt(rx * rx + ry * ry)
            if ell > 1.0:
                clamped_angle = sw_angle / ell
                half = 0.5 * clamped_angle
                sin_h = math.sin(half)
                swing = _q_norm((math.cos(half), ax * sin_h, ay * sin_h, 0.0))

        return _q_norm(_q_mul(swing, twist))
