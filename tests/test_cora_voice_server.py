"""Tests for :8085 CPU Cora voice sidecar."""
from __future__ import annotations

from java_forge_mcp.vision.cora_voice_server import VOICE_PORT, CoraVoiceHandler


def test_voice_server_port_and_handler_bridge() -> None:
    assert VOICE_PORT == 8085
    assert CoraVoiceHandler.bridge is not None
