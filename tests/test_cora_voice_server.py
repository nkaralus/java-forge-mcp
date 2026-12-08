"""Tests for the :8085 CPU Cora voice sidecar: push-to-talk start/stop, playback, and the HTTP endpoints (fake audio and models)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pytest

from java_forge_mcp.vision.cora_voice_bridge import CoraVoiceBridge
from java_forge_mcp.vision.cora_voice_server import VOICE_PORT, CoraVoiceHandler

RATE = 16000


class FakeStream:
    """Delivers `seconds` of audio at `level` in two callbacks when started."""

    def __init__(self, callback: Any, seconds: float, level: float = 0.1) -> None:
        self.callback = callback
        self.seconds = seconds
        self.level = level
        self.started = self.stopped = self.closed = False

    def start(self) -> None:
        self.started = True
        half = int(self.seconds * RATE / 2)
        for _ in range(2):
            self.callback(np.full((half, 1), self.level, dtype=np.float32), half, None, None)

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class FakeAudio:
    def __init__(self, seconds: float = 1.0, fail: bool = False, level: float = 0.1) -> None:
        self.seconds = seconds
        self.level = level
        self.fail = fail
        self.streams: List[FakeStream] = []
        self.played: List[Dict[str, Any]] = []

    def InputStream(self, samplerate: int, channels: int, dtype: str, callback: Any) -> FakeStream:  # noqa: N802
        if self.fail:
            raise RuntimeError("no input device")
        assert (samplerate, channels, dtype) == (RATE, 1, "float32")
        s = FakeStream(callback, self.seconds, self.level)
        self.streams.append(s)
        return s

    def play(self, audio: Any, samplerate: int) -> None:
        self.played.append({"samples": len(audio), "rate": samplerate})

    def wait(self) -> None:
        return None


class FakeWhisper:
    def __init__(self) -> None:
        self.heard: List[int] = []

    def transcribe(self, audio: Any, **kwargs: Any) -> Any:
        assert kwargs.get("vad_filter") is True
        self.heard.append(len(audio))
        return [SimpleNamespace(text=" raise the "), SimpleNamespace(text="mast ")], None


class FakeVoice:
    def synthesize(self, text: str) -> Any:
        for _ in range(2):
            yield SimpleNamespace(sample_rate=22050, audio_int16_array=np.ones(2205, dtype=np.int16))


def bridge(audio: FakeAudio, **kw: Any) -> CoraVoiceBridge:
    loads = {"stt": 0, "tts": 0}
    whisper = FakeWhisper()

    def stt(_p: Any) -> FakeWhisper:
        loads["stt"] += 1
        return whisper

    def tts(_p: Any) -> FakeVoice:
        loads["tts"] += 1
        return FakeVoice()

    b = CoraVoiceBridge(audio_factory=lambda: audio, stt_factory=stt, tts_factory=tts, **kw)
    b.loads = loads  # type: ignore[attr-defined]
    b.whisper = whisper  # type: ignore[attr-defined]
    return b


def test_voice_server_port_and_handler_bridge() -> None:
    assert VOICE_PORT == 8085
    assert CoraVoiceHandler.bridge is not None


def test_start_then_stop_transcribes_everything_said_between() -> None:
    audio = FakeAudio(seconds=1.0)
    b = bridge(audio)
    assert b.start_listening() == {"ok": True, "listening": True, "max_s": 30.0}
    assert b.listening
    assert b.start_listening()["already"] is True and len(audio.streams) == 1   # a second press keeps the first capture
    out = b.stop_listening()
    assert out["text"] == "raise the mast" and out["mode"] == "voice"
    assert out["seconds"] == pytest.approx(1.0, abs=0.01) and out["capped"] is False
    assert b.whisper.heard == [RATE]
    assert audio.streams[0].stopped and audio.streams[0].closed and not b.listening


def test_stop_without_start_and_too_short_capture_never_transcribe() -> None:
    b = bridge(FakeAudio(seconds=0.1))
    assert b.stop_listening()["reason"] == "not listening"
    b.start_listening()
    out = b.stop_listening()
    assert out["text"] == "" and out["reason"] == "too short"
    assert b.whisper.heard == [] and b.loads["stt"] == 0


def test_capture_is_capped_so_a_stuck_key_cannot_record_forever() -> None:
    b = bridge(FakeAudio(seconds=2.0), max_listen_s=0.5)
    b.start_listening()
    out = b.stop_listening()
    assert out["seconds"] == pytest.approx(0.5, abs=0.01) and out["capped"] is True
    assert b.whisper.heard == [RATE // 2]


def test_silence_is_never_transcribed_into_invented_words() -> None:
    b = bridge(FakeAudio(seconds=2.0, level=0.0005))         # a tapped key, nothing said
    b.start_listening()
    out = b.stop_listening()
    assert out["text"] == "" and out["seconds"] == pytest.approx(2.0, abs=0.01)
    assert b.whisper.heard == [] and b.loads["stt"] == 0     # Whisper never even loads


def test_a_missing_microphone_is_reported_not_raised() -> None:
    b = bridge(FakeAudio(fail=True))
    out = b.start_listening()
    assert out["ok"] is False and "no input device" in out["reason"] and not b.listening


def test_speak_plays_the_whole_line_once_and_loads_the_voice_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    audio = FakeAudio()
    b = bridge(audio)
    out = b.speak_reply("All systems nominal.", mood="PROUD")
    assert out["played"] is True and out["mood"] == "PROUD" and out["chunks"] == 2
    assert out["seconds"] == pytest.approx(0.2, abs=0.01)
    assert audio.played == [{"samples": 4410, "rate": 22050}]
    b.speak_reply("Again.")
    assert b.loads["tts"] == 1 and len(audio.played) == 2
    assert b.speak_reply("   ")["played"] is False and len(audio.played) == 2


def test_mute_synthesizes_without_playing() -> None:
    audio = FakeAudio()
    out = bridge(audio).speak_reply("Quiet please.")          # conftest sets CORA_VOICE_MUTE=1
    assert out["played"] is False and out["chunks"] == 2 and audio.played == []


@pytest.fixture()
def server() -> Any:
    audio = FakeAudio(seconds=1.0)
    handler = type("TestHandler", (CoraVoiceHandler,), {"bridge": bridge(audio)})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", audio
    srv.shutdown()
    srv.server_close()


def call(url: str, path: str, body: Any = None, raw: bytes = None) -> Any:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, data=data, method="POST" if data is not None or path != "/health" else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_push_to_talk_and_speak(server: Any) -> None:
    url, audio = server
    assert call(url, "/health")[1]["listening"] is False
    assert call(url, "/listen/start", {})[1]["listening"] is True
    assert call(url, "/health")[1]["listening"] is True
    status, out = call(url, "/listen/stop", {})
    assert status == 200 and out["text"] == "raise the mast"
    status, out = call(url, "/speak", {"text": "Aye, Captain.", "mood": "PROUD"})
    assert status == 200 and out["mood"] == "PROUD" and out["chunks"] == 2


def test_http_rejects_bad_bodies_and_unknown_paths(server: Any) -> None:
    url, _ = server
    assert call(url, "/speak", raw=b"{not json")[0] == 400
    assert call(url, "/speak", raw=b"[1, 2]")[0] == 400
    assert call(url, "/nope", {})[0] == 404
