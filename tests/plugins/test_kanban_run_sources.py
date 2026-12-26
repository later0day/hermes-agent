"""Read-only board facts distinguish current implementation and review runs."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def client(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    path = Path(__file__).resolve().parents[2] / "plugins/kanban/dashboard/plugin_api.py"
    spec = importlib.util.spec_from_file_location("kanban_run_sources_api", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    app = FastAPI()
    app.include_router(module.router, prefix="/k")
    return TestClient(app)


def _board_task(client, task_id):
    return next(task for column in client.get("/k/board").json()["columns"]
                for task in column["tasks"] if task["id"] == task_id)


def test_review_provenance_follows_current_run_without_changing_status(client):
    tid = client.post("/k/tasks", json={"title": "Review lifecycle", "assignee": "builder"}).json()["task"]["id"]
    with kbc.connect_closing() as conn:
        assert kb.claim_task(conn, tid)
    assert _board_task(client, tid)["current_run_source_status"] == "ready"
    with kbc.connect_closing() as conn:
        assert kb.request_review(conn, tid, summary="Evidence ready", force=True)
        assert kb.claim_review_task(conn, tid)
        current_run = kb.get_task(conn, tid).current_run_id
    board = _board_task(client, tid)
    detail = client.get(f"/k/tasks/{tid}").json()["task"]
    assert board["status"] == detail["status"] == "running"
    assert board["current_run_source_status"] == detail["current_run_source_status"] == "review"
    with kbc.connect_closing() as conn:
        assert kb.get_task(conn, tid).current_run_id == current_run
        assert kb.request_changes(conn, tid, reason="Improve coverage")[0]
        assert kb.claim_task(conn, tid)
    assert _board_task(client, tid)["current_run_source_status"] == "ready"


def test_missing_current_claim_does_not_reuse_old_review_evidence(client):
    tid = client.post("/k/tasks", json={"title": "Legacy task", "assignee": "builder"}).json()["task"]["id"]
    with kbc.connect_closing() as conn:
        assert kb.request_review(conn, tid, summary="Ready for review", force=True)
        assert kb.claim_review_task(conn, tid)
        assert kb.request_changes(conn, tid, reason="Implement changes")[0]
        assert kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        conn.execute("DELETE FROM task_events WHERE task_id = ? AND run_id = ? AND kind = 'claimed'", (tid, run_id))
        conn.commit()
    assert _board_task(client, tid)["current_run_source_status"] is None
    assert client.get(f"/k/tasks/{tid}").json()["task"]["current_run_source_status"] is None


def test_dependency_facts_follow_real_gate_and_are_read_only(client):
    parent = client.post("/k/tasks", json={"title": "Parent", "triage": True}).json()["task"]["id"]
    child = client.post("/k/tasks", json={"title": "Child", "parents": [parent]}).json()["task"]["id"]
    assert _board_task(client, child)["pending_dependency_count"] == 1
    assert client.get(f"/k/tasks/{child}").json()["task"]["status"] == "todo"
    with kbc.connect_closing() as conn:
        assert kb.archive_task(conn, parent)
    assert _board_task(client, child)["pending_dependency_count"] == 0
