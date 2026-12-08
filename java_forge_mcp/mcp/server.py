"""java-forge-mcp stdio MCP server (Phase 2).

Exposes NeoForge 1.21.1 orchestration tools over stdio using `mcp.server.fastmcp.FastMCP`:
- `forge_compile_blueprint`
- `forge_inspect_mesh`
- `forge_generate_texture`
- `forge_run_gametest`
- `forge_vram_lease`
- `forge_get_grimoire`

Every write is gated through `ForgeBus` (`subnetbus_core.py`, `10.2.1.0/24`, `GI_1..GI_3`),
and `forge_run_gametest` calls `before_run_client()` (`free_all_vram()`) before Gradle.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp < 2.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from java_forge_mcp.harness.blueprint_compiler import (
    BlueprintError,
    load_catalog,
    to_ascii,
    to_mermaid,
    validate as validate_blueprint,
)
from java_forge_mcp.cascade.pipeline_fsm import forge_run_pipeline as _run_pipeline
from java_forge_mcp.harness.self_heal_loop import forge_and_heal
from java_forge_mcp.telemetry.model_registry import (
    VramLease,
    before_run_client,
    free_all_vram,
    load_manifest,
)
from java_forge_mcp.telemetry.router_gpu_lock import (
    generate_models_ini,
    probe_worker_health,
    router_argv,
    workers_from_manifest,
)
from java_forge_mcp.telemetry.subnetbus_core import ForgeBus
from java_forge_mcp.vision.cora_voice_bridge import CoraVoiceBridge
from java_forge_mcp.vision.gemma_auditor import audit_image
from java_forge_mcp.vision.render_som_multiview import SocketAnchor, render_som_multiview
from java_forge_mcp.vision.texture_pipeline import generate_texture

mcp = MCPServer("java-forge")


def _repo_root(repo_path: Optional[str] = None) -> Path:
    raw = repo_path or os.environ.get("JAVA_FORGE_REPO") or os.getcwd()
    return Path(raw).resolve()


def _gate_write(bus: ForgeBus, rel_path: str, op: str, frame_id: str) -> None:
    """Gate a file write through ForgeBus (MuleValidator + GI_1..GI_3 + TOCTOU)."""
    expect = bus.expected(frame_id=frame_id, op=op, target="%Repo")
    block = {
        "frame_id": expect["frame_id"],
        "subnet": expect["subnet"],
        "op": expect["op"],
        "target": expect["target"],
        "ref": expect["ref"],
    }
    verdict = bus.gate(block, paths=[rel_path], fs_op="write")
    if not bus.commit_still_valid(verdict):
        raise RuntimeError("TOCTOU: registry changed before commit")


@mcp.tool()
def forge_get_grimoire(category: Optional[str] = None) -> Dict[str, Any]:
    """Return the NeoForge 1.21.1 Grimoire node catalog (optionally filtered by category)."""
    cat = load_catalog()
    nodes = list(cat["nodes"].values())
    if category:
        nodes = [n for n in nodes if n.get("category") == category]
    return {"schema": cat["meta"]["schema"], "target": cat["meta"]["target"], "nodes": nodes}


@mcp.tool()
def forge_compile_blueprint(
    blueprint_json: str,
    fmt: str = "ascii",
) -> Dict[str, Any]:
    """Validate a node-graph blueprint against grimoire/nodes.json and render its topology."""
    cat = load_catalog()
    bp = json.loads(blueprint_json)
    validate_blueprint(bp, cat)
    view = to_mermaid(bp, cat) if fmt.lower() == "mermaid" else to_ascii(bp, cat)
    return {"ok": True, "format": fmt.lower(), "topology": view}


def _eyes_can_see() -> bool:
    """True when the manifest's :8081 worker has a vision projector (a text-only Gemma 4 E2B would reject an image_url)."""
    try:
        eyes = json.loads((Path.home() / ".forge_models.json").read_text(encoding="utf-8"))["workers"]["eyes"]
    except (OSError, KeyError, ValueError):
        return True
    return bool(eyes.get("mmproj_path")) and eyes.get("vision", True) is not False


@mcp.tool()
def forge_inspect_mesh(
    mesh_path: str,
    out_rel_path: str,
    repo_path: Optional[str] = None,
    run_gemma: bool = False,
    anchors: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Render a 1024x1024 2x2 CPU Workbench SoM wireframe and optionally audit with Gemma 4 (:8081)."""
    root = _repo_root(repo_path)
    bus = ForgeBus(root)
    _gate_write(bus, out_rel_path, op="audit_wireframe", frame_id="inspect-mesh")

    sock_anchors = [
        SocketAnchor(label=str(a["label"]), xyz=(float(a["x"]), float(a["y"]), float(a["z"])))
        for a in (anchors or [])
    ]
    out_abs = root / out_rel_path
    rendered = render_som_multiview(Path(mesh_path), out_abs, anchors=sock_anchors)
    result: Dict[str, Any] = {"ok": True, "render_path": str(rendered)}
    if run_gemma and not _eyes_can_see():
        result["gemma_skipped"] = ("Gemma 4 E2B on :8081 is text-only here (workers.eyes.mmproj_path is null in ~/.forge_models.json): "
                                   "it cannot read the wireframe. Install a Gemma 4 mmproj GGUF next to the model, or read render_path yourself.")
    elif run_gemma:
        card = audit_image(rendered, bus, frame_id="inspect-mesh", op="audit_wireframe")
        result["gemma_passed"] = card.passed
        result["verdict"] = card.verdict
        result["defects"] = [
            {"severity": d.severity, "region": d.region, "description": d.description}
            for d in card.defects
        ]
    return result


@mcp.tool()
def forge_generate_texture(
    prompt: str,
    out_rel_path: str,
    target_size: int = 16,
    repo_path: Optional[str] = None,
    source_image: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate/downscale a 16/32/64 px RGBA PNG texture via InvokeAI (:9090) + NEAREST."""
    root = _repo_root(repo_path)
    bus = ForgeBus(root)
    _gate_write(bus, out_rel_path, op="emit_texture", frame_id="gen-texture")

    out_abs = root / out_rel_path
    saved = generate_texture(
        prompt,
        out_abs,
        target_size=target_size,
        source_image=Path(source_image) if source_image else None,
    )
    return {"ok": True, "texture_path": str(saved), "size": target_size}


@mcp.tool()
def forge_vram_lease(action: str = "status") -> Dict[str, Any]:
    """Manage the 12 GB RTX 5070 VRAM lease: 'status', 'free_all', or 'reclaim_brain'."""
    act = action.lower()
    if act == "free_all":
        killed = free_all_vram()
        return {"ok": True, "action": "free_all", "killed": killed}
    if act == "reclaim_brain":
        spawned = VramLease().reclaim_brain(load_manifest())
        return {"ok": True, "action": "reclaim_brain", "spawned": spawned}
    if act == "status":
        manifest = load_manifest()
        return {"ok": True, "action": "status", "gpu": manifest.get("gpu"), "workers": manifest.get("workers")}
    raise ValueError(f"Unknown forge_vram_lease action: {action!r}")


@mcp.tool()
def forge_router_plan(write_ini: bool = False, port: int = 8080) -> Dict[str, Any]:
    """Plan llama-server Router Mode (`--models-max 1`) from ~/.forge_models.json: models.ini text, argv, flag support, 3-state probes.

    Flags come from `llama-server --help`, cached by the binary's SHA-256. Nothing is spawned; the preset is only written to
    `~/.forge_models.ini` when write_ini is true.
    """
    manifest = load_manifest()
    ini_path = Path.home() / ".forge_models.ini"
    ini = generate_models_ini(ini_path if write_ini else None, workers=workers_from_manifest(manifest))
    argv = router_argv(Path(manifest["llama_server"]["path"]), ini_path, port=port)
    probes = {role: probe_worker_health(f"http://127.0.0.1:{w['port']}/health").value
              for role, w in manifest["workers"].items() if role in ("coder", "eyes", "brain")}
    return {"ok": True, "ini_path": str(ini_path), "ini_written": write_ini, "models_ini": ini, "argv": argv, "probes": probes}


@mcp.tool()
def forge_run_gametest(
    repo_path: Optional[str] = None,
    task: str = "runGameTestServer",
) -> Dict[str, Any]:
    """Free all VRAM (mandatory before Minecraft), then run Gradle GameTestServer."""
    root = _repo_root(repo_path)
    before_run_client()
    gradlew = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if not gradlew.is_file():
        raise FileNotFoundError(f"Gradle wrapper not found: {gradlew}")
    proc = subprocess.run(
        [str(gradlew), task, "--no-daemon"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=600,
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-4000:],
    }


@mcp.tool()
def forge_run_pipeline(
    staged_writes: Dict[str, str],
    repo_path: Optional[str] = None,
    untouched_files: Optional[List[str]] = None,
    skip_gates: Optional[List[str]] = None,
    run_datagen: bool = False,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Lead-orchestrator entrypoint: 9-state fail-closed pipeline with shadow staging in .cascade_java/<run_id>/.

    `staged_writes` maps repo-relative paths (src/**, docs/**) to full file contents. Nothing touches the repo before ATOMIC_COMMIT;
    any gate failure rolls back and halts in the DLQ. A gate runs unless named in `skip_gates` (the skip is recorded, never silent).
    """
    return _run_pipeline(
        str(_repo_root(repo_path)),
        staged_writes=staged_writes,
        untouched_files=untouched_files,
        run_id=run_id,
        skip_gates=skip_gates,
        run_datagen=run_datagen,
    )


@mcp.tool()
def forge_forge_and_heal(
    rel_path: str,
    intent: str,
    repo_path: Optional[str] = None,
    max_retries: int = 3,
    run_gametest: bool = False,
) -> Dict[str, Any]:
    """Run closed-loop Java 21 generation, CascadeTransaction, Gradle verification, and Mule RAG promotion."""
    root = _repo_root(repo_path)
    res = forge_and_heal(
        root,
        rel_path,
        intent,
        max_retries=max_retries,
        run_gametest=run_gametest,
    )
    return {
        "ok": res.ok,
        "attempts": res.attempts,
        "rel_path": res.rel_path,
        "rag_backend": res.rag_backend,
        "errors": res.errors,
    }


@mcp.tool()
def forge_cora_voice_turn(
    text_override: Optional[str] = None,
    mood: str = "IDLE_SMILE",
    duration_s: float = 4.0,
) -> Dict[str, Any]:
    """Run one CPU-only Cora voice turn (faster-whisper STT + piper-tts, 0.0 GB VRAM)."""
    bridge = CoraVoiceBridge()
    stt_res = (
        {"ok": True, "mode": "text_override", "text": text_override}
        if text_override is not None
        else bridge.transcribe_push_to_talk(duration_s=duration_s)
    )
    tts_res = bridge.speak_reply(stt_res.get("text") or "Ready.", mood=mood)
    return {"ok": True, "stt": stt_res, "tts": tts_res}


@mcp.tool()
def forge_audit_cora_session(
    session_dir: str = "C:/Users/Nkara/air-ship-java/run/cora_sessions/latest",
) -> Dict[str, Any]:
    """Parse Cora's post-session autopsy bundle into an engineering brief for Claude/Antigravity."""
    sdir = Path(session_dir)
    if not sdir.is_dir():
        return {"ok": False, "error": f"Session directory not found: {session_dir}"}

    def _read_jsonl(name: str) -> List[Dict[str, Any]]:
        p = sdir / name
        if not p.is_file():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    summary_path = sdir / "SESSION_SUMMARY.md"
    return {
        "ok": True,
        "session_dir": str(sdir),
        "summary": summary_path.read_text(encoding="utf-8") if summary_path.is_file() else "",
        "action_trace": _read_jsonl("action_trace.jsonl"),
        "player_corrections": _read_jsonl("player_corrections.jsonl"),
        "missing_capabilities": _read_jsonl("missing_capabilities.jsonl"),
    }


CORA_REMOTE_URL = os.environ.get("CORA_REMOTE_URL", "http://127.0.0.1:8086")


def _cora_remote(method: str, path: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 40.0) -> Dict[str, Any]:
    """Calls the live game's Cora remote bridge (loopback only). Never raises: a closed game is an answer, not a crash."""
    import urllib.error
    import urllib.request

    if not CORA_REMOTE_URL.startswith(("http://127.0.0.1:", "http://localhost:")):
        return {"ok": False, "error": "the Cora remote bridge is loopback only"}
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(CORA_REMOTE_URL + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed loopback URL
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except (ValueError, OSError):
            return {"ok": False, "error": f"HTTP {exc.code} from the Cora remote bridge"}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "error": f"Cora's remote bridge is not answering on {CORA_REMOTE_URL} ({exc}). Start `gradlew runClient` and load a world.",
        }


@mcp.tool()
def forge_cora_look() -> Dict[str, Any]:
    """Look through Cora in the running game: her position, yaw/pitch, form (DRONE/HOLOGRAM), held item, the player's crosshair target, the nearest airship and the blocks around her."""
    return _cora_remote("GET", "/cora/look")


@mcp.tool()
def forge_cora_act(tool: str, args: Optional[Dict[str, Any]] = None, wait: bool = False) -> Dict[str, Any]:
    """Make Cora act in the running game. `tool` is one of her tools (MOVE_TO, PLACE_BLOCK, BREAK_BLOCK, FILL_STRUCTURE, CRAFT_ITEM, SMELT_ITEM, OPEN_AND_TRANSFER, HELM_SET, DOCK_HOLOGRAM, USE_BLOCK_OR_ITEM, ...); `wait` makes MOVE_TO return after she arrives. Returns the verified result."""
    return _cora_remote("POST", "/cora/act", {"tool": tool, "args": args or {}, "wait": wait})


@mcp.tool()
def forge_cora_scan_building(name: str, radius: int = 12, pos1: Optional[List[int]] = None, pos2: Optional[List[int]] = None) -> Dict[str, Any]:
    """Capture the building around Cora (or the box pos1..pos2) as a replayable script (run/cora_scripts/<name>.json) and a mod structure file; returns the block count and palette."""
    payload: Dict[str, Any] = {"name": name, "radius": radius}
    if pos1 is not None and pos2 is not None:
        payload.update({"pos1": pos1, "pos2": pos2})
    return _cora_remote("POST", "/cora/scan_structure", payload)


@mcp.tool()
def forge_cora_screenshot(
    label: str = "inspect",
    target: Optional[str] = None,
    offset: Optional[List[float]] = None,
    pos: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Save run/cora_captures/<label>.png as seen through Cora's camera. Optional `target` (cora|crosshair|player|pos with `pos`) and `offset` [dx,dy,dz] fly her to target+offset looking at it. Returns the PNG path to open and inspect."""
    payload: Dict[str, Any] = {"label": label}
    if target is not None:
        payload["target"] = target
    if offset is not None:
        payload["offset"] = offset
    if pos is not None:
        payload["pos"] = pos
    return _cora_remote("POST", "/cora/screenshot", payload)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
