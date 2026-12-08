"""CPU-only Cora Voice Bridge (faster-whisper int8 STT + piper-tts, 0.0 GB VRAM).

Push-to-talk is a real start / stop capture: ``start_listening()`` opens the microphone and buffers audio until ``stop_listening()`` closes it and
transcribes what was said (capped at ``max_listen_s`` so a stuck key cannot record forever). ``transcribe_push_to_talk(duration_s)`` keeps the
older fixed-window capture. ``speak_reply()`` renders the line with piper (en_US-amy-medium) into a 16-bit PCM WAV and plays it synchronously on the
WINDOWS DEFAULT playback device (``winsound.PlaySound``). It does not use PortAudio's default output, which on this machine is an HDMI monitor
("D65x-G4 (NVIDIA High Definition Audio)") and played to nobody while reporting success.

The Whisper and Piper models load once and are reused. Speech never fails silently: every failure is returned as ``{"ok": False, "spoken": False,
"error": ...}`` (the HTTP server answers 500 and logs it). ``CORA_VOICE_MUTE=1`` renders the WAV without playing it (the test suite sets it).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from java_forge_mcp.telemetry.model_registry import VOICE_MODELS

MIN_SPEECH_S = 0.3
# Below this RMS level a capture is treated as silence. Whisper invents words ("You", "Thank you.") from silence, which push-to-talk would
# otherwise send to Cora every time the key is tapped without speaking.
SILENCE_RMS = 0.004


def _play_wav(path: Path) -> None:
    """Plays a WAV file to completion on the default playback device of the operating system."""
    if sys.platform == "win32":
        import winsound

        winsound.PlaySound(str(path), winsound.SND_FILENAME)          # synchronous; uses the Windows default output, like every other app
        return
    import numpy as np  # type: ignore
    import sounddevice as sd  # type: ignore

    with wave.open(str(path), "rb") as wf:
        audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
        sd.play(audio, samplerate=wf.getframerate())
    sd.wait()


def _default_audio() -> Any:
    import sounddevice as sd  # type: ignore

    return sd


def _default_stt(path: Path) -> Any:
    from faster_whisper import WhisperModel  # type: ignore

    return WhisperModel(str(path), device="cpu", compute_type="int8")


def _default_tts(path: Path) -> Any:
    try:
        from piper_tts import PiperVoice  # type: ignore  # piper-tts >= 1.3
    except ImportError:
        from piper import PiperVoice  # type: ignore
    return PiperVoice.load(str(path))


@dataclass
class CoraVoiceBridge:
    stt_path: Path = Path(VOICE_MODELS["stt"]["default_path"])
    tts_path: Path = Path(VOICE_MODELS["tts"]["default_path"])
    sample_rate: int = 16000
    max_listen_s: float = 30.0
    # injectable for tests: a sounddevice-like module, and model factories taking the model path
    audio_factory: Callable[[], Any] = _default_audio
    stt_factory: Callable[[Path], Any] = _default_stt
    tts_factory: Callable[[Path], Any] = _default_tts
    player: Callable[[Path], None] = _play_wav
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _speak_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _stream: Any = field(default=None, repr=False)
    _frames: List[Any] = field(default_factory=list, repr=False)
    _samples: int = field(default=0, repr=False)
    _started_at: float = field(default=0.0, repr=False)
    _stt: Any = field(default=None, repr=False)
    _tts: Any = field(default=None, repr=False)

    # ------------------------------------------------------------------------------------------- models (loaded once)

    def _whisper(self) -> Any:
        if self._stt is None:
            self._stt = self.stt_factory(self.stt_path)
        return self._stt

    def _voice(self) -> Any:
        if self._tts is None:
            self._tts = self.tts_factory(self.tts_path)
        return self._tts

    def _transcribe(self, audio: Any) -> str:
        import numpy as np  # type: ignore

        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if samples.size == 0 or float(np.sqrt(np.mean(np.square(samples)))) < SILENCE_RMS:
            return ""                                        # silence: never let Whisper make something up
        segments, _ = self._whisper().transcribe(samples, vad_filter=True)   # Silero VAD drops non-speech stretches
        return " ".join(seg.text.strip() for seg in segments).strip()

    # ------------------------------------------------------------------------------------------- push-to-talk: start / stop

    @property
    def listening(self) -> bool:
        return self._stream is not None

    def start_listening(self) -> Dict[str, Any]:
        """Open the microphone and start buffering. Idempotent: a second start while recording keeps the first capture."""
        with self._lock:
            if self._stream is not None:
                return {"ok": True, "listening": True, "already": True}
            cap = int(self.max_listen_s * self.sample_rate)
            self._frames = []
            self._samples = 0

            def on_audio(indata: Any, frames: int, _time: Any, _status: Any) -> None:
                if self._samples < cap:                       # the cap keeps a stuck key from filling memory
                    keep = min(frames, cap - self._samples)
                    self._frames.append(indata[:keep].copy())
                    self._samples += keep

            try:
                sd = self.audio_factory()
                stream = sd.InputStream(samplerate=self.sample_rate, channels=1, dtype="float32", callback=on_audio)
                stream.start()
            except Exception as exc:
                return {"ok": False, "listening": False, "reason": str(exc)}
            self._stream = stream
            self._started_at = time.monotonic()
            return {"ok": True, "listening": True, "max_s": self.max_listen_s}

    def stop_listening(self) -> Dict[str, Any]:
        """Close the microphone and transcribe everything said since start_listening()."""
        with self._lock:
            stream, self._stream = self._stream, None
            frames, self._frames = self._frames, []
            samples, self._samples = self._samples, 0
        if stream is None:
            return {"ok": True, "mode": "text_fallback", "text": "", "reason": "not listening"}
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
        seconds = samples / float(self.sample_rate)
        if samples < int(MIN_SPEECH_S * self.sample_rate):
            return {"ok": True, "mode": "voice", "text": "", "seconds": round(seconds, 2), "reason": "too short"}
        try:
            import numpy as np  # type: ignore

            audio = np.concatenate(frames).reshape(-1)
            return {"ok": True, "mode": "voice", "text": self._transcribe(audio), "seconds": round(seconds, 2),
                    "capped": seconds >= self.max_listen_s - 1e-6}
        except Exception as exc:
            return {"ok": True, "mode": "text_fallback", "text": "", "seconds": round(seconds, 2), "reason": str(exc)}

    # ------------------------------------------------------------------------------------------- fixed-window capture (older clients)

    def transcribe_push_to_talk(self, duration_s: float = 4.0) -> Dict[str, Any]:
        """Record for a fixed duration and transcribe on CPU int8; fallback to text-only if no audio."""
        try:
            sd = self.audio_factory()
            audio = sd.rec(int(duration_s * self.sample_rate), samplerate=self.sample_rate, channels=1, dtype="float32")
            sd.wait()
            return {"ok": True, "mode": "voice", "text": self._transcribe(audio.reshape(-1))}
        except Exception as exc:
            return {"ok": True, "mode": "text_fallback", "text": "", "reason": str(exc)}

    # ------------------------------------------------------------------------------------------- speech

    @property
    def model_name(self) -> str:
        """``en_US-amy-medium`` for ``en_US-amy-medium.onnx``."""
        name = Path(self.tts_path).name
        return name[: -len(".onnx")] if name.endswith(".onnx") else Path(self.tts_path).stem

    def _synthesize_wav(self, text: str, wav_path: Path) -> None:
        """Renders text into a 16-bit PCM mono WAV with the piper voice; falls back to the piper command line when the Python voice fails."""
        try:
            voice = self._voice()
            with wave.open(str(wav_path), "wb") as wf:
                voice.synthesize_wav(text, wf)
            return
        except Exception as first:
            exe = shutil.which("piper") or shutil.which("piper.exe")
            if exe is None:
                raise
            print(f"[cora-voice] PiperVoice failed ({type(first).__name__}: {first}); falling back to {exe}", file=sys.stderr, flush=True)
            subprocess.run([exe, "--model", str(self.tts_path), "--output_file", str(wav_path)], input=text.encode("utf-8"),
                           check=True, capture_output=True, timeout=120)

    @staticmethod
    def _wav_seconds(wav_path: Path) -> float:
        with wave.open(str(wav_path), "rb") as wf:
            return wf.getnframes() / float(wf.getframerate())

    def speak_reply(self, text: str, mood: str = "IDLE_SMILE", play: Optional[bool] = None) -> Dict[str, Any]:
        """Renders Cora's reply with piper into a WAV and plays it, blocking until it has been heard (one line at a time).

        Returns ``{"ok": True, "spoken": True, "model": "en_US-amy-medium", ...}`` once the audio has played. Nothing fails silently: any error comes back
        as ``{"ok": False, "spoken": False, "error": ...}``, and ``CORA_VOICE_MUTE`` answers ``{"ok": True, "spoken": False, "muted": True}``.
        """
        if play is None:
            play = os.environ.get("CORA_VOICE_MUTE", "").strip().lower() not in ("1", "true", "yes")
        base: Dict[str, Any] = {"model": self.model_name, "mood": mood, "text": text}
        if not text or not text.strip():
            return {**base, "ok": True, "spoken": False, "reason": "nothing to say", "seconds": 0.0}
        wav_path: Optional[Path] = None
        try:
            with self._speak_lock:
                fd, name = tempfile.mkstemp(prefix="cora_", suffix=".wav")
                os.close(fd)
                wav_path = Path(name)
                self._synthesize_wav(text, wav_path)
                seconds = self._wav_seconds(wav_path)
                if seconds <= 0.0:
                    raise RuntimeError("piper produced an empty recording")
                if play:
                    self.player(wav_path)
            return {**base, "ok": True, "spoken": bool(play), "muted": not play, "seconds": round(seconds, 2),
                    "device": "windows-default" if sys.platform == "win32" else "default"}
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            print(f"[cora-voice] SPEAK FAILED: {error}", file=sys.stderr, flush=True)
            return {**base, "ok": False, "spoken": False, "error": error}
        finally:
            if wav_path is not None:
                try:
                    wav_path.unlink()
                except OSError:
                    pass
