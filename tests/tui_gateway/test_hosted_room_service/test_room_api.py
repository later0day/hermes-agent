"""Hosted-room public API and cross-process action tests."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from gateway import hosted_room_driver as driver
from gateway import hosted_rooms
from tui_gateway.hosted_room_service import HostedRoomService
from persistence.gateway.hosted_rooms import HostedTaskIdentity
from ._support import (
    _FakeRPC,
    _server,
)


def test_local_room_approval_uses_the_exact_hidden_session(tmp_path: Path, monkeypatch, store):
    service = HostedRoomService(_server(), store=store, placement="profile")
    monkeypatch.setattr(driver, "list_tasks", lambda *_a, **_kw: [{
        "identity": HostedTaskIdentity("room-1", "task-local-1", "thread-1", "turn-1"),
        "execution_generation": 1, "status": "running", "payload": {"target_profile": "local"}}])
    rpc = _FakeRPC()
    service.rpc = rpc
    service.runtime.rpc = rpc
    service._set_pending_action(
        "room-1",
        "local",
        {
            "kind": "approval",
            "task_id": "task-local-1",
            "execution_generation": 1,
            "session_id": "local-session",
            "request_id": "approval-local-1",
            "approval": {
                "description": "Run focused tests",
                "command": "pytest -q tests/focused",
                "choices": ["once", "deny"],
            },
        },
    )

    assert service.approve_room_task(
        "room-1",
        member_id="local",
        task_id="task-local-1",
        execution_generation=1,
        choice="once",
        request_id="approval-local-1",
    ) == {"resolved": 1}
    assert rpc.approvals == [
        {
            "session_id": "local-session",
            "request_id": "approval-local-1",
            "choice": "once",
        }
    ]
    assert service.status("room-1")["pending_actions"] == []

def test_local_profiles_skips_delete_tombstones_and_dot_dirs(tmp_path: Path, store):
    """`hermes profile delete` leaves ``profiles/.deleted/<name>``; neither the tombstone dir, a
    tombstoned profile, nor a marker-less cron shell is a roster member (#106847: ``.deleted``
    failed validate_roster every cycle; #99392: side-effect dirs listed as bots)."""
    from hermes_constants import mark_named_profile_deleted

    profiles = tmp_path / "profiles"
    (profiles / "ops").mkdir(parents=True)
    (profiles / "ops" / "config.yaml").write_text("{}\n", encoding="utf-8")
    (profiles / "gone").mkdir()
    (profiles / "gone" / "config.yaml").write_text("{}\n", encoding="utf-8")
    mark_named_profile_deleted(profiles / "gone")
    assert (profiles / ".deleted").is_dir()
    (profiles / "shell" / "cron").mkdir(parents=True)

    service = HostedRoomService(_server(), store=store, placement="shared")

    assert service.local_profiles() == ("default", "ops")

def test_topology_projects_decider_and_worker_roles_for_dashboard(store):
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.local_profiles = lambda: ("lead", "worker")
    service.create_room(
        room_id="role-room",
        name="Role room",
        members=[
            {"member_id": "lead", "profile": "lead", "handle": "lead", "role": "decider"},
            {"member_id": "worker", "profile": "worker", "handle": "worker", "role": "worker"},
        ],
    )

    topology = service.topology("role-room")
    assert [(member["handle"], member["role"]) for member in topology["members"]] == [
        ("lead", "team_lead"),
        ("worker", "teammate"),
    ]
    assert topology["team_lead_id"] == "lead"

def test_send_with_recipient_rejects_non_member_before_append(store):
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.local_profiles = lambda: ("lead", "worker")
    service.create_room(
        room_id="recipient-room",
        name="Recipient room",
        members=[
            {"member_id": "lead", "profile": "lead", "handle": "Lead", "role": "decider"},
            {"member_id": "worker", "profile": "worker", "handle": "worker", "role": "worker"},
        ],
    )

    with pytest.raises(hosted_rooms.HostedRoomError, match="recipient is not a member"):
        service.send(
            room_id="recipient-room",
            event_id="unknown-recipient",
            payload={"text": "@missing do work", "thread_id": "thread"},
            recipient="missing",
        )
    assert not any(event["event_id"] == "unknown-recipient" for event in service._events("recipient-room"))

    service.prepare_room = lambda _binding: None
    service.runtime = SimpleNamespace(wakeup=lambda: None)
    accepted = service.send(
        room_id="recipient-room",
        event_id="known-recipient",
        payload={"text": "@Lead plan work", "thread_id": "thread"},
        recipient="lead",
    )
    assert accepted["event_id"] == "known-recipient"

def test_send_to_room_with_deleted_member_profile_is_stored_once_without_raising(store):
    """A member whose profile was deleted leaves a roster that no longer validates. send() must not answer
    "error" for a message it already committed (every retry would stack another one): upstream #143239 stores
    the Send once and lets the room driver report the stall in the room."""
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.local_profiles = lambda: ("lead", "worker")
    service.create_room(
        room_id="orphan-room", name="Orphan room",
        members=[{"member_id": "lead", "profile": "lead", "handle": "lead", "role": "decider"},
                 {"member_id": "worker", "profile": "worker", "handle": "worker"}])
    service.local_profiles = lambda: ("lead",)  # `worker` was deleted

    sent = service.send(room_id="orphan-room", event_id="after-delete",
                        payload={"text": "@worker hi", "thread_id": "thread"}, recipient="worker")
    assert sent["kind"] == "message.user"
    assert [event["event_id"] for event in service._events("orphan-room")].count("after-delete") == 1

def test_dashboard_relays_exact_approval_to_separate_gateway_process(tmp_path: Path, store):
    db = tmp_path / "state.db"
    gateway = HostedRoomService(_server(), store=store, placement="profile")
    gateway.rpc = _FakeRPC()
    gateway.runtime.rpc = gateway.rpc
    gateway.rpc.owns_session = lambda session_id: session_id == "owner-session"
    gateway.local_profiles = lambda: ("default", "ops")
    gateway.create_room(
        room_id="room-1",
        name="Cross-process approval",
        members=[
            {"member_id": "default", "profile": "default", "handle": "default"},
            {"member_id": "ops", "profile": "ops", "handle": "ops"},
        ],
    )
    gateway.send(
        room_id="room-1",
        event_id="user-1",
        payload={"text": "@ops inspect", "thread_id": "thread-1"},
    )
    task = driver.list_tasks(store, placement="profile", room_id="room-1", status="queued")[0]
    lease = driver.acquire_lease(
        store,
        placement="profile",
        room_id="room-1",
        gateway_id=gateway.bindings()[0].gateway_id,
        authority_epoch=1,
        process_generation="gateway-process",
        ttl_seconds=30,
        clock=time.time,
    )
    attempt = driver.start_task(
        store,
        task["identity"],
        lease,
        placement="profile",
        expected_cancel_generation=0,
        clock=time.time,
    )
    member_id = str(task["payload"]["target_member_id"])
    gateway._set_pending_action(
        "room-1",
        member_id,
        {
            "kind": "approval",
            "task_id": task["identity"].task_id,
            "execution_generation": attempt.execution_generation,
            "session_id": "owner-session",
            "request_id": "request-1",
            "approval": {
                "request_id": "request-1",
                "description": "dangerous command",
            },
        },
    )

    dashboard = HostedRoomService(_server(), store=store, placement="profile")
    dashboard.rpc = _FakeRPC()
    dashboard.runtime.rpc = dashboard.rpc
    dashboard.rpc.owns_session = lambda _session_id: False
    action = dashboard.pending_actions("room-1")["actions"][0]
    assert action["kind"] == "permission"
    assert dashboard.handle_action(
        "room-1", action["action_id"], "approve"
    ) == {"ok": True, "message": "Action decision queued"}
    assert dashboard.handle_action(
        "room-1", action["action_id"], "approve"
    ) == {"ok": True, "message": "Action decision already recorded"}
    conflict = dashboard.handle_action(
        "room-1", action["action_id"], "deny"
    )
    assert conflict == {
        "ok": False,
        "message": "Action already has a different decision",
    }
    assert dashboard.rpc.approvals == []

    assert gateway._relay_action_decisions_once() == 1
    assert gateway.rpc.approvals == [
        {
            "session_id": "owner-session",
            "request_id": "request-1",
            "choice": "once",
        }
    ]
    assert dashboard.pending_actions("room-1")["actions"] == []

    # A queued choice is fenced by its task generation even if a replacement
    # action accidentally reuses the same external request id.
    from gateway import hosted_room_actions

    hosted_room_actions.request_action_decision(
        db,
        room_id="room-1",
        member_id=member_id,
        action_id="request-2",
        decision={
            "choice": "deny",
            "task_id": "old-task",
            "execution_generation": 1,
            "request_id": "request-2",
        },
    )
    gateway._set_pending_action(
        "room-1",
        member_id,
        {
            "kind": "approval",
            "task_id": "replacement-task",
            "execution_generation": 2,
            "session_id": "owner-session",
            "request_id": "request-2",
        },
    )
    assert gateway._relay_action_decisions_once() == 1
    assert len(gateway.rpc.approvals) == 1
    assert hosted_room_actions.load_undelivered_decisions(db) == []
