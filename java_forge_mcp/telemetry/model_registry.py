"""Shared model vault and 12 GB VRAM lease manager (Phase 1).

Discovers the local llama-server workers and image weights, writes the cross-repo manifest (default ~/.forge_models.json,
override FORGE_MODELS_JSON) and a sanitized public template. Nothing is guessed: a role whose GGUF is not on disk is
reported MISSING with a null path. Windows 11 and Ubuntu (dual boot, /mnt/c/Users/*) are both searched.

os_profile.py of bedrock-forge-mcp is only READ as text (never imported, never modified) for drift hints.

CLI: python -m java_forge_mcp.telemetry.model_registry [--write] [--template docs/model_registry.template.json] [--force]
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

SCHEMA = "forge-models/1"
VRAM_GIB = 12.0
RAM_GIB = 16
HEADROOM_GIB = 0.5
LLAMA_NAMES = frozenset({"llama-server.exe", "llama-server"})
INVOKEAI_URL = "http://127.0.0.1:9090"
TARGET = {"loader": "NeoForge", "minecraft": "1.21.1", "mappings": "Mojang", "java": 21}

# est_gib values are budgeting ESTIMATES (weights + KV cache), not measurements.
ROLE_SPECS: Dict[str, Dict[str, Any]] = {
    "coder": {"port": 8080, "model": "Qwen 2.5 Coder 14B Instruct", "residency": "on_demand", "heavy": True, "est_gib": 9.0,
              "role": "mule-protocol GBNF/JSON slot filler for Java 21 / NeoForge 1.21.1 code",
              "globs": ["qwen2.5-coder-14b*.gguf"]},
    "eyes": {"port": 8081, "model": "Gemma 4 Vision", "residency": "on_demand", "heavy": True, "est_gib": 5.5, "fold_system": True,
             "role": "Art Director: structured defect cards from Blender Workbench wireframes and textures",
             "globs": ["gemma-4*.gguf", "gemma4*.gguf", "*gemma*e4b*.gguf"]},
    "brain": {"port": 8082, "model": "Qwen 2.5 3B Instruct Q4_K_M", "residency": "resident", "heavy": False, "est_gib": 2.5,
              "role": "resident ~2.5 GB in-mod brain (NPC/entity cognition) reached via TelemetryBridge.java",
              "globs": ["qwen2.5-3b-instruct*.gguf"]},
    "image": {"ports": [8083, 9090], "model": "Z-Image-Turbo Q4_K", "residency": "on_demand", "heavy": True, "exclusive": True,
              "est_gib": 8.0, "backend_url": INVOKEAI_URL,
              "role": "local image generation; output is downscaled with Image.NEAREST to 16/32/64 px",
              "globs": ["z_image_turbo*.gguf"]},
}
HEALTH = {"coder": "http://127.0.0.1:8080/health", "eyes": "http://127.0.0.1:8081/health", "brain": "http://127.0.0.1:8082/health",
          "image": INVOKEAI_URL + "/api/v1/app/version"}


class LeaseError(RuntimeError):
    """Raised loudly when the VRAM rule cannot be satisfied."""


# ----------------------------------------------------------------------------- process / http seam (injectable in tests)
class ProcessOps:
    def names(self) -> List[str]:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20).stdout
            return [line.split('","')[0].strip('"') for line in out.splitlines() if line.strip()]
        out = subprocess.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=20).stdout
        return [x.strip() for x in out.splitlines() if x.strip()]

    def kill(self, name: str) -> None:
        argv = ["taskkill", "/IM", name, "/F"] if os.name == "nt" else ["pkill", "-x", name]
        subprocess.run(argv, capture_output=True, timeout=20)

    def http(self, method: str, url: str, timeout: float = 1.0) -> Optional[int]:
        req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def spawn(self, argv: List[str]) -> None:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ----------------------------------------------------------------------------- discovery
def parse_os_profile(path: Path) -> Dict[str, Any]:
    """Read-only text scan of bedrock-forge-mcp's os_profile.py for drift hints."""
    hints: Dict[str, Any] = {"path": str(path), "found": path.is_file()}
    if not hints["found"]:
        return hints
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^WORKER_PORTS\s*=\s*\{(.*?)\}", text, re.M | re.S)
    if m:
        hints["worker_ports"] = {int(p): d for p, d in re.findall(r"(\d{4})\s*:\s*\"([^\"]+)\"", m.group(1))}
    m = re.search(r"^GGUF_ROUTER\s*=\s*\"([^\"]+)\"", text, re.M)
    if m:
        hints["gguf_router"] = m.group(1)
    m = re.search(r"^INVOKEAI_URL\s*=\s*\"([^\"]+)\"", text, re.M)
    if m:
        hints["invokeai_url"] = m.group(1)
    return hints


def search_dirs(home: Path, env: Optional[Dict[str, str]] = None, extra: Iterable[Path] = (),
                drive_root: Optional[Path] = None) -> List[Path]:
    env = dict(os.environ) if env is None else env
    root = drive_root or Path(home.anchor or "/")
    c: List[Path] = []
    for k in ("FORGE_MODELS_DIR", "BEDROCK_FORGE_MODELS_DIR", "FORGE_MULE_MODELS_DIR", "BEDROCK_FORGE_INVOKEAI_MODELS_DIR"):
        if env.get(k):
            c.append(Path(env[k]))
    c += [home / "bedrock-settlement-runtime" / "tools" / "models", home / "mule-protocol" / "models",
          root / "mule_models", home / "invokeai" / "models", home / "InvokeAI" / "models", root / "InvokeAI" / "models"]
    mnt = Path("/mnt")
    if os.name != "nt" and mnt.is_dir():                                   # Ubuntu dual boot: Windows profile mounted under /mnt/<drive>
        for drive in sorted(mnt.glob("[a-z]")):
            for user in sorted((drive / "Users").glob("*")) if (drive / "Users").is_dir() else []:
                c += [user / "bedrock-settlement-runtime" / "tools" / "models", user / "invokeai" / "models", drive / "mule_models"]
    c += list(extra)
    seen, out = set(), []
    for p in c:
        k = os.path.normcase(str(p))
        if k not in seen and p.is_dir():
            seen.add(k)
            out.append(p)
    return out


def llama_candidates(home: Path, env: Optional[Dict[str, str]] = None) -> List[Path]:
    env = dict(os.environ) if env is None else env
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    c = [Path(env["LLAMA_SERVER_BIN"])] if env.get("LLAMA_SERVER_BIN") else []
    for sub in (("mule-protocol", "llama_vk"), ("mule-protocol", "bridge", "llama_vk"), ("mule-protocol", "tools", "llama_vk"),
                ("bedrock-settlement-runtime", "tools", "llama_vk"), ("llama.cpp", "build", "bin")):
        c.append(home.joinpath(*sub, exe))
    return c


def scan_weights(dirs: Iterable[Path]) -> Dict[str, Any]:
    ggufs: List[Path] = []
    other: Dict[str, Dict[str, Any]] = {}
    for d in dirs:
        for f in d.rglob("*"):
            if f.suffix.lower() == ".gguf" and f.is_file():
                ggufs.append(f)
            elif f.suffix.lower() == ".safetensors" and f.is_file():
                top = d / f.relative_to(d).parts[0] if len(f.relative_to(d).parts) > 1 else d
                e = other.setdefault(str(top), {"files": 0, "gib": 0.0})
                e["files"] += 1
                e["gib"] = round(e["gib"] + f.stat().st_size / 2**30, 2)
    return {"ggufs": ggufs, "safetensors": other}


def match_role(role: str, ggufs: Iterable[Path]) -> Optional[Path]:
    globs = [g.lower() for g in ROLE_SPECS[role]["globs"]]
    hits = sorted(p for p in ggufs if any(fnmatch.fnmatch(p.name.lower(), g) for g in globs))
    return hits[0] if hits else None


def discover(home: Optional[Path] = None, env: Optional[Dict[str, str]] = None, ops: Optional[ProcessOps] = None,
             os_profile: Optional[Path] = None, extra_dirs: Iterable[Path] = (), drive_root: Optional[Path] = None) -> Dict[str, Any]:
    home = home or Path.home()
    ops = ops or ProcessOps()
    dirs = search_dirs(home, env, extra_dirs, drive_root)
    w = scan_weights(dirs)
    llama = next((p for p in llama_candidates(home, env) if p.is_file()), None)
    if llama is None and env is None:                                    # PATH lookup only for the real environment
        import shutil
        found = shutil.which("llama-server.exe" if os.name == "nt" else "llama-server")
        llama = Path(found) if found else None
    workers: Dict[str, Any] = {}
    for role, spec in ROLE_SPECS.items():
        gguf = match_role(role, w["ggufs"])
        entry = {k: v for k, v in spec.items() if k != "globs"}
        entry.update(gguf=gguf.name if gguf else spec["globs"][0], gguf_path=str(gguf) if gguf else None,
                     status="FOUND" if gguf else "MISSING", up=ops.http("GET", HEALTH[role], 1.0) is not None)
        if gguf:
            entry["size_gib"] = round(gguf.stat().st_size / 2**30, 2)
        workers[role] = entry
    hints = parse_os_profile(os_profile or home / "bedrock-forge-mcp" / "src" / "bedrock_forge_mcp" / "os_profile.py")
    drift = []
    if hints.get("worker_ports") and set(hints["worker_ports"]) != {8080, 8081, 8082}:
        drift.append(f"os_profile.py WORKER_PORTS is {sorted(hints['worker_ports'])}, expected [8080, 8081, 8082]")
    return {
        "schema": SCHEMA, "generated": time.strftime("%Y-%m-%d"), "shared_by": ["bedrock-forge-mcp", "java-forge-mcp"],
        "target": TARGET,
        "gpu": {"device": "NVIDIA RTX 5070", "vram_gib": VRAM_GIB, "ram_gib": RAM_GIB, "headroom_gib": HEADROOM_GIB,
                "lease_rule": {"one_heavy_model_at_a_time": True, "before_minecraft_runClient": "free_all_vram()",
                               "after_playtest": "reclaim the :8082 brain only",
                               "image_gen_vs_llama": "the image model never shares the GPU with any llama-server"}},
        "llama_server": {"status": "FOUND" if llama else "MISSING", "path": str(llama) if llama else None, "args": "-ngl 99"},
        "search_dirs": [str(d) for d in dirs],
        "workers": workers,
        "other_weights": w["safetensors"],
        "services": {"mule_rag": {"url": "http://127.0.0.1:8765"}, "invokeai": {"url": INVOKEAI_URL}},
        "os_profile_hints": {**hints, "drift": drift},
    }


def template() -> Dict[str, Any]:
    """Sanitized public template built from ROLE_SPECS only: no discovery data, so no local path can leak."""
    workers: Dict[str, Any] = {}
    for role, spec in ROLE_SPECS.items():
        e = {k: v for k, v in spec.items() if k not in ("globs", "est_gib")}
        e["gguf_path"] = "${MODELS_DIR}/" + spec["globs"][0].replace("*", "<variant>")
        workers[role] = e
    workers["image"].pop("gguf_path")
    return {
        "schema": SCHEMA,
        "note": "Sanitized template. Copy to ~/.forge_models.json (or set FORGE_MODELS_JSON) or let `python -m java_forge_mcp.telemetry.model_registry --write` "
                "generate it. Never commit real paths.",
        "target": TARGET,
        "gpu": {"vram_gib": VRAM_GIB, "ram_gib": RAM_GIB,
                "lease_rule": {"one_heavy_model_at_a_time": True, "before_minecraft_runClient": "free_all_vram()",
                               "after_playtest": "reclaim the :8082 brain only"}},
        "llama_server": {"path": "${LLAMA_SERVER_BIN}", "args": "-ngl 99"},
        "workers": workers,
        "services": {"mule_rag": {"url": "http://127.0.0.1:8765"}},
    }


def manifest_path(env: Optional[Dict[str, str]] = None) -> Path:
    env = os.environ if env is None else env
    return Path(env["FORGE_MODELS_JSON"]) if env.get("FORGE_MODELS_JSON") else Path.home() / ".forge_models.json"


def write_json_atomic(path: Path, data: Dict[str, Any], backup: bool = False) -> None:
    path = Path(path)
    if backup and path.is_file():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def load_manifest(path: Optional[Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else manifest_path()
    if not p.is_file():
        raise LeaseError(f"model manifest not found: {p} (run `python -m java_forge_mcp.telemetry.model_registry --write`)")
    d = json.loads(p.read_text(encoding="utf-8"))
    if d.get("schema") != SCHEMA:
        raise LeaseError(f"unsupported manifest schema {d.get('schema')!r}")
    return d


# ----------------------------------------------------------------------------- VRAM lease
def free_all_vram(ops: Optional[ProcessOps] = None, invokeai_url: str = INVOKEAI_URL) -> Dict[str, Any]:
    """Stop EVERY llama-server (exact process-name match) and empty InvokeAI's model cache if it is up."""
    ops = ops or ProcessOps()
    hit = [n for n in ops.names() if n.lower() in LLAMA_NAMES]
    for n in dict.fromkeys(hit):
        ops.kill(n)
    left = [n for n in ops.names() if n.lower() in LLAMA_NAMES]
    inv: Dict[str, Any] = {"running": False, "cache_emptied": False}
    if ops.http("GET", f"{invokeai_url}/api/v1/app/version", 1.0) == 200:
        inv["running"] = True
        code = ops.http("POST", f"{invokeai_url}/api/v2/models/empty_model_cache", 10.0)
        inv["cache_emptied"] = code is not None and 200 <= code < 300
        if not inv["cache_emptied"]:
            inv["error"] = f"empty_model_cache answered {code}"
    ok = not left and (not inv["running"] or inv["cache_emptied"])
    return {"ok": ok, "status": "FREE" if ok else "PARTIAL", "stopped": sorted(set(hit)), "still_running": left, "invokeai": inv,
            "minecraft_running": any(n.lower() in ("minecraft.windows.exe", "javaw.exe") for n in ops.names())}


def before_run_client(ops: Optional[ProcessOps] = None) -> Dict[str, Any]:
    """Mandatory before Minecraft runClient. Raises LeaseError if the GPU is not clear (never a silent pass)."""
    rep = free_all_vram(ops)
    if not rep["ok"]:
        raise LeaseError(f"VRAM not clear before runClient: {rep}")
    return rep


class VramLease:
    """Tracks which roles hold the 12 GB card. Pure bookkeeping: loading/unloading is done by the caller."""

    def __init__(self, vram_gib: float = VRAM_GIB, headroom_gib: float = HEADROOM_GIB):
        self.budget = vram_gib - headroom_gib
        self.held: Dict[str, float] = {}

    @property
    def used(self) -> float:
        return sum(self.held.values())

    def acquire(self, role: str) -> None:
        if role not in ROLE_SPECS:
            raise LeaseError(f"unknown role {role!r}")
        if role in self.held:
            return
        spec = ROLE_SPECS[role]
        if spec.get("exclusive") and self.held:
            raise LeaseError(f"{role} needs the whole GPU but {sorted(self.held)} hold it: free_all_vram() first")
        if "image" in self.held:
            raise LeaseError(f"image generation holds the GPU: release it before loading {role}")
        if spec["heavy"] and any(ROLE_SPECS[r]["heavy"] for r in self.held):
            raise LeaseError(f"one heavy model at a time: {sorted(self.held)} already held")
        if self.used + spec["est_gib"] > self.budget:
            raise LeaseError(f"{role} ({spec['est_gib']} GiB est.) would exceed the {self.budget} GiB budget (used {self.used})")
        self.held[role] = spec["est_gib"]

    def release(self, role: str) -> None:
        self.held.pop(role, None)

    def reclaim_brain(self, manifest: Dict[str, Any], ops: Optional[ProcessOps] = None) -> List[str]:
        """After a playtest: restart ONLY the :8082 brain. Loud if the llama-server or GGUF is missing."""
        ops = ops or ProcessOps()
        brain, ls = manifest["workers"]["brain"], manifest["llama_server"]
        if not ls.get("path") or not brain.get("gguf_path"):
            raise LeaseError("cannot reclaim :8082: llama-server or the 3B GGUF is MISSING in the manifest")
        self.acquire("brain")
        argv = [ls["path"], "-m", brain["gguf_path"], "--port", "8082"] + ls.get("args", "-ngl 99").split()
        ops.spawn(argv)
        return argv


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="write the manifest (existing file is kept as .bak)")
    ap.add_argument("--template", metavar="PATH", help="also write the sanitized template here")
    a = ap.parse_args(argv)
    m = discover()
    if a.write:
        p = manifest_path()
        write_json_atomic(p, m, backup=True)
        print(f"wrote {p}")
    elif not a.template:
        print(json.dumps(m, indent=2))
    if a.template:
        write_json_atomic(Path(a.template), template())
        print(f"wrote {a.template}")
    miss = [r for r, w in m["workers"].items() if w["status"] == "MISSING"]
    if miss or m["llama_server"]["status"] == "MISSING":
        print(f"WARNING: MISSING: {miss}{' + llama-server' if m['llama_server']['status'] == 'MISSING' else ''}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
