"""Live CPU-only Cora Voice HTTP sidecar on 127.0.0.1:8085 (0.0 GB VRAM).

Endpoints:
  GET  /health        -> {"ok": true, "port": 8085, "vram_gib": 0.0, "listening": bool}
  POST /listen/start  -> opens the mic and buffers (push-to-talk pressed)
  POST /listen/stop   -> closes the mic and transcribes with faster-whisper CPU int8 (push-to-talk released) -> {"text": ...}
  POST /listen        -> older fixed-window capture {"duration_s": 4.0}
  POST /speak         -> synthesizes with piper-tts (CPU) and plays it {"text", "mood"}; answers when playback ends
Malformed bodies get a 400 with a JSON error; nothing here raises into the HTTP thread.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

from java_forge_mcp.vision.cora_voice_bridge import CoraVoiceBridge

VOICE_PORT = 8085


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
            self._send_json(200, {"ok": True, "port": VOICE_PORT, "vram_gib": 0.0, "listening": self.bridge.listening})
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
        except (ValueError, UnicodeDecodeError) as exc:
            self._send_json(400, {"ok": False, "error": "bad_request", "reason": str(exc)})
            return
        if self.path == "/listen/start":
            self._send_json(200, self.bridge.start_listening())
            return
        if self.path == "/listen/stop":
            self._send_json(200, self.bridge.stop_listening())
            return
        if self.path == "/listen":
            dur = float(body.get("duration_s", 4.0))
            self._send_json(200, self.bridge.transcribe_push_to_talk(duration_s=dur))
            return
        if self.path == "/speak":
            text = str(body.get("text", ""))
            mood = str(body.get("mood", "IDLE_SMILE"))
            self._send_json(200, self.bridge.speak_reply(text, mood=mood))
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
