"""Stable attachment payloads and read-only facts for task presentation."""

import json
import sqlite3
from collections.abc import Sequence
from typing import Any


def cap_text(value: str | None, limit: int) -> str:
    value = (value or "").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def attachment_dict(attachment: Any) -> dict[str, Any]:
    """Workers use the stored path; the UI downloads by attachment id."""
    return {
        "id": attachment.id, "task_id": attachment.task_id, "filename": attachment.filename,
        "content_type": attachment.content_type, "size": attachment.size,
        "uploaded_by": attachment.uploaded_by, "stored_path": attachment.stored_path,
        "created_at": attachment.created_at}


def current_run_sources(conn: sqlite3.Connection, task_ids: Sequence[str]) -> dict[str, str]:
    """Read claim provenance for the CURRENT run, never a previous review attempt.

    Normal claims omit source_status; review claims explicitly carry 'review'.
    Missing or malformed events remain unknown instead of guessing from assignee.
    """
    if not task_ids:
        return {}
    placeholders = ",".join("?" for _ in task_ids)
    rows = conn.execute(
        "SELECT t.id, e.payload FROM tasks t JOIN task_events e "
        "ON e.task_id = t.id AND e.run_id = t.current_run_id "
        "WHERE t.status = 'running' AND e.kind = 'claimed' "
        f"AND t.id IN ({placeholders}) ORDER BY e.id", tuple(task_ids),
    )
    sources: dict[str, str] = {}
    for task_id, raw in rows:
        sources.pop(task_id, None)
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            source = payload.get("source_status", "ready")
            if source in ("ready", "review"):
                sources[task_id] = source
    return sources


def task_facts(conn: sqlite3.Connection, task_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Batch read of execution provenance and unfinished dependency counts."""
    if not task_ids:
        return {}
    sources = current_run_sources(conn, task_ids)
    placeholders = ",".join("?" for _ in task_ids)
    pending = dict(conn.execute(
        "SELECT l.child_id, COUNT(*) FROM task_links l JOIN tasks p ON p.id = l.parent_id "
        f"WHERE l.child_id IN ({placeholders}) AND p.status NOT IN ('done', 'archived') "
        "GROUP BY l.child_id", tuple(task_ids),
    ))
    return {task_id: {"current_run_source_status": sources.get(task_id),
                      "pending_dependency_count": pending.get(task_id, 0)} for task_id in task_ids}
