"""Tests for Phase 6B: CPU-only Cora voice paths, CoraVoiceBridge, MCP tool, and ROADMAP.md."""
from __future__ import annotations

from pathlib import Path

from java_forge_mcp.mcp.server import forge_cora_voice_turn
from java_forge_mcp.telemetry.model_registry import VOICE_MODELS
from java_forge_mcp.vision.cora_voice_bridge import CoraVoiceBridge

ROOT = Path(__file__).resolve().parent.parent


def test_voice_models_locked_cpu_zero_vram() -> None:
    assert VOICE_MODELS["stt"]["device"] == "cpu"
    assert VOICE_MODELS["stt"]["compute_type"] == "int8"
    assert VOICE_MODELS["stt"]["est_gib"] == 0.0
    assert "faster-whisper-base.en" in VOICE_MODELS["stt"]["default_path"]

    assert VOICE_MODELS["tts"]["device"] == "cpu"
    assert VOICE_MODELS["tts"]["est_gib"] == 0.0
    assert "en_US-amy-medium.onnx" in VOICE_MODELS["tts"]["default_path"]


def test_cora_voice_bridge_graceful_fallback_and_mcp_tool() -> None:
    bridge = CoraVoiceBridge()
    stt = bridge.transcribe_push_to_talk(duration_s=0.1)
    assert stt["ok"] is True
    assert stt["mode"] in ("voice", "text_fallback")

    tts = bridge.speak_reply("All systems nominal.", mood="PROUD")
    assert tts["ok"] is True
    assert tts["mood"] == "PROUD"

    turn = forge_cora_voice_turn(text_override="Dock at the helm", mood="FOCUSED_SCAN")
    assert turn["ok"] is True
    assert turn["stt"]["text"] == "Dock at the helm"


def test_roadmap_documents_phase_6_and_6b() -> None:
    text = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert "Phase 6:" in text
    assert "Phase 6B:" in text
    assert "cora_voice_bridge.py" in text
