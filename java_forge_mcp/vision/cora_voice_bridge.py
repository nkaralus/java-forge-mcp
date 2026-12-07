"""CPU-only Cora Voice Bridge (faster-whisper int8 STT + piper-tts, 0.0 GB VRAM).

Gracefully falls back to text-only when audio hardware or optional voice
packages are absent (e.g. headless CI).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from java_forge_mcp.telemetry.model_registry import VOICE_MODELS


@dataclass
class CoraVoiceBridge:
    stt_path: Path = Path(VOICE_MODELS["stt"]["default_path"])
    tts_path: Path = Path(VOICE_MODELS["tts"]["default_path"])
    sample_rate: int = 16000

    def transcribe_push_to_talk(self, duration_s: float = 4.0) -> Dict[str, Any]:
        """Record push-to-talk audio and transcribe on CPU int8; fallback to text-only if no audio."""
        try:
            import sounddevice as sd  # type: ignore
            from faster_whisper import WhisperModel  # type: ignore

            audio = sd.rec(int(duration_s * self.sample_rate), samplerate=self.sample_rate, channels=1, dtype="float32")
            sd.wait()
            model = WhisperModel(str(self.stt_path), device="cpu", compute_type="int8")
            segments, _ = model.transcribe(audio.squeeze())
            text = " ".join(seg.text.strip() for seg in segments).strip()
            return {"ok": True, "mode": "voice", "text": text}
        except Exception as exc:
            return {"ok": True, "mode": "text_fallback", "text": "", "reason": str(exc)}

    def speak_reply(self, text: str, mood: str = "IDLE_SMILE") -> Dict[str, Any]:
        """Synthesize Cora's reply via piper-tts on CPU; fallback to text-only if no audio."""
        try:
            import sounddevice as sd  # type: ignore
            from piper import PiperVoice  # type: ignore

            voice = PiperVoice.load(str(self.tts_path))
            chunks = list(voice.synthesize(text))
            return {"ok": True, "mode": "voice", "mood": mood, "text": text, "chunks": len(chunks)}
        except Exception as exc:
            return {"ok": True, "mode": "text_fallback", "mood": mood, "text": text, "reason": str(exc)}
