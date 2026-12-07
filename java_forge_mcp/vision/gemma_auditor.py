"""Gemma 4 Vision (:8081) defect-card auditor.

Calls Gemma 4 E4B Vision on :8081 with `fold_system=True` (via ForgeBus)
and parses structured defect cards. Treats model output as untrusted data
and fails closed if the service is offline, the reply is malformed, or
any blocking defect is reported.
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from java_forge_mcp.telemetry.subnetbus_core import ForgeBus

EYES_URL = "http://127.0.0.1:8081/v1/chat/completions"


class AuditError(RuntimeError):
    """Raised loudly when :8081 is offline or returns a malformed/failing card."""


@dataclass(frozen=True)
class Defect:
    severity: str
    region: str
    description: str


@dataclass(frozen=True)
class DefectCard:
    verdict: str
    defects: List[Defect] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.verdict.upper() == "PASS" and not any(
            d.severity.lower() in ("critical", "error", "blocker") for d in self.defects
        )


def parse_defect_card(payload: str) -> DefectCard:
    """Parse a JSON defect card from Gemma 4 output. Fails closed on bad JSON."""
    text = payload.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise AuditError(f"Gemma 4 returned invalid JSON defect card: {e}") from None

    if not isinstance(data, dict) or "verdict" not in data:
        raise AuditError("Defect card missing required 'verdict' field")

    verdict = str(data["verdict"]).upper()
    if verdict not in ("PASS", "FAIL", "REJECT"):
        raise AuditError(f"Unknown defect card verdict: {verdict!r}")

    defects: List[Defect] = []
    for item in data.get("defects", []):
        if not isinstance(item, dict):
            raise AuditError(f"Malformed defect entry: {item!r}")
        defects.append(
            Defect(
                severity=str(item.get("severity", "error")),
                region=str(item.get("region", "unknown")),
                description=str(item.get("description", "")),
            )
        )
    return DefectCard(verdict=verdict, defects=defects, raw=data)


def _default_post(url: str, body: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        raise AuditError(f"Gemma 4 (:8081) offline or unreachable: {e}") from None


def audit_image(
    image_path: Path,
    bus: ForgeBus,
    *,
    frame_id: str = "audit-1",
    op: str = "audit_wireframe",
    intent: str = "Inspect this 2x2 wireframe-over-clay or texture image. Return JSON {\"verdict\": \"PASS\"|\"FAIL\", \"defects\": [{\"severity\", \"region\", \"description\"}]}.",
    post_fn: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    url: str = EYES_URL,
) -> DefectCard:
    """Send an image to Gemma 4 (:8081) with fold_system=True and return a DefectCard."""
    if not image_path.is_file():
        raise AuditError(f"Audit image not found: {image_path}")

    msgs = bus.messages(intent, worker="%Eyes", frame_id=frame_id, op=op)
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    # Attach image_url to the last user message (Gemma 4 has no system role).
    last = msgs[-1]
    msgs[-1] = {
        "role": last["role"],
        "content": [
            {"type": "text", "text": last["content"]},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }

    sender = post_fn or _default_post
    resp = sender(url, {"messages": msgs, "temperature": 0.0})
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise AuditError(f"Unexpected Gemma 4 response shape: {e}") from None
    return parse_defect_card(content)
