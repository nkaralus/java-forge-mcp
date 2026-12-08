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
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SCHEMA = "forge-models/1"
VRAM_GIB = 12.0
RAM_GIB = 16
HEADROOM_GIB = 0.5
LLAMA_NAMES = frozenset({"llama-server.exe", "llama-server"})
INVOKEAI_URL = "http://127.0.0.1:9090"
TARGET = {"loader": "NeoForge", "minecraft": "1.21.1", "mappings": "Mojang", "java": 21}

# est_gib values are budgeting ESTIMATES (weights + KV cache), not measurements.
# Models are found under C:\ai-models (Qwen_Qwen3-8B-Q4_K_M.gguf, google_gemma-4-E2B-it-Q4_K_M.gguf) via the scan dirs; start_vram.ps1 reads the generated manifest.
def load_mode_args(llama: Optional[Path]) -> List[str]:
    """The flag that turns mmap off for THIS llama-server build: older builds take --no-mmap, newer ones replaced it with -lm/--load-mode none."""
    if llama is None or not llama.is_file():
        return ["--no-mmap"]
    try:
        help_text = subprocess.run([str(llama), "--help"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ["--no-mmap"]
    if "--no-mmap" in help_text:
        return ["--no-mmap"]
    if "--load-mode" in help_text:
        return ["-lm", "none"]
    return []


ROLE_SPECS: Dict[str, Dict[str, Any]] = {
    # Deep Thinker: Qwen 3 8B Q4_K_M (5.03 GB). It never runs next to Minecraft: it boots only after free_all_vram() (see VramLease.acquire).
    "coder": {"port": 8080, "model": "Qwen 3 8B Q4_K_M", "residency": "on_demand", "heavy": True, "est_gib": 7.0, "gated_by_free_all_vram": True,
              "role": "Deep Thinker / coder: GBNF/JSON slot filler for Java 21 / NeoForge 1.21.1 code (swapped in with free_all_vram())",
              "globs": ["qwen_qwen3-8b*.gguf", "qwen3-8b*.gguf", "qwen2.5-coder-14b*.gguf"], "fallback_globs": ["*coder*.gguf"], "ollama_tags": ["qwen2.5-coder:14b"]},
    # Planner & Teacher: Gemma 4 E2B Q4_K_M (3.46 GB), no system role, --no-mmap -c 2048 so :8081 + :8082 fit beside runClient.
    "eyes": {"port": 8081, "model": "Gemma 4 E2B Q4_K_M", "residency": "on_demand", "heavy": True, "est_gib": 4.5, "fold_system": True,
             "extra_args": ["--no-mmap", "-c", "2048"], "args": "--no-mmap -c 2048",
             "role": "Planner & Teacher (Art Director when a mmproj is installed): structured plans and defect cards",
             "globs": ["*gemma-4-e2b-it*q4_k_m*.gguf", "gemma-4-e4b-it*.gguf", "gemma-4*e4b*.gguf", "gemma4*e4b*.gguf"],
             "mmproj_globs": ["mmproj-gemma-4-e4b*.gguf", "gemma-4-e4b*mmproj*.gguf", "mmproj*gemma*4*e4b*.gguf"]},
    "brain": {"port": 8082, "model": "Qwen 3 4B Q6_K", "residency": "resident", "heavy": False, "est_gib": 3.3, "args": "-ngl 99 -c 4096",
              "role": "resident in-mod brain / runtime step actuator (NPC/entity cognition) reached via TelemetryBridge.java",
              "globs": ["qwen_3_4b-q6_k*.gguf", "qwen3-4b*q6_k*.gguf", "qwen2.5-3b-instruct*.gguf"], "ollama_tags": ["qwen2.5:3b", "qwen2.5:3b-instruct"]},
    "image": {"ports": [8083, 9090], "model": "Z-Image-Turbo Q4_K", "residency": "on_demand", "heavy": True, "exclusive": True,
              "est_gib": 8.0, "backend_url": INVOKEAI_URL,
              "role": "local image generation; output is downscaled with Image.NEAREST to 16/32/64 px",
              "globs": ["z_image_turbo*.gguf"]},
}
HEALTH = {"coder": "http://127.0.0.1:8080/health", "eyes": "http://127.0.0.1:8081/health", "brain": "http://127.0.0.1:8082/health",
          "image": INVOKEAI_URL + "/api/v1/app/version"}

VOICE_MODELS: Dict[str, Dict[str, Any]] = {
    "stt": {
        "engine": "faster-whisper",
        "device": "cpu",
        "compute_type": "int8",
        "est_gib": 0.0,
        "default_path": r"C:\Users\Nkara\ai-models\voice\stt\faster-whisper-base.en",
    },
    "tts": {
        "engine": "piper-tts",
        "device": "cpu",
        "est_gib": 0.0,
        "default_path": r"C:\Users\Nkara\ai-models\voice\tts\en\en_US\amy\medium\en_US-amy-medium.onnx",
    },
}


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


KNOWN_DRIVE_DIRS = ("ai-models", "mule_models", "InvokeAI", "models", "ComfyUI", "stable-diffusion-webui", "stable-diffusion-webui-forge", "Forge",
                    "sd-webui-forge", "Automatic1111", "llama.cpp", "LLM", "AI")
KNOWN_HOME_DIRS = (".ollama/models", ".cache/huggingface/hub", ".cache/lm-studio/models", "invokeai", "InvokeAI", "ComfyUI",
                   "stable-diffusion-webui", "ai-toolkit", "llama.cpp", "bedrock-settlement-runtime/tools/models", "mule-protocol/models")
DEEP_SKIP = frozenset({"windows", "winsxs", "$recycle.bin", "system volume information", "node_modules", "site-packages", ".git",
                       "program files", "program files (x86)", "programdata", "inetpub", "xboxgames", "appdata"})
BIG_EXT = frozenset({".bin", ".pt", ".pth"})
WEIGHT_EXT = frozenset({".gguf", ".safetensors", ".ckpt"})
BIG_BYTES = 100 * 2**20


def windows_drives() -> List[Path]:
    """Every existing drive root (C:, D:, E:, ...) on Windows; [/] elsewhere."""
    if os.name != "nt":
        return [Path("/")]
    import string
    return [Path(f"{c}:\\") for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]


def search_dirs(home: Path, env: Optional[Dict[str, str]] = None, extra: Iterable[Path] = (),
                drive_root: Optional[Path] = None) -> List[Path]:
    """Known model locations on EVERY drive (or only `drive_root`, for tests), plus Ollama / HuggingFace / InvokeAI under home."""
    env = dict(os.environ) if env is None else env
    roots = [drive_root] if drive_root else windows_drives()
    c: List[Path] = []
    for k in ("FORGE_MODELS_DIR", "BEDROCK_FORGE_MODELS_DIR", "FORGE_MULE_MODELS_DIR", "BEDROCK_FORGE_INVOKEAI_MODELS_DIR", "OLLAMA_MODELS"):
        if env.get(k):
            c.append(Path(env[k]))
    if env.get("HF_HOME"):
        c.append(Path(env["HF_HOME"]) / "hub")
    c += [home / Path(*d.split("/")) for d in KNOWN_HOME_DIRS]
    for r in roots:
        c += [r / d for d in KNOWN_DRIVE_DIRS]
    mnt = Path("/mnt")
    if os.name != "nt" and mnt.is_dir():                                   # Ubuntu dual boot: Windows profile mounted under /mnt/<drive>
        for drive in sorted(mnt.glob("[a-z]")):
            for user in sorted((drive / "Users").glob("*")) if (drive / "Users").is_dir() else []:
                c += [user / Path(*d.split("/")) for d in KNOWN_HOME_DIRS]
            c += [drive / d for d in KNOWN_DRIVE_DIRS]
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
    for sub in (("bedrock-settlement-runtime", "tools", "llama_vk"), ("mule-protocol", "llama_vk"), ("mule-protocol", "bridge", "llama_vk"),
                ("mule-protocol", "tools", "llama_vk"), ("llama.cpp", "build", "bin"), ("llama.cpp",)):
        c.append(home.joinpath(*sub, exe))
    return c


def deep_walk(roots: Iterable[Path], skip: frozenset = DEEP_SKIP) -> Iterable[Path]:
    """Opt-in full-drive walk (several minutes on a big drive). Never follows junctions; skips system and package trees."""
    stack = [str(r) for r in roots]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name.lower() not in skip and not (hasattr(e, "is_junction") and e.is_junction()):
                                stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            yield Path(e.path)
                    except OSError:
                        continue
        except OSError:
            continue


def classify(path: Path) -> str:
    """Heuristic kind from file name and parent folders. Not a guarantee: it never decides a role binding by itself."""
    n, full, ext = path.name.lower(), str(path).lower().replace("\\", "/"), path.suffix.lower()
    if "mmproj" in n or n.endswith("-mmproj.gguf"):
        return "vision_projector"
    if ext == ".gguf":
        if "z_image" in n or "flux" in n or "sdxl" in n:
            return "image_diffusion"
        if n.startswith("qwen_3") or "text_encoder" in full or "t5" in n:
            return "text_encoder"
        return "llm"
    if "lora" in n or "adapter" in n:
        return "lora"
    if "controlnet" in n or "controlnet" in full:
        return "controlnet"
    if n.startswith("ae.") or "vae" in n or "/vae/" in full:
        return "vae"
    if "text_encoder" in full or "text_encoder" in n:
        return "text_encoder"
    if any(k in full for k in ("gemma", "qwen", "llama", "mistral", "phi-")):
        return "llm_hf_not_gguf"
    if any(k in full for k in ("flux", "z-image", "z_image", "diffusion_pytorch_model", "stable-diffusion", "sdxl")):
        return "image_checkpoint"
    return "other"


def scan_weights(dirs: Iterable[Path], extra_files: Iterable[Path] = ()) -> Dict[str, Any]:
    """Every .gguf / .safetensors / .ckpt, plus .bin/.pt/.pth over 100 MB. Returns entries and (legacy keys) ggufs / safetensors."""
    entries: List[Dict[str, Any]] = []
    seen = set()

    def add(f: Path) -> None:
        ext = f.suffix.lower()
        try:
            size = f.stat().st_size
        except OSError:
            return
        if ext in WEIGHT_EXT or (ext in BIG_EXT and size > BIG_BYTES):
            k = os.path.normcase(str(f))
            if k not in seen:
                seen.add(k)
                entries.append({"path": str(f), "gb": round(size / 2**30, 3), "format": ext.lstrip("."), "kind": classify(f)})
    for d in dirs:
        for f in d.rglob("*"):
            if f.is_file():
                add(f)
    for f in extra_files:
        add(f)
    ggufs = [Path(e["path"]) for e in entries if e["format"] == "gguf"]
    other: Dict[str, Dict[str, Any]] = {}
    for e in entries:
        if e["format"] != "gguf":
            top = str(Path(e["path"]).parent)
            o = other.setdefault(top, {"files": 0, "gib": 0.0})
            o["files"] += 1
            o["gib"] = round(o["gib"] + e["gb"], 2)
    return {"entries": entries, "ggufs": ggufs, "safetensors": other}


def scan_ollama(models_dirs: Iterable[Path]) -> List[Dict[str, Any]]:
    """Parse Ollama manifests (both `manifests/registry.ollama.ai` and `manifests-v2/ollama.com` layouts). A manifest without its
    blob is MANIFEST_ONLY: the model was never fully pulled or the blob was deleted."""
    out: List[Dict[str, Any]] = []
    for md in models_dirs:
        if md.name != "models" and (md / "models").is_dir():
            md = md / "models"
        for mf in list(md.glob("manifests*/**/*")):
            if not mf.is_file():
                continue
            try:
                man = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(man, dict) or "layers" not in man:
                continue
            model = next((l for l in man["layers"] if str(l.get("mediaType", "")).endswith("image.model")), None)
            if not model:
                continue
            blob = md / "blobs" / str(model.get("digest", "")).replace(":", "-")
            out.append({"name": f"{mf.parent.name}:{mf.name}", "manifest": str(mf), "blob": str(blob),
                        "status": "PRESENT" if blob.is_file() else "MANIFEST_ONLY",
                        "gb": round(blob.stat().st_size / 2**30, 3) if blob.is_file() else round(model.get("size", 0) / 2**30, 3)})
    return out


def scan_image_installs(roots: Iterable[Path], home: Path) -> List[Dict[str, Any]]:
    """InvokeAI / ComfyUI / A1111 / Forge installs. Drive-root installs are listed first."""
    found: List[Dict[str, Any]] = []
    cands: List[Path] = []
    for r in roots:
        cands += [r / n for n in ("InvokeAI", "ComfyUI", "stable-diffusion-webui", "stable-diffusion-webui-forge", "Forge")]
    cands += [home / n for n in ("invokeai", "InvokeAI", "ComfyUI", "stable-diffusion-webui", "stable-diffusion-webui-forge")]
    seen = set()
    for d in cands:
        k = os.path.normcase(str(d))
        if k in seen or not d.is_dir():
            continue
        seen.add(k)
        launcher = next((str(p) for p in (d / ".venv" / "Scripts" / "invokeai-web.exe", d / ".venv" / "bin" / "invokeai-web") if p.is_file()), None)
        if (d / "invokeai.yaml").is_file() or launcher or (d / "databases" / "invokeai.db").is_file():
            ver = next((p.name[len("invokeai-"):-len(".dist-info")] for p in (d / ".venv" / "Lib" / "site-packages").glob("invokeai-*.dist-info")), None) \
                if (d / ".venv" / "Lib" / "site-packages").is_dir() else None
            found.append({"kind": "invokeai", "root": str(d), "launcher": launcher, "version": ver, "api": INVOKEAI_URL})
        elif (d / "main.py").is_file() and (d / "comfy").is_dir():
            found.append({"kind": "comfyui", "root": str(d), "launcher": str(d / "main.py"), "api": "http://127.0.0.1:8188"})
        elif (d / "webui.py").is_file():
            found.append({"kind": "forge" if (d / "modules_forge").is_dir() else "automatic1111", "root": str(d),
                          "launcher": str(d / "webui.bat"), "api": "http://127.0.0.1:7860"})
    return found


def scan_binaries(home: Path, env: Optional[Dict[str, str]] = None, extra_files: Iterable[Path] = ()) -> Dict[str, Any]:
    import shutil
    real = env is None
    env = dict(os.environ) if env is None else env
    exe = (lambda n: n + (".exe" if os.name == "nt" else ""))
    la = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else home / "AppData" / "Local"
    ollama_c = [la / "Programs" / "Ollama" / exe("ollama"), Path(env.get("ProgramFiles", "C:\\Program Files")) / "Ollama" / exe("ollama")]
    llama = next((p for p in llama_candidates(home, env) if p.is_file()), None)
    ollama = next((p for p in ollama_c if p.is_file()), None)
    for f in extra_files:
        if f.name.lower() in LLAMA_NAMES and llama is None:
            llama = f
        elif f.name.lower() in ("ollama.exe", "ollama") and ollama is None:
            ollama = f
    if real:
        llama = llama or (Path(w) if (w := shutil.which(exe("llama-server"))) else None)
        ollama = ollama or (Path(w) if (w := shutil.which(exe("ollama"))) else None)
    py = {"installed": False}
    try:
        import importlib.util
        spec = importlib.util.find_spec("llama_cpp") if real else None
        if spec and spec.origin:
            lib = Path(spec.origin).parent / "lib"
            dll = [p for p in lib.glob("llama.*") if p.suffix in (".dll", ".so", ".dylib")] if lib.is_dir() else []
            py = {"installed": True, "path": str(Path(spec.origin).parent), "native_library_present": bool(dll)}
    except Exception:                                                     # noqa: BLE001  broken installs must not stop the scan
        pass
    return {"llama_server": str(llama) if llama else None, "ollama": str(ollama) if ollama else None, "llama_cpp_python": py}


def _match_globs(globs: Iterable[str], paths: Iterable[Path]) -> Optional[Path]:
    gl = [g.lower() for g in globs]
    paths = list(paths)
    for g in gl:                                                       # the globs are in priority order: the newest model first
        hits = sorted(p for p in paths if fnmatch.fnmatch(p.name.lower(), g))
        if hits:
            return hits[0]
    return None


def match_role(role: str, ggufs: Iterable[Path]) -> Optional[Path]:
    ggufs = [p for p in ggufs if "mmproj" not in p.name.lower()]
    return _match_globs(ROLE_SPECS[role]["globs"], ggufs)


def dest_models_dir(home: Path) -> Path:
    """Where mule-protocol/bridge/start_vram.ps1 looks for models: <RuntimeDir>\\..\\models = bedrock-settlement-runtime/tools/models."""
    return home / "bedrock-settlement-runtime" / "tools" / "models"


GH_LLAMA = "https://github.com/ggml-org/llama.cpp/releases/download/b13056/llama-b13056-bin-win-vulkan-x64.zip"   # verified 2026-12-07
HF = "https://huggingface.co/{repo}/resolve/main/{file}"
ACQUIRE = {   # role -> [(repo, remote file, local file)]  (repos/files verified against the Hugging Face API on 2026-12-07)
    "coder": [("Qwen/Qwen2.5-Coder-14B-Instruct-GGUF", "qwen2.5-coder-14b-instruct-q4_k_m.gguf", "qwen2.5-coder-14b.gguf")],
    "eyes": [("ggml-org/gemma-4-E4B-it-GGUF", "gemma-4-E4B-it-Q4_0.gguf", "gemma-4-E4B-it-Q4_0.gguf"),
             ("ggml-org/gemma-4-E4B-it-GGUF", "mmproj-gemma-4-E4B-it-BF16.gguf", "mmproj-gemma-4-E4B-it-BF16.gguf")],
    "brain": [("Qwen/Qwen2.5-3B-Instruct-GGUF", "qwen2.5-3b-instruct-q4_k_m.gguf", "qwen2.5-3b-instruct-q4_k_m.gguf")],
}


def acquire_hints(role: str, home: Path) -> Dict[str, Any]:
    """One-line commands. `linux_copy` runs inside Ubuntu (Windows cannot read ext4); `download` runs in PowerShell/cmd."""
    dest = dest_models_dir(home)
    if role == "llama_server":
        run = dest.parent / "llama_vk"
        return {"download": f'if not exist "{run}" mkdir "{run}" & curl.exe -L -o "%TEMP%\\llama-vulkan.zip" {GH_LLAMA} && tar -xf "%TEMP%\\llama-vulkan.zip" -C "{run}"',
                "linux_copy": None,
                "note": "Run in cmd.exe. A Linux llama-server is an ELF binary and cannot run on Windows: only the GGUF files can be copied across. Vulkan build matches os_profile.py."}
    items = ACQUIRE[role]
    dl = " && ".join(f'curl.exe -L -o "{dest / local}" {HF.format(repo=r, file=f)}' for r, f, local in items)
    cp = " && ".join(
        f'cp "$(find / -xdev -iname \'{local.split(".gguf")[0].lower()}*.gguf\' -size +50M 2>/dev/null | head -1)" "/mnt/c/Users/{home.name}/bedrock-settlement-runtime/tools/models/{local}"'
        for _, _, local in items)
    return {"download": f'if not exist "{dest}" mkdir "{dest}" & ' + dl, "linux_copy": cp,
            "note": "download: run in cmd.exe. linux_copy is for the case the file only exists on the Ubuntu partition: it searches there and copies it onto the Windows drive. "
                    "Ubuntu mounts the Windows drive at /mnt/c (check with: ls /mnt/c/Users)."}


def discover(home: Optional[Path] = None, env: Optional[Dict[str, str]] = None, ops: Optional[ProcessOps] = None,
             os_profile: Optional[Path] = None, extra_dirs: Iterable[Path] = (), drive_root: Optional[Path] = None,
             deep: bool = False) -> Dict[str, Any]:
    home = home or Path.home()
    ops = ops or ProcessOps()
    roots = [drive_root] if drive_root else windows_drives()
    dirs = search_dirs(home, env, extra_dirs, drive_root)
    deep_files: List[Path] = []
    if deep:
        deep_files = [f for f in deep_walk(roots) if f.suffix.lower() in WEIGHT_EXT | BIG_EXT or f.name.lower() in LLAMA_NAMES | {"ollama.exe"}]
    w = scan_weights(dirs, [f for f in deep_files if f.suffix.lower() in WEIGHT_EXT | BIG_EXT])
    oll = scan_ollama([d for d in dirs if d.name == "models" and ".ollama" in str(d)] or [home / ".ollama" / "models"])
    bins = scan_binaries(home, env, deep_files)
    installs = scan_image_installs(roots, home)
    ggufs = list(w["ggufs"])
    llama = Path(bins["llama_server"]) if bins["llama_server"] else None
    workers: Dict[str, Any] = {}
    for role, spec in ROLE_SPECS.items():
        base = [p for p in ggufs if "mmproj" not in p.name.lower()]
        gguf = match_role(role, ggufs)
        if gguf is None:                                                  # an Ollama blob IS a GGUF: bind it through its manifest tag
            tags = [t.lower() for t in spec.get("ollama_tags", [])]
            gguf = next((Path(o["blob"]) for o in oll if o["status"] == "PRESENT" and o["name"].lower().split(":", 1)[0].rsplit("/", 1)[-1] + ":" + o["name"].split(":", 1)[1].lower() in tags), None)
        fallback = False
        if gguf is None and spec.get("fallback_globs"):
            hits = sorted((p for p in base if any(fnmatch.fnmatch(p.name.lower(), g) for g in spec["fallback_globs"])),
                          key=lambda p: p.stat().st_size, reverse=True)
            gguf, fallback = (hits[0], True) if hits else (None, False)
        entry = {k: v for k, v in spec.items() if k not in ("globs", "fallback_globs", "mmproj_globs", "ollama_tags")}
        if role == "image":
            pref = [Path(i["root"]) for i in installs if i["kind"] == "invokeai"]
            cands = sorted((p for p in base if fnmatch.fnmatch(p.name.lower(), spec["globs"][0].lower())),
                           key=lambda p: next((k for k, r in enumerate(pref) if str(r).lower() in str(p).lower()), 99))
            gguf = cands[0] if cands else None
            entry["installs"] = installs
            entry["checkpoints"] = [e["path"] for e in w["entries"] if e["kind"] in ("image_diffusion", "image_checkpoint")]
            entry["loras"] = [e["path"] for e in w["entries"] if e["kind"] == "lora"]
            entry["controlnets"] = [e["path"] for e in w["entries"] if e["kind"] == "controlnet"]
            entry["text_encoders"] = [e["path"] for e in w["entries"] if e["kind"] == "text_encoder" and e["format"] == "gguf"]
            entry["vaes"] = [e["path"] for e in w["entries"] if e["kind"] == "vae"]
        status = "FOUND" if gguf else "MISSING"
        if role == "eyes":
            lm = load_mode_args(llama)                                    # --no-mmap on old builds, -lm none on new ones (the build in use rejects --no-mmap)
            entry["extra_args"] = lm + ["-c", "2048"]
            entry["args"] = " ".join(entry["extra_args"])
            mm = _match_globs(spec["mmproj_globs"], [p for p in ggufs if "mmproj" in p.name.lower()])
            entry.update(mmproj_path=str(mm) if mm else None)
            status = "FOUND" if gguf and mm else ("PARTIAL" if gguf or mm else "MISSING")
            if gguf and not mm and "e2b" in gguf.name.lower():          # Gemma 4 E2B is the text planner / teacher: a mmproj is optional
                status = "FOUND"
                entry["vision"] = False
        entry.update(gguf=(gguf.name if gguf else spec["globs"][0]), gguf_path=str(gguf) if gguf else None, status=status,
                     up=ops.http("GET", HEALTH[role], 1.0) is not None)
        if fallback:
            entry["fallback"] = f"no {spec['globs'][0]}: using the largest *coder* GGUF found"
        if gguf:
            entry["size_gib"] = round(gguf.stat().st_size / 2**30, 2)
        if status != "FOUND" and role in ACQUIRE:
            entry["acquire"] = acquire_hints(role, home)
        workers[role] = entry
    hints = parse_os_profile(os_profile or home / "bedrock-forge-mcp" / "src" / "bedrock_forge_mcp" / "os_profile.py")
    drift = []
    if hints.get("worker_ports") and set(hints["worker_ports"]) != {8080, 8081, 8082}:
        drift.append(f"os_profile.py WORKER_PORTS is {sorted(hints['worker_ports'])}, expected [8080, 8081, 8082]")
    dupes: Dict[str, List[str]] = {}
    for e in w["entries"]:
        dupes.setdefault(f"{Path(e['path']).name}|{e['gb']}", []).append(e["path"])
    ls = {"status": "FOUND" if llama else "MISSING", "path": str(llama) if llama else None, "args": "-ngl 99"}
    if not llama:
        ls["acquire"] = acquire_hints("llama_server", home)
    return {
        "schema": SCHEMA, "generated": time.strftime("%Y-%m-%d"), "shared_by": ["bedrock-forge-mcp", "java-forge-mcp"],
        "target": TARGET,
        "gpu": {"device": "NVIDIA RTX 5070", "vram_gib": VRAM_GIB, "ram_gib": RAM_GIB, "headroom_gib": HEADROOM_GIB,
                "lease_rule": {"one_heavy_model_at_a_time": True, "before_minecraft_runClient": "free_all_vram()",
                               "after_playtest": "reclaim the :8082 brain only",
                               "image_gen_vs_llama": "the image model never shares the GPU with any llama-server"}},
        "scan": {"drives": [str(r) for r in roots], "deep": deep, "dirs": [str(d) for d in dirs],
                 "not_scannable": "native Linux (ext4) partitions: Windows cannot read them and WSL is not installed; run the linux_copy hints inside Ubuntu"},
        "llama_server": ls,
        "ollama": {"binary": bins["ollama"], "models": oll},
        "python_bindings": {"llama_cpp_python": bins["llama_cpp_python"]},
        "search_dirs": [str(d) for d in dirs],
        "workers": workers,
        "inventory": w["entries"],
        "duplicates": {k.split("|")[0]: v for k, v in dupes.items() if len(v) > 1},
        "other_weights": w["safetensors"],
        "services": {"mule_rag": {"url": "http://127.0.0.1:8765"}, "invokeai": {"url": INVOKEAI_URL}},
        "os_profile_hints": {**hints, "drift": drift},
    }


def format_inventory(m: Dict[str, Any]) -> str:
    """Plain-text inventory table: kind, format, GB, full path (shards of one folder are summarised on one line)."""
    rows: List[Tuple[str, str, str, str]] = []
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for e in m["inventory"]:
        groups.setdefault((str(Path(e["path"]).parent), e["format"], e["kind"]), []).append(e)
    for (parent, fmt, kind), es in groups.items():
        if len(es) >= 5:
            rows.append((kind, fmt, f"{sum(x['gb'] for x in es):.2f}", f"{parent}\\  ({len(es)} files)"))
        else:
            rows += [(kind, fmt, f"{x['gb']:.2f}", x["path"]) for x in es]
    bins = [("binary", "exe", "-", m["llama_server"]["path"] or "llama-server: MISSING"),
            ("binary", "exe", "-", m["ollama"]["binary"] or "ollama: MISSING")]
    for i in m["workers"]["image"].get("installs", []):
        bins.append((i["kind"], "install", "-", f"{i['root']}  (v{i.get('version') or '?'}, launcher: {i.get('launcher') or 'none'})"))
    for o in m["ollama"]["models"]:
        bins.append(("ollama", o["status"], f"{o['gb']:.2f}", o["name"] + (" (blob missing)" if o["status"] != "PRESENT" else "")))
    rows = sorted(rows, key=lambda r: (r[0], r[3])) + bins
    w0 = max(len(r[0]) for r in rows)
    return "\n".join(f"{r[0]:<{w0}}  {r[1]:<13}  {r[2]:>7}  {r[3]}" for r in rows)


def template() -> Dict[str, Any]:
    """Sanitized public template built from ROLE_SPECS only: no discovery data, so no local path can leak."""
    workers: Dict[str, Any] = {}
    for role, spec in ROLE_SPECS.items():
        e = {k: v for k, v in spec.items() if k not in ("globs", "fallback_globs", "mmproj_globs", "ollama_tags", "est_gib")}
        if role in ACQUIRE:
            e["gguf_path"] = "${MODELS_DIR}/" + ACQUIRE[role][0][2]
        workers[role] = e
    workers["eyes"]["mmproj_path"] = "${MODELS_DIR}/" + ACQUIRE["eyes"][1][2]
    workers["image"]["installs"] = [{"kind": "invokeai", "root": "${INVOKEAI_ROOT}", "api": INVOKEAI_URL}]
    workers["image"]["gguf_path"] = "${INVOKEAI_ROOT}/models/<id>/z_image_turbo-Q4_K.gguf"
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
        self.gpu_clear = False            # True only right after a successful free_all(); consumed by the next acquire

    def free_all(self, ops: Optional[ProcessOps] = None) -> Dict[str, Any]:
        """free_all_vram() and, when it worked, forget every hold: the GPU really is empty."""
        rep = free_all_vram(ops)
        if rep["ok"]:
            self.held.clear()
            self.gpu_clear = True
        return rep

    @property
    def used(self) -> float:
        return sum(self.held.values())

    def acquire(self, role: str, ops: Optional[ProcessOps] = None) -> None:
        if role not in ROLE_SPECS:
            raise LeaseError(f"unknown role {role!r}")
        if role in self.held:
            return
        spec = ROLE_SPECS[role]
        if spec.get("gated_by_free_all_vram"):                       # Qwen 3 8B: only on an empty GPU, never beside Minecraft
            if not self.gpu_clear or self.held:
                raise LeaseError(f"{role} boots only straight after a successful free_all_vram() (held: {sorted(self.held)})")
            if any(n.lower() in ("minecraft.windows.exe", "javaw.exe") for n in (ops or ProcessOps()).names()):
                raise LeaseError(f"{role} must never run beside Minecraft: close runClient first")
        self.gpu_clear = False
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
        argv = [ls["path"], "-m", brain["gguf_path"], "--port", "8082"] + (brain.get("args") or ls.get("args", "-ngl 99")).split()
        ops.spawn(argv)
        return argv


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="write the manifest (existing file is kept as .bak)")
    ap.add_argument("--template", metavar="PATH", help="also write the sanitized template here")
    ap.add_argument("--inventory", action="store_true", help="print the inventory table (kind, format, GB, full path)")
    ap.add_argument("--deep", action="store_true", help="also walk every drive (minutes); default checks the known model folders on every drive")
    a = ap.parse_args(argv)
    m = discover(deep=a.deep)
    if a.write:
        p = manifest_path()
        write_json_atomic(p, m, backup=True)
        print(f"wrote {p}")
    elif a.inventory:
        print(format_inventory(m))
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
