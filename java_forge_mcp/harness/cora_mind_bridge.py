"""Cora Mule-Protocol Slot Brain & Mule RAG Idea Keeper (Phase 6).

Validates Qwen 3B (:8082) JSON slot replies (`mood`, `form`, `reply`, `action_op`,
`idea_tag`, `payload`) via `MuleValidator` / strict slot checks, and persists
Cora's personal mind/idea notes to Mule RAG (`127.0.0.1:8765`) tagged `cora-mind`
(cleanly separated from `java-forge-verified` engineering docs).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from java_forge_mcp.harness.rag_promoter import _default_db_path, _init_sqlite

CORA_MIND_TAG = "cora-mind"
ALLOWED_MOODS = frozenset(
    {"IDLE_SMILE", "CURIOUS", "FOCUSED_SCAN", "BUILDING_HYPED", "PROUD", "ALERT_WARNING"}
)
ALLOWED_FORMS = frozenset({"DRONE", "HOLOGRAM"})
ALLOWED_ACTION_OPS = frozenset(
    {"NONE", "SAVE_IDEA_TO_RAG", "RUN_BLUEPRINT", "INSPECT_SHIP", "SWITCH_FORM"}
)


class CoraSlotError(ValueError):
    """Raised loudly when Qwen 3B returns prose, invalid JSON, or disallowed slots."""


def validate_cora_slot(raw: str) -> Dict[str, Any]:
    """Fail-closed validation of Cora's mule-protocol JSON slot frame."""
    text = raw.strip()
    if text.startswith("```"):
        raise CoraSlotError("Prose/markdown code fences are forbidden in Cora slot replies")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise CoraSlotError(f"Cora slot reply is not valid JSON: {e}") from None

    if not isinstance(data, dict):
        raise CoraSlotError("Cora slot reply must be a JSON object")

    for req in ("mood", "form", "reply", "action_op"):
        if req not in data:
            raise CoraSlotError(f"Cora slot reply missing required field {req!r}")

    if data["mood"] not in ALLOWED_MOODS:
        raise CoraSlotError(f"Unknown Cora mood {data['mood']!r}")
    if data["form"] not in ALLOWED_FORMS:
        raise CoraSlotError(f"Unknown Cora form {data['form']!r}")
    if data["action_op"] not in ALLOWED_ACTION_OPS:
        raise CoraSlotError(f"Disallowed Cora action_op {data['action_op']!r}")

    return {
        "mood": data["mood"],
        "form": data["form"],
        "reply": str(data["reply"]),
        "action_op": data["action_op"],
        "idea_tag": str(data.get("idea_tag", "")),
        "payload": data.get("payload", {}),
    }


def save_cora_idea(
    idea_tag: str,
    thought: str,
    *,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Persist a Cora mind/idea note into the separate `cora-mind` tag namespace."""
    conn = _init_sqlite(db_path or _default_db_path())
    try:
        conn.execute(
            "INSERT INTO notes (ts, title, tags, content, metadata) VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                f"CoraIdea:{idea_tag or 'general'}",
                json.dumps([CORA_MIND_TAG]),
                thought,
                json.dumps({"idea_tag": idea_tag}),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "tag": CORA_MIND_TAG, "idea_tag": idea_tag}


def retrieve_cora_ideas(
    query: str,
    *,
    limit: int = 5,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Retrieve only `cora-mind` notes (never raw engineering docs)."""
    path = db_path or _default_db_path()
    if not path.is_file():
        return []
    conn = _init_sqlite(path)
    try:
        like = f"%{query}%"
        rows = conn.execute(
            "SELECT title, tags, content, metadata FROM notes "
            "WHERE tags LIKE ? AND (title LIKE ? OR content LIKE ?) "
            "ORDER BY id DESC LIMIT ?",
            (f"%{CORA_MIND_TAG}%", like, like, limit),
        ).fetchall()
        return [
            {
                "title": r[0],
                "tags": json.loads(r[1]),
                "content": r[2],
                "metadata": json.loads(r[3]),
            }
            for r in rows
        ]
    finally:
        conn.close()
