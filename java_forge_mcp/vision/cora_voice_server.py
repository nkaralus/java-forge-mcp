"""Live CPU-only Cora Voice HTTP sidecar on 127.0.0.1:8085 (0.0 GB VRAM).

Endpoints:
  GET  /health       -> {"ok": true, "port": 8085, "vram_gib": 0.0}
  POST /listen       -> fixed-duration capture + faster-whisper (CPU int8)
  POST /listen/start -> begin push-to-talk capture (V / Mouse Button 4)
  POST /listen/stop  -> end capture immediately and transcribe
  POST /speak        -> render en_US-amy-medium.onnx to a WAV and play it on the Windows default output -> {"spoken": true, "model": ...} (500 on failure)
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

from java_forge_mcp.vision.cora_voice_bridge import CoraVoiceBridge

VOICE_PORT = 8085


class _PTTState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.recording = False
        self.frames: List[Any] = []
        self.stream: Any = None


_PTT = _PTTState()


class CoraVoiceHandler(BaseHTTPRequestHandler):
    bridge = CoraVoiceBridge()

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"ok": True, "port": VOICE_PORT, "vram_gib": 0.0, "listening": _PTT.recording})
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        except json.JSONDecodeError:
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(body, dict):
            self._send_json(400, {"ok": False, "error": "body_must_be_object"})
            return
        if self.path == "/listen":
            dur = float(body.get("duration_s", 4.0))
            self._send_json(200, self.bridge.transcribe_push_to_talk(duration_s=dur))
            return
        if self.path == "/listen/start":
            with _PTT.lock:
                _PTT.recording = True
                _PTT.frames = []
                try:
                    import sounddevice as sd  # type: ignore

                    def _cb(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                        if _PTT.recording:
                            _PTT.frames.append(indata.copy())

                    _PTT.stream = sd.InputStream(
                        samplerate=self.bridge.sample_rate, channels=1, dtype="float32", callback=_cb
                    )
                    _PTT.stream.start()
                    self._send_json(200, {"ok": True, "mode": "voice", "listening": True})
                except Exception as exc:
                    _PTT.recording = False
                    self._send_json(200, {"ok": True, "mode": "text_fallback", "reason": str(exc)})
            return
        if self.path == "/listen/stop":
            with _PTT.lock:
                _PTT.recording = False
                if _PTT.stream is not None:
                    try:
                        _PTT.stream.stop()
                        _PTT.stream.close()
                    except Exception:
                        pass
                    _PTT.stream = None
                if not _PTT.frames:
                    self._send_json(200, {"ok": True, "mode": "text_fallback", "text": ""})
                    return
                try:
                    import numpy as np  # type: ignore
                    from faster_whisper import WhisperModel  # type: ignore

                    audio = np.concatenate(_PTT.frames, axis=0).squeeze()
                    model = WhisperModel(str(self.bridge.stt_path), device="cpu", compute_type="int8")
                    segments, _ = model.transcribe(audio)
                    text = " ".join(seg.text.strip() for seg in segments).strip()
                    self._send_json(200, {"ok": True, "mode": "voice", "text": text})
                except Exception as exc:
                    self._send_json(200, {"ok": True, "mode": "text_fallback", "text": "", "reason": str(exc)})
            return
        if self.path == "/speak":
            text = str(body.get("text", ""))
            mood = str(body.get("mood", "IDLE_SMILE"))
            result = self.bridge.speak_reply(text, mood=mood)
            # one line per request in cora_voice.log, and a failed line is an HTTP 500: the caller must never believe a silent failure succeeded
            print(f"[cora-voice] /speak ok={result.get('ok')} spoken={result.get('spoken')} seconds={result.get('seconds')} "
                  f"text={text[:60]!r} error={result.get('error')}", flush=True)
            self._send_json(200 if result.get("ok") else 500, result)
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", VOICE_PORT), CoraVoiceHandler)
    print(f"Cora CPU voice sidecar listening on http://127.0.0.1:{VOICE_PORT} (0.0 GB VRAM)")
    server.serve_forever()


if __name__ == "__main__":
    main()
