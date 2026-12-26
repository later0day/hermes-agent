"""Stable dashboard attachment payloads without exposing additional record fields."""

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
