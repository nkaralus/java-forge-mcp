"""llama-server Router Mode (`models.ini`), 3-state health probes and the exclusive GPU_LOCK state machine.

* `cli_flags` introspects `llama-server --help`, cached by the binary's SHA-256, so flags are never assumed (the mmap flag differs by build).
* `render_models_ini` writes ONE router preset for the three workers; `router_argv` starts it with `--models-max 1`
  (only one model resident: the 4B brain is evicted by the router when the 8B coder or the vision model loads).
* `probe` maps :port/health to WORKER_OFFLINE (no answer / 000), WORKER_WARMING (503), WORKER_READY (200); anything else raises.
* `GpuLock` allows exactly one of CODER_8B, VISION_VLM, MC_CLIENT, RESIDENT_BRAIN_4B at a time. MC_CLIENT is only granted after
  free_all_vram() AND nvidia-smi reports < 800 MiB in use; leaving MC_CLIENT reclaims the :8082 brain.

Ports, GGUF paths and args come only from the model manifest (single source of truth); nothing is duplicated here.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

from java_forge_mcp.telemetry.model_registry import (
    LeaseError,
    ProcessOps,
    free_all_vram,
    manifest_path,
)

WORKER_OFFLINE = "WORKER_OFFLINE"
WORKER_WARMING = "WORKER_WARMING"
WORKER_READY = "WORKER_READY"

IDLE = "IDLE"
CODER_8B = "CODER_8B"
VISION_VLM = "VISION_VLM"
MC_CLIENT = "MC_CLIENT"
RESIDENT_BRAIN_4B = "RESIDENT_BRAIN_4B"
GPU_STATES = (CODER_8B, VISION_VLM, MC_CLIENT, RESIDENT_BRAIN_4B)
STATE_ROLE = {CODER_8B: "coder", VISION_VLM: "eyes", RESIDENT_BRAIN_4B: "brain"}
MC_VRAM_LIMIT_MIB = 800
ROUTER_REQUIRED_FLAGS = ("--models-preset", "--models-max")


# ----------------------------------------------------------------------------- CLI flag introspection
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_cache() -> Path:
    return Path(os.environ.get("JAVA_FORGE_FLAG_CACHE", Path.home() / ".java_forge_llama_flags.json"))


def parse_flags(help_text: str) -> Set[str]:
    return set(re.findall(r"(?<![\w-])(--?[A-Za-z][\w-]*)", help_text))


def cli_flags(binary: Path, *, cache_path: Optional[Path] = None,
              runner: Optional[Callable[[List[str]], str]] = None) -> Dict[str, Any]:
    """Flags of `binary`, from the cache when its SHA-256 matches, else from `--help` (and re-cached). Loud if the binary is missing."""
    binary = Path(binary)
    if not binary.is_file():
        raise LeaseError(f"llama-server binary not found: {binary}")
    digest = sha256_file(binary)
    cache_path = Path(cache_path) if cache_path else _default_cache()
    cache: Dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except ValueError:
            cache = {}                                   # corrupt cache: rebuilt below, never trusted
    if digest in cache:
        return {"sha256": digest, "flags": set(cache[digest]), "cached": True}
    run = runner or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=30).stdout)
    try:
        text = run([str(binary), "--help"])
    except (OSError, subprocess.SubprocessError) as e:
        raise LeaseError(f"`{binary} --help` failed: {e}") from None
    flags = parse_flags(text)
    if not flags:
        raise LeaseError(f"`{binary} --help` produced no recognisable flags")
    cache[digest] = sorted(flags)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_name(cache_path.name + ".tmp")
    tmp.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    os.replace(tmp, cache_path)
    return {"sha256": digest, "flags": flags, "cached": False}


def require_router_support(flags: Set[str]) -> None:
    missing = [f for f in ROUTER_REQUIRED_FLAGS if f not in flags]
    if missing:
        raise LeaseError(f"this llama-server build has no router mode (missing {missing}); update llama.cpp")


def mmap_off_args(flags: Set[str]) -> List[str]:
    """The flag that disables mmap for THIS build (older: --no-mmap, newer: -lm none)."""
    if "--no-mmap" in flags:
        return ["--no-mmap"]
    if "--load-mode" in flags or "-lm" in flags:
        return ["-lm", "none"]
    return []


# ----------------------------------------------------------------------------- models.ini + router argv
def _ini_args(arg_string: str) -> Dict[str, str]:
    """`-ngl 99 -c 4096` -> {"ngl": "99", "c": "4096"} (preset keys are CLI flags without the leading dashes)."""
    toks = arg_string.split()
    out: Dict[str, str] = {}
    i = 0
    while i < len(toks):
        if toks[i].startswith("-"):
            key = toks[i].lstrip("-")
            if i + 1 < len(toks) and not toks[i + 1].startswith("-"):
                out[key] = toks[i + 1]
                i += 2
            else:
                out[key] = "true"
                i += 1
        else:
            i += 1
    return out


def render_models_ini(manifest: Dict[str, Any], flags: Set[str]) -> str:
    """One `[section]` per worker with a FOUND GGUF. Raises if one of the three router workers is missing (no partial presets)."""
    workers = manifest.get("workers", {})
    lines = ["version = 1", ""]
    for role in ("coder", "eyes", "brain"):
        w = workers.get(role) or {}
        if w.get("status") != "FOUND" or not w.get("gguf_path"):
            raise LeaseError(f"router preset needs the {role} worker but its GGUF is MISSING in the manifest")
        args = _ini_args(w.get("args") or "")
        if role == "eyes":
            args = {**_ini_args(" ".join(w.get("extra_args", []))), **args}
        if "-lm" in " ".join(w.get("extra_args", [])) and "--load-mode" not in flags and "-lm" not in flags:
            raise LeaseError("manifest eyes args use -lm but this llama-server build lacks --load-mode")
        lines.append(f"[{role}]")
        lines.append(f"model = {w['gguf_path']}")
        if role == "eyes" and w.get("mmproj_path"):
            lines.append(f"mmproj = {w['mmproj_path']}")
        for k, v in sorted(args.items()):
            if k not in ("m", "model"):
                lines.append(f"{k} = {v}")
        lines.append("")
    return "\n".join(lines)


def router_argv(manifest: Dict[str, Any], ini_path: Path, flags: Set[str], port: int = 8080) -> List[str]:
    """argv for the single router process: preset file, ONE resident model at a time."""
    require_router_support(flags)
    ls = manifest.get("llama_server", {})
    if not ls.get("path"):
        raise LeaseError("llama-server path MISSING in the manifest")
    return [ls["path"], "--models-preset", str(ini_path), "--models-max", "1", "--port", str(port)]


# ----------------------------------------------------------------------------- 3-state probes
def probe(port: int, ops: Optional[ProcessOps] = None, timeout: float = 1.0) -> str:
    """WORKER_OFFLINE (000), WORKER_WARMING (503) or WORKER_READY (200). Any other status raises: it is neither up nor down."""
    code = (ops or ProcessOps()).http("GET", f"http://127.0.0.1:{port}/health", timeout)
    if code is None:
        return WORKER_OFFLINE
    if code == 200:
        return WORKER_READY
    if code == 503:
        return WORKER_WARMING
    raise LeaseError(f"unexpected /health status {code} on :{port}")


def wait_ready(port: int, ops: Optional[ProcessOps] = None, timeout: float = 120.0, interval: float = 1.0,
               sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> str:
    """Poll until READY. OFFLINE after a spawn and WARMING both keep waiting; times out loudly with the last state."""
    end = clock() + timeout
    state = probe(port, ops)
    while state != WORKER_READY:
        if clock() >= end:
            raise LeaseError(f":{port} not ready after {timeout}s (last state {state})")
        sleep(interval)
        state = probe(port, ops)
    return state


# ----------------------------------------------------------------------------- nvidia-smi
def nvidia_smi_used_mib() -> int:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        raise LeaseError(f"nvidia-smi unavailable, cannot verify the GPU is clear: {e}") from None
    first = out.stdout.strip().splitlines()[0].strip() if out.stdout.strip() else ""
    if out.returncode != 0 or not first.isdigit():
        raise LeaseError(f"nvidia-smi gave no usable memory.used (exit {out.returncode}): {out.stdout!r} {out.stderr!r}")
    return int(first)


# ----------------------------------------------------------------------------- GPU_LOCK
class GpuLock:
    """Exclusive GPU state machine. Pure bookkeeping plus injected side effects: loading models is the caller's job."""

    def __init__(self, ops: Optional[ProcessOps] = None, vram_used_mib: Callable[[], int] = nvidia_smi_used_mib,
                 reclaim: Optional[Callable[[], Any]] = None, limit_mib: int = MC_VRAM_LIMIT_MIB):
        self.ops = ops or ProcessOps()
        self._vram = vram_used_mib
        self._reclaim = reclaim
        self.limit = limit_mib
        self.state = IDLE
        self.history: List[str] = [IDLE]

    def _set(self, state: str) -> None:
        self.state = state
        self.history.append(state)

    def acquire(self, want: str) -> str:
        if want not in GPU_STATES:
            raise LeaseError(f"unknown GPU state {want!r}")
        if want == self.state:
            return self.state
        if self.state not in (IDLE, RESIDENT_BRAIN_4B):
            raise LeaseError(f"GPU_LOCK held as {self.state}: release it before {want}")
        if want == RESIDENT_BRAIN_4B:
            self._set(want)
            return want
        rep = free_all_vram(self.ops)                     # stops every llama-server, the resident brain included
        if not rep["ok"]:
            raise LeaseError(f"cannot take {want}: free_all_vram() left {rep.get('still_running')} / {rep.get('invokeai')}")
        if want == MC_CLIENT:
            used = self._vram()
            if used >= self.limit:
                raise LeaseError(f"MC_CLIENT refused: nvidia-smi reports {used} MiB in use (limit {self.limit} MiB)")
        elif rep.get("minecraft_running"):
            raise LeaseError(f"{want} must never run beside Minecraft: close runClient first")
        self._set(want)
        return want

    def release(self, reclaim_brain: bool = True) -> None:
        """Leave the current heavy state. After MC_CLIENT (or any heavy hold) the :8082 brain is reclaimed; failure is loud."""
        was = self.state
        if was == IDLE:
            return
        if was == MC_CLIENT and any(n.lower() in ("minecraft.windows.exe", "javaw.exe") for n in self.ops.names()):
            raise LeaseError("cannot release MC_CLIENT while Minecraft is still running")
        self._set(IDLE)
        if reclaim_brain and was != RESIDENT_BRAIN_4B:
            if self._reclaim is None:
                raise LeaseError("GPU released but no reclaim hook is configured: the :8082 brain is NOT back")
            self._reclaim()
            self._set(RESIDENT_BRAIN_4B)

    @contextmanager
    def hold(self, want: str) -> Iterator["GpuLock"]:
        self.acquire(want)
        try:
            yield self
        finally:
            self.release()
