"""NeoForge 1.21.1 Java 21 & singular data-pack emitter (Phase 3).

Routes bulk Java 21 generation to Qwen 2.5 Coder 14B (:8080) via ForgeBus.
Enforces NeoForge 1.21.1 hard rules before staging into CascadeTransaction:
- Rejects `<think>...</think>` blocks.
- Rejects removed `new ResourceLocation(...)` (must use `ResourceLocation.fromNamespaceAndPath` / `.parse`).
- Rejects main-thread blocking `.join()` or `Thread.sleep(...)`.
- Rejects plural data-pack directories (`recipes/`, `loot_tables/`, `advancements/`, `structures/`).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from java_forge_mcp.telemetry.subnetbus_core import ForgeBus

CODER_URL = "http://127.0.0.1:8080/v1/chat/completions"

_RE_THINK = re.compile(r"<\s*think\s*>", re.IGNORECASE)
_RE_NEW_RL = re.compile(r"\bnew\s+ResourceLocation\s*\(")
_RE_BLOCKING = re.compile(r"(?:\.join\s*\(\s*\)|Thread\s*\.\s*sleep\s*\()")
_PLURAL_DATAPACK = ("recipes/", "loot_tables/", "advancements/", "structures/")


class EmitterError(ValueError):
    """Raised loudly when generated Java/JSON violates NeoForge 1.21.1 rules or :8080 is down."""


def lint_neoforge_java(source: str) -> None:
    """Fail closed on <think> blocks, removed 1.20 ResourceLocation, and main-thread blocking."""
    if _RE_THINK.search(source):
        raise EmitterError("Generated Java contains forbidden <think> block")
    if _RE_NEW_RL.search(source):
        raise EmitterError(
            "Forbidden `new ResourceLocation(...)` detected; use ResourceLocation.fromNamespaceAndPath()"
        )
    if _RE_BLOCKING.search(source):
        raise EmitterError("Forbidden main-thread blocking (.join() or Thread.sleep()) detected")


def lint_datapack_path(rel_path: str) -> None:
    """Reject plural NeoForge 1.20 data-pack directories that 1.21.1 silently ignores."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    for plural in _PLURAL_DATAPACK:
        if f"/{plural}" in norm or norm.startswith(plural):
            raise EmitterError(
                f"Plural data-pack path {rel_path!r} is silently ignored in NeoForge 1.21.1; use singular"
            )


def _default_coder_post(url: str, body: Dict[str, Any], timeout: float = 60.0) -> Dict[str, Any]:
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
        raise EmitterError(f"Qwen Coder (:8080) offline or unreachable: {e}") from None


def emit_java_class(
    intent: str,
    rel_path: str,
    bus: ForgeBus,
    *,
    frame_id: str = "emit-java",
    post_fn: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    url: str = CODER_URL,
) -> str:
    """Request Java 21 code from Qwen Coder (:8080), validate via ForgeBus, and lint."""
    bus.gate(
        {
            **bus.expected(frame_id=frame_id, op="emit_java", target="%Repo"),
        },
        paths=[rel_path],
        fs_op="write",
    )
    msgs = bus.messages(intent, worker="%Coder", frame_id=frame_id, op="emit_java")
    sender = post_fn or _default_coder_post
    resp = sender(url, {"messages": msgs, "temperature": 0.0})
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise EmitterError(f"Unexpected Qwen Coder (:8080) response shape: {e}") from None

    lint_neoforge_java(content)
    return content
