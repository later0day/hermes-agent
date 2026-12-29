"""Stable attachment payloads and read-only facts for task presentation."""

from dataclasses import asdict
import json
import sqlite3
from collections.abc import Sequence
from typing import Any, Optional
from hermes_cli import kanban_db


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


# What a board card draws. Everything else about a task comes from ``GET /tasks/{id}``.
_COMPACT_CARD_FIELDS = (
    "id", "title", "status", "assignee", "priority", "tenant", "created_at", "started_at", "last_heartbeat_at",
    "block_kind")


def compact_card(task: Any, latest_summary: str | None, **rollups: Any) -> dict[str, Any]:
    """The drawn part of one card, empty fields left out. ``body`` is a preview, sent only when it is the
    text the card shows (no run summary yet)."""
    card = {name: getattr(task, name) for name in _COMPACT_CARD_FIELDS}
    text = "latest_summary" if latest_summary else "body"
    card[text] = (latest_summary or task.body or "").strip()[:200]
    return {k: v for k, v in {**card, **rollups}.items() if v}


def task_dict(task: kanban_db.Task, *, latest_summary: Optional[str] = None,
               current_run_started_at: Optional[int] = None) -> dict[str, Any]:
    d = asdict(task)
    # Derived age metrics so the UI can colour stale cards without client deltas.
    try:
        d["age"] = kanban_db.task_age(task)
    except Exception:
        d["age"] = {"created_age_seconds": None, "started_age_seconds": None, "time_to_complete_seconds": None}
    # Latest non-null run summary (workers hand off via ``task_runs.summary``, not ``tasks.result``).
    d["latest_summary"] = latest_summary
    # Start of the current task_runs row (``tasks.started_at`` is the FIRST-EVER
    # start; after a retry the run clock must tick from the fresh run).
    d["current_run_started_at"] = current_run_started_at
    return d
