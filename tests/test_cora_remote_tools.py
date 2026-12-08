"""The four Cora remote MCP tools talk to the in-game bridge on loopback and never raise when the game is closed."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import java_forge_mcp.mcp.server as server


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def _answer(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        _Handler.seen.append(("GET", self.path, None))
        self._answer(200, {"ok": True, "cora": {"form": "DRONE"}})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Handler.seen.append(("POST", self.path, body))
        self._answer(422 if body.get("tool") == "NOPE" else 200, {"ok": body.get("tool") != "NOPE", "echo": body})

    def log_message(self, *args):  # noqa: D401
        pass


def _serve():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def test_tools_post_to_the_bridge(monkeypatch):
    httpd = _serve()
    monkeypatch.setattr(server, "CORA_REMOTE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    _Handler.seen.clear()
    assert server.forge_cora_look()["cora"]["form"] == "DRONE"
    assert server.forge_cora_act("PLACE_BLOCK", {"block_id": "minecraft:stone"})["ok"]
    assert server.forge_cora_act("NOPE")["ok"] is False                      # the bridge's 422 body comes through, not an exception
    assert server.forge_cora_scan_building("hut", radius=5)["echo"] == {"name": "hut", "radius": 5}
    shot = server.forge_cora_screenshot("front", target="crosshair", offset=[0, 2, 4])
    assert shot["echo"] == {"label": "front", "target": "crosshair", "offset": [0, 2, 4]}
    assert [p for _, p, _ in _Handler.seen] == ["/cora/look", "/cora/act", "/cora/act", "/cora/scan_structure", "/cora/screenshot"]
    httpd.shutdown()


def test_a_closed_game_is_an_answer_not_a_crash(monkeypatch):
    monkeypatch.setattr(server, "CORA_REMOTE_URL", "http://127.0.0.1:9")
    result = server.forge_cora_look()
    assert result["ok"] is False and "runClient" in result["error"]


def test_only_loopback_is_ever_called(monkeypatch):
    monkeypatch.setattr(server, "CORA_REMOTE_URL", "http://example.com:8086")
    assert server.forge_cora_look() == {"ok": False, "error": "the Cora remote bridge is loopback only"}
