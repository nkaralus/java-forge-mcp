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
    """Writes `text`-independent 0.2 s of 16-bit mono PCM, the way PiperVoice.synthesize_wav does."""

    def synthesize_wav(self, text: str, wf: Any) -> None:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(22050)
        wf.writeframes(np.ones(4410, dtype=np.int16).tobytes())


def bridge(audio: FakeAudio, **kw: Any) -> CoraVoiceBridge:
    loads = {"stt": 0, "tts": 0}
    whisper = FakeWhisper()
    played: List[Dict[str, Any]] = []

    def player(wav_path: Any) -> None:
        import wave

        with wave.open(str(wav_path), "rb") as wf:            # the file must be a real, readable 16-bit PCM WAV at the moment it is played
            played.append({"channels": wf.getnchannels(), "width": wf.getsampwidth(), "rate": wf.getframerate(), "frames": wf.getnframes()})

    def stt(_p: Any) -> FakeWhisper:
        loads["stt"] += 1
        return whisper

    def tts(_p: Any) -> FakeVoice:
        loads["tts"] += 1
        return FakeVoice()

    kw.setdefault("player", player)
    b = CoraVoiceBridge(audio_factory=lambda: audio, stt_factory=stt, tts_factory=tts, **kw)
    b.played = played  # type: ignore[attr-defined]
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


def test_speak_renders_a_pcm_wav_plays_it_once_and_reports_spoken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    b = bridge(FakeAudio())
    out = b.speak_reply("All systems nominal.", mood="PROUD")
    assert out["ok"] is True and out["spoken"] is True and out["muted"] is False
    assert out["model"] == "en_US-amy-medium" and out["mood"] == "PROUD" and out["seconds"] == pytest.approx(0.2, abs=0.01)
    assert b.played == [{"channels": 1, "width": 2, "rate": 22050, "frames": 4410}]      # 16-bit PCM mono, the whole line
    b.speak_reply("Again.")
    assert b.loads["tts"] == 1 and len(b.played) == 2                                      # the voice loads once
    out = b.speak_reply("   ")
    assert out["ok"] is True and out["spoken"] is False and len(b.played) == 2


def test_the_wav_file_is_removed_after_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    seen: List[Any] = []
    b = bridge(FakeAudio(), player=lambda path: seen.append(path))
    b.speak_reply("One line.")
    assert len(seen) == 1 and not seen[0].exists()


def test_mute_renders_without_playing() -> None:
    b = bridge(FakeAudio())
    out = b.speak_reply("Quiet please.")                       # conftest sets CORA_VOICE_MUTE=1
    assert out["ok"] is True and out["spoken"] is False and out["muted"] is True and b.played == []


def test_a_failing_voice_is_reported_loudly_never_as_success(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: None)    # no piper command line to fall back to

    def broken(_p: Any) -> Any:
        raise FileNotFoundError("en_US-amy-medium.onnx is missing")

    b = CoraVoiceBridge(tts_factory=broken, player=lambda path: None)
    out = b.speak_reply("Anybody there?")
    assert out["ok"] is False and out["spoken"] is False and "FileNotFoundError" in out["error"] and out["model"] == "en_US-amy-medium"
    assert "SPEAK FAILED" in capsys.readouterr().err           # and it lands in cora_voice.log

    failing_player = CoraVoiceBridge(tts_factory=lambda _p: FakeVoice(), player=lambda path: (_ for _ in ()).throw(RuntimeError("no audio device")))
    out = failing_player.speak_reply("Hello?")
    assert out["ok"] is False and out["spoken"] is False and "no audio device" in out["error"]


def test_the_piper_command_line_is_the_fallback_when_the_python_voice_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import wave

    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    calls: List[Any] = []

    def fake_which(name: str) -> Any:
        return "C:/fake/piper.exe" if name == "piper" else None

    def fake_run(argv: List[str], input: bytes, **_kw: Any) -> Any:
        calls.append((argv, input))
        out = argv[argv.index("--output_file") + 1]
        with wave.open(out, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(b"\x01\x00" * 2205)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("shutil.which", fake_which)
    monkeypatch.setattr("subprocess.run", fake_run)
    played: List[Any] = []

    def broken(_p: Any) -> Any:
        raise RuntimeError("onnxruntime exploded")

    b = CoraVoiceBridge(tts_factory=broken, player=lambda path: played.append(path.name))
    out = b.speak_reply("Use the command line.")
    assert out["ok"] is True and out["spoken"] is True and len(played) == 1
    assert calls[0][0][0] == "C:/fake/piper.exe" and "--model" in calls[0][0] and calls[0][1] == b"Use the command line."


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


def test_http_speak_answers_spoken_true_with_the_model_and_500_on_failure(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    url, _ = server
    monkeypatch.delenv("CORA_VOICE_MUTE", raising=False)
    status, out = call(url, "/speak", {"text": "Aye, Captain.", "mood": "PROUD"})
    assert status == 200 and out["spoken"] is True and out["model"] == "en_US-amy-medium" and out["mood"] == "PROUD"

    class Boom(CoraVoiceBridge):
        def _synthesize_wav(self, text: str, wav_path: Any) -> None:
            raise RuntimeError("piper is broken")

    handler = type("BrokenHandler", (CoraVoiceHandler,), {"bridge": Boom()})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, out = call(f"http://127.0.0.1:{srv.server_address[1]}", "/speak", {"text": "Hello"})
    finally:
        srv.shutdown()
        srv.server_close()
    assert status == 500 and out["spoken"] is False and "piper is broken" in out["error"]


def test_http_rejects_bad_bodies_and_unknown_paths(server: Any) -> None:
    url, _ = server
    assert call(url, "/speak", raw=b"{not json")[0] == 400
    assert call(url, "/speak", raw=b"[1, 2]")[0] == 400
    assert call(url, "/nope", {})[0] == 404
