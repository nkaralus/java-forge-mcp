"""Unified llama-server Router Mode (models.ini), CLI flag introspection, 3-state probes, and GPU_LOCK."""

from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.error
import urllib.request
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional


class WorkerHealth(str, Enum):
    WORKER_OFFLINE = "WORKER_OFFLINE"
    WORKER_WARMING = "WORKER_WARMING"
    WORKER_READY = "WORKER_READY"


class GPULockState(str, Enum):
    CODER_8B = "CODER_8B"
    VISION_VLM = "VISION_VLM"
    MC_CLIENT = "MC_CLIENT"
    RESIDENT_BRAIN_4B = "RESIDENT_BRAIN_4B"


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


def generate_models_ini(
    output_path: Optional[Path] = None,
    workers: Optional[Dict[str, Dict[str, Any]]] = None,
    models_max: int = 1,
) -> str:
    """Generate llama-server Router Mode models.ini with --models-max 1."""
    cfg = workers or DEFAULT_WORKERS
    lines = [
        "[router]",
        f"models-max = {models_max}",
        "",
    ]
    for name, w in cfg.items():
        lines.append(f"[{name}]")
        lines.append(f"model = {w['gguf_path']}")
        if w.get("fold_system"):
            lines.append("fold-system = true")
        lines.append("")
    content = "\n".join(lines)
    if output_path is not None:
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return content


def introspect_llama_cli_flags(
    llama_server_path: Path,
    cache_dir: Optional[Path] = None,
) -> List[str]:
    """Run `llama-server --help` and cache supported CLI flags by binary SHA-256."""
    exe = Path(llama_server_path)
    if not exe.exists():
        raise FileNotFoundError(f"llama-server not found: {exe}")

    h = hashlib.sha256()
    with exe.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    bin_sha = h.hexdigest()

    cache_file = (cache_dir or exe.parent) / f".llama_flags_{bin_sha[:12]}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            if data.get("sha256") == bin_sha:
                return list(data.get("flags", []))
        except Exception:
            pass

    proc = subprocess.run(
        [str(exe), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    flags = sorted({tok for tok in help_text.split() if tok.startswith("--")})
    cache_file.write_text(
        json.dumps({"sha256": bin_sha, "flags": flags}, indent=2),
        encoding="utf-8",
    )
    return flags


def probe_worker_health(url: str, timeout: float = 2.0) -> WorkerHealth:
    """3-state health probe: WORKER_OFFLINE (000), WORKER_WARMING (503), WORKER_READY (200)."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return WorkerHealth.WORKER_READY
            if resp.status == 503:
                return WorkerHealth.WORKER_WARMING
            return WorkerHealth.WORKER_OFFLINE
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return WorkerHealth.WORKER_WARMING
        return WorkerHealth.WORKER_OFFLINE
    except Exception:
        return WorkerHealth.WORKER_OFFLINE


def query_nvidia_vram_used_mb() -> int:
    """Return GPU VRAM used in MB via nvidia-smi."""
    proc = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    first_line = proc.stdout.strip().splitlines()[0].strip()
    return int(first_line)


class GPULockManager:
    """Enforces exclusive GPU_LOCK states: CODER_8B -> VISION_VLM -> MC_CLIENT -> RESIDENT_BRAIN_4B."""

    def __init__(self, vram_threshold_mb: int = 800) -> None:
        self.state: GPULockState = GPULockState.RESIDENT_BRAIN_4B
        self.vram_threshold_mb = vram_threshold_mb

    def transition(self, target: GPULockState, vram_mb: Optional[int] = None) -> GPULockState:
        if target == GPULockState.MC_CLIENT:
            used = vram_mb if vram_mb is not None else query_nvidia_vram_used_mb()
            if used >= self.vram_threshold_mb:
                raise RuntimeError(
                    f"Cannot enter MC_CLIENT: VRAM used {used} MB >= {self.vram_threshold_mb} MB"
                )
        self.state = target
        return self.state

    def reclaim_resident_brain(self, brain_url: str = "http://127.0.0.1:8082/health") -> Dict[str, Any]:
        """Auto-reclaim Cora's resident brain (:8082) after tests complete."""
        self.state = GPULockState.RESIDENT_BRAIN_4B
        health = probe_worker_health(brain_url)
        return {"state": self.state.value, "brain_health": health.value}
