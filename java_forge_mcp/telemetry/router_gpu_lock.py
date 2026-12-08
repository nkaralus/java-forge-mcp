"""Unified llama-server Router Mode (models.ini), CLI flag introspection, 3-state probes, and GPU_LOCK.

Verified against the local llama-server build: a preset file holds one `[section]` per model whose keys are CLI flags without the dashes
(`model`, `c`, `ngl`, `mmproj` ...). Unknown keys (e.g. `fold-system`) make the router refuse to start, and `--models-max` is a
command-line flag, not a preset key. `fold_system` therefore stays manifest/prompt-side metadata and is never written to the ini.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.error
import urllib.request
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROUTER_REQUIRED_FLAGS = ("--models-preset", "--models-max")


class WorkerHealth(str, Enum):
    WORKER_OFFLINE = "WORKER_OFFLINE"
    WORKER_WARMING = "WORKER_WARMING"
    WORKER_READY = "WORKER_READY"


class GPULockState(str, Enum):
    CODER_8B = "CODER_8B"
    VISION_VLM = "VISION_VLM"
    MC_CLIENT = "MC_CLIENT"
    RESIDENT_BRAIN_4B = "RESIDENT_BRAIN_4B"


class GpuLockError(RuntimeError):
    """Raised loudly when the exclusive GPU rule or the 800 MB clear-GPU check fails."""


DEFAULT_WORKERS: Dict[str, Dict[str, Any]] = {
    "coder": {
        "model": "Qwen 3 8B Q4_K_M",
        "gguf_path": "C:/ai-models/qwen/Qwen_Qwen3-8B-Q4_K_M.gguf",
        "port": 8080,
        "fold_system": False,
    },
    "eyes": {
        "model": "Gemma 4 E2B Q4_K_M",
        "gguf_path": "C:/ai-models/gemma/google_gemma-4-E2B-it-Q4_K_M.gguf",
        "port": 8081,
        "fold_system": True,
    },
    "brain": {
        "model": "Qwen 3 4B Q6_K",
        "gguf_path": "C:/InvokeAI/models/e7919130-a968-4fd5-9c41-370db3a86c8f/Qwen_3_4b-Q6_K.gguf",
        "port": 8082,
        "fold_system": False,
    },
}


def workers_from_manifest(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Single source of truth: coder/eyes/brain from ~/.forge_models.json. Raises if one is MISSING (no partial router)."""
    out: Dict[str, Dict[str, Any]] = {}
    for role in ("coder", "eyes", "brain"):
        w = (manifest.get("workers") or {}).get(role) or {}
        if w.get("status") != "FOUND" or not w.get("gguf_path"):
            raise GpuLockError(f"router needs the {role} worker but its GGUF is MISSING in the manifest")
        out[role] = {k: w.get(k) for k in ("model", "gguf_path", "port", "fold_system", "args", "extra_args", "mmproj_path")}
    return out


def _preset_args(arg_string: str) -> Dict[str, str]:
    """`-ngl 99 -c 4096` -> {"ngl": "99", "c": "4096"}."""
    toks, out, i = arg_string.split(), {}, 0
    while i < len(toks):
        if toks[i].startswith("-"):
            key = toks[i].lstrip("-")
            if i + 1 < len(toks) and not toks[i + 1].startswith("-"):
                out[key], i = toks[i + 1], i + 2
            else:
                out[key], i = "true", i + 1
        else:
            i += 1
    return out


def generate_models_ini(
    output_path: Optional[Path] = None,
    workers: Optional[Dict[str, Dict[str, Any]]] = None,
    models_max: int = 1,
) -> str:
    """Router preset file: one section per worker. `models_max` is enforced by `router_argv`, never written here."""
    if models_max != 1:
        raise GpuLockError("only --models-max 1 is allowed on the 12 GB card (one heavy model at a time)")
    cfg = workers or DEFAULT_WORKERS
    lines = ["version = 1", ""]
    for name, w in cfg.items():
        lines.append(f"[{name}]")
        lines.append(f"model = {w['gguf_path']}")
        if w.get("mmproj_path"):
            lines.append(f"mmproj = {w['mmproj_path']}")
        args = _preset_args(w.get("args") or "")
        args.update(_preset_args(" ".join(w.get("extra_args") or [])))
        for k, v in sorted(args.items()):
            if k not in ("m", "model"):
                lines.append(f"{k} = {v}")
        lines.append("")
    content = "\n".join(lines)
    if output_path is not None:
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return content


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def introspect_llama_cli_flags(
    llama_server_path: Path,
    cache_dir: Optional[Path] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> List[str]:
    """Run `llama-server --help` and cache supported CLI flags by binary SHA-256 (a changed binary re-introspects)."""
    exe = Path(llama_server_path)
    if not exe.exists():
        raise FileNotFoundError(f"llama-server not found: {exe}")
    bin_sha = _sha256_file(exe)
    cache_file = (cache_dir or exe.parent) / f".llama_flags_{bin_sha[:12]}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            if data.get("sha256") == bin_sha and data.get("flags"):
                return list(data["flags"])
        except ValueError:
            pass  # corrupt cache: fall through and rebuild it from --help (never trusted)

    run = runner or subprocess.run
    proc = run([str(exe), "--help"], capture_output=True, text=True, timeout=30, check=False)
    help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    flags = sorted({tok.rstrip(",") for tok in help_text.split() if tok.startswith("--")})
    if not flags:
        raise GpuLockError(f"`{exe} --help` produced no flags; refusing to cache an empty set")
    tmp = cache_file.with_name(cache_file.name + ".tmp")
    tmp.write_text(json.dumps({"sha256": bin_sha, "flags": flags}, indent=2), encoding="utf-8")
    os.replace(tmp, cache_file)
    return flags


def router_argv(llama_server_path: Path, ini_path: Path, port: int = 8080, cache_dir: Optional[Path] = None) -> List[str]:
    """argv for ONE router process with `--models-max 1`. Loud if this binary lacks router mode (flags are introspected, not assumed)."""
    flags = introspect_llama_cli_flags(llama_server_path, cache_dir=cache_dir)
    missing = [f for f in ROUTER_REQUIRED_FLAGS if f not in flags]
    if missing:
        raise GpuLockError(f"{llama_server_path} has no router mode (missing {missing}); update llama.cpp")
    return [str(llama_server_path), "--models-preset", str(ini_path), "--models-max", "1", "--port", str(port)]


def probe_worker_health(url: str, timeout: float = 2.0) -> WorkerHealth:
    """3-state probe: no answer (000) -> OFFLINE, 503 -> WARMING, 200 -> READY. Any other status raises (neither up nor down)."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return WorkerHealth.WORKER_READY
            raise GpuLockError(f"unexpected health status {resp.status} from {url}")
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return WorkerHealth.WORKER_WARMING
        raise GpuLockError(f"unexpected health status {e.code} from {url}") from None
    except (urllib.error.URLError, OSError):
        return WorkerHealth.WORKER_OFFLINE


def query_nvidia_vram_used_mb() -> int:
    """GPU VRAM used in MB via nvidia-smi. Loud if nvidia-smi is missing or unparseable: an unknown GPU is not a clear GPU."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15, check=True,
        )
        return int(proc.stdout.strip().splitlines()[0].strip())
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as e:
        raise GpuLockError(f"cannot read VRAM usage from nvidia-smi: {e}") from None


class GPULockManager:
    """Exclusive GPU_LOCK: CODER_8B / VISION_VLM / MC_CLIENT / RESIDENT_BRAIN_4B, one at a time.

    `free_fn` stops every llama-server (pass `model_registry.free_all_vram`); it is mandatory before any heavy state and runs BEFORE the
    nvidia-smi check for MC_CLIENT. `reclaim_fn` restarts the :8082 brain. With no hooks the manager is pure bookkeeping (tests).
    """

    def __init__(
        self,
        vram_threshold_mb: int = 800,
        free_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        reclaim_fn: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.state: GPULockState = GPULockState.RESIDENT_BRAIN_4B
        self.vram_threshold_mb = vram_threshold_mb
        self._free = free_fn
        self._reclaim = reclaim_fn

    def transition(self, target: GPULockState, vram_mb: Optional[int] = None) -> GPULockState:
        heavy = (GPULockState.CODER_8B, GPULockState.VISION_VLM, GPULockState.MC_CLIENT)
        if target in heavy and self.state in heavy and self.state != target:
            raise GpuLockError(f"GPU_LOCK held as {self.state.value}: reclaim the brain before {target.value}")
        if target in heavy and self._free is not None:
            rep = self._free()
            if not rep.get("ok"):
                raise GpuLockError(f"cannot enter {target.value}: free_all_vram() left the GPU busy: {rep}")
        if target == GPULockState.MC_CLIENT:
            used = vram_mb if vram_mb is not None else query_nvidia_vram_used_mb()
            if used >= self.vram_threshold_mb:
                raise GpuLockError(f"Cannot enter MC_CLIENT: VRAM used {used} MB >= {self.vram_threshold_mb} MB")
        self.state = target
        return self.state

    def reclaim_resident_brain(self, brain_url: str = "http://127.0.0.1:8082/health") -> Dict[str, Any]:
        """Auto-reclaim Cora's resident brain (:8082) after tests complete; a failed restart is raised, never hidden."""
        if self._reclaim is not None:
            self._reclaim()
        self.state = GPULockState.RESIDENT_BRAIN_4B
        health = probe_worker_health(brain_url)
        return {"state": self.state.value, "brain_health": health.value}
