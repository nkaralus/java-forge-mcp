"""Shared test setup: Cora's voice never plays through the speakers during the suite."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _mute_cora_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORA_VOICE_MUTE", "1")
