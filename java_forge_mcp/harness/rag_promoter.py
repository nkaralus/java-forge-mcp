"""Mule RAG (http://127.0.0.1:8765) promoter & retriever with SQLite fallback (Phase 5).

Publishes verified COMMITTED Blueprint graphs, NeoForge 1.21.1 Java 21 snippets,
and passing geometric/Gemma 4 audit metrics tagged `java-forge-verified`.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

DEFAULT_MULE_RAG_URL = "http://127.0.0.1:8765"
VERIFIED_TAG = "java-forge-verified"
CORA_CHANNELS = frozenset({"thought", "insight", "lore", "house_rule", "runtime_log"})  # mule-protocol/bridge/rag_server.py


def _default_db_path() -> Path:
    return Path(os.environ.get("JAVA_FORGE_RAG_DB", Path.home() / ".java_forge_rag.sqlite"))


def _init_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            title TEXT NOT NULL,
            tags TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def promote_verified_pattern(
    title: str,
    content: str,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    rag_url: Optional[str] = None,
    db_path: Optional[Path] = None,
    post_fn: Optional[Callable[[str, Dict[str, Any]], int]] = None,
) -> Dict[str, Any]:
    """Publish a verified pattern to Mule RAG (:8765/api/write) or SQLite fallback."""
    url = (rag_url or os.environ.get("MULE_RAG_URL") or DEFAULT_MULE_RAG_URL).rstrip("/")
    body_text = f"# {title}\n\n{content}"
    if metadata:
        body_text += f"\n\nmetadata: {json.dumps(metadata)}"
    payload = {
        "tag": VERIFIED_TAG,
        "body": body_text,
    }

    if post_fn is not None:
        status = post_fn(f"{url}/api/write", payload)
        if 200 <= status < 300:
            return {"ok": True, "backend": "mule_rag", "status": status}
    else:
        try:
            req = urllib.request.Request(
                f"{url}/api/write",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                if 200 <= resp.status < 300:
                    return {"ok": True, "backend": "mule_rag", "status": resp.status}
        except (urllib.error.URLError, OSError):
            pass

    # SQLite fallback when :8765 is offline
    conn = _init_sqlite(db_path or _default_db_path())
    try:
        conn.execute(
            "INSERT INTO notes (ts, title, tags, content, metadata) VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                title,
                json.dumps([VERIFIED_TAG, "neoforge-1.21.1"]),
                content,
                json.dumps(metadata or {}),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "backend": "sqlite_fallback", "mule_rag_ok": False}


def retrieve_verified_patterns(
    query: str,
    *,
    limit: int = 5,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Retrieve matching `java-forge-verified` patterns from the local SQLite store."""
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
            (f"%{VERIFIED_TAG}%", like, like, limit),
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


def promote_cora_memory(
    body: str,
    *,
    channel: str = "insight",
    source: str = "java-forge-mcp",
    importance: float = 0.8,
    rag_url: Optional[str] = None,
    post_fn: Optional[Callable[[str, Dict[str, Any]], int]] = None,
) -> Dict[str, Any]:
    """Publish a Cora memory to Mule RAG (:8765/api/cora/mind). Valid channels: thought, insight, lore, house_rule, runtime_log."""
    if channel not in CORA_CHANNELS:
        raise ValueError(f"unknown Cora channel {channel!r}; Mule accepts {sorted(CORA_CHANNELS)}")
    if not 0.0 <= importance <= 1.0:
        raise ValueError(f"importance must be within 0..1, got {importance}")
    url = (rag_url or os.environ.get("MULE_RAG_URL") or DEFAULT_MULE_RAG_URL).rstrip("/")
    payload = {
        "channel": channel,
        "body": body,
        "source": source,
        "importance": importance,
    }
    if post_fn is not None:
        status = post_fn(f"{url}/api/cora/mind", payload)
        return {"ok": 200 <= status < 300, "backend": "mule_rag", "status": status}
    try:
        req = urllib.request.Request(
            f"{url}/api/cora/mind",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return {"ok": 200 <= resp.status < 300, "backend": "mule_rag", "status": resp.status}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "backend": "mule_rag", "error": str(exc)}
