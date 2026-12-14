"""Hosted-room manual task DAG integration tests."""

from __future__ import annotations

from pathlib import Path
from gateway import hosted_rooms
from tui_gateway import hosted_room_dag
from tui_gateway.hosted_room_service import HostedRoomService
from ._support import (
    _FakeRPC,
    _server,
    _wait_for,
)


def test_c5_manual_dag_task_auto_dispatches_and_completes_closing_the_loop(
    tmp_path: Path, store,
):
    """C5: a manual task DAG drives real member turns without a decider.

    Two manual tasks (t2 blocked by t1), each subject targeting one worker via
    ``@handle``. With the room otherwise idle, ``prepare_room`` must:
      1. auto-dispatch t1 (lowest seq, unblocked) → its worker turn settles →
         the sweep completes t1, which unblocks t2;
      2. auto-dispatch t2 → its worker turn settles → t2 completes.
    Proven end to end through the real runtime loop (no manual ticks): each
    task ends ``completed`` with the right owner, and the log carries the
    ``message.user`` anchor + the worker's ``message.member`` reply on each
    per-task ``dagtask:`` thread.
    """

    from gateway import room_task_dag as dag

    db = tmp_path / "state.db"
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.rpc = _FakeRPC()
    service.runtime.rpc = service.rpc
    service.local_profiles = lambda: ("default", "backend", "frontend")
    service.create_room(
        room_id="room-1",
        name="DAG room",
        members=[
            {"member_id": "backend", "profile": "backend", "handle": "backend"},
            {
                "member_id": "frontend",
                "profile": "frontend",
                "handle": "frontend",
            },
        ],
    )
    dag.create_task(
        db, room_id="room-1", subject="@backend build the API", task_id="t1"
    )
    dag.create_task(
        db,
        room_id="room-1",
        subject="@frontend build the UI",
        task_id="t2",
        blocked_by=["t1"],
    )

    service.start()
    try:
        _wait_for(
            lambda: dag.get_task(db, room_id="room-1", task_id="t2")["status"]
            == "completed",
            timeout=8.0,
        )
    finally:
        assert service.stop(timeout=2.0)

    t1 = dag.get_task(db, room_id="room-1", task_id="t1")
    t2 = dag.get_task(db, room_id="room-1", task_id="t2")
    assert t1["status"] == "completed" and t1["owner"] == "backend"
    assert t2["status"] == "completed" and t2["owner"] == "frontend"

    log = [
        (event["kind"], (event.get("payload") or {}).get("thread_id"))
        for event in service._events("room-1")
    ]
    for expected in (
        ("message.user", "dagtask:t1"),
        ("message.member", "dagtask:t1"),
        ("message.user", "dagtask:t2"),
        ("message.member", "dagtask:t2"),
    ):
        assert expected in log, f"missing {expected} in {log}"
    anchors = [
        (event.get("payload") or {}).get("text")
        for event in service._events("room-1")
        if event["kind"] == "message.user"
    ]
    assert anchors == ["@backend build the API", "@frontend build the UI"]

def test_c5_dag_completion_waits_for_settled_claimed_worker_reply(
    tmp_path: Path, store,
):
    """A decider dispatch message must not complete its worker-owned DAG task.

    Publication appends message.member before turn.settled, so even the worker's
    visible reply is insufficient until its terminal event commits it.
    """

    from gateway import room_task_dag as dag

    db = tmp_path / "state.db"
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.local_profiles = lambda: ("lead", "backend")
    service.create_room(
        room_id="room-1",
        name="DAG room with decider",
        members=[
            {
                "member_id": "lead-id",
                "profile": "lead",
                "handle": "lead",
                "role": "decider",
            },
            {
                "member_id": "backend-id",
                "profile": "backend",
                "handle": "backend",
            },
        ],
    )
    dag.create_task(
        db, room_id="room-1", subject="@backend inspect it", task_id="t1"
    )
    assert dag.claim_task_for_dispatch(
        db,
        room_id="room-1",
        task_id="t1",
        owner="backend",
        dispatch_thread_id="dagtask:t1",
    ) is not None
    room = hosted_rooms.room_state(store, placement="profile", room_id="room-1")

    def append(*, event_id: str, kind: str, actor: dict, payload: dict) -> None:
        hosted_rooms.append_event(
            store,
            placement="profile",
            room_id="room-1",
            event_id=event_id,
            kind=kind,
            actor=actor,
            payload=payload,
            authority_gateway_id=str(room["authority_gateway_id"]),
            authority_epoch=int(room["authority_epoch"]),
        )

    append(
        event_id="decider-message",
        kind="message.member",
        actor={"kind": "member", "id": "lead-id", "profile": "lead"},
        payload={
            "member_id": "lead-id",
            "thread_id": "dagtask:t1",
            "text": "@backend inspect it",
        },
    )
    hosted_room_dag.sweep_completed(service, room)
    assert dag.get_task(db, room_id="room-1", task_id="t1")["status"] == "in_progress"

    append(
        event_id="worker-message",
        kind="message.member",
        actor={"kind": "member", "id": "backend-id", "profile": "backend"},
        payload={
            "member_id": "backend-id",
            "thread_id": "dagtask:t1",
            "text": "@lead done",
        },
    )
    hosted_room_dag.sweep_completed(service, room)
    assert dag.get_task(db, room_id="room-1", task_id="t1")["status"] == "in_progress"

    append(
        event_id="worker-terminal",
        kind="turn.settled",
        actor={"kind": "gateway", "id": str(room["authority_gateway_id"])},
        payload={
            "member_id": "backend-id",
            "thread_id": "dagtask:t1",
            "message_event_id": "worker-message",
        },
    )
    hosted_room_dag.sweep_completed(service, room)
    assert dag.get_task(db, room_id="room-1", task_id="t1")["status"] == "completed"

def test_c5_ambiguous_subject_is_not_auto_dispatched(tmp_path: Path, store):
    """A DAG task whose subject names no single worker stays pending.

    Auto-dispatch requires exactly one ``@handle`` target; a bare subject (or a
    multi-mention one) must never be claimed, so the room stays quiet.
    """

    from gateway import room_task_dag as dag

    db = tmp_path / "state.db"
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.rpc = _FakeRPC()
    service.runtime.rpc = service.rpc
    service.local_profiles = lambda: ("default", "backend", "frontend")
    service.create_room(
        room_id="room-1",
        name="DAG room",
        members=[
            {"member_id": "backend", "profile": "backend", "handle": "backend"},
            {
                "member_id": "frontend",
                "profile": "frontend",
                "handle": "frontend",
            },
        ],
    )
    # No @handle → no unambiguous owner.
    dag.create_task(db, room_id="room-1", subject="do something", task_id="t1")
    # Two @handles → ambiguous, also skipped.
    dag.create_task(
        db, room_id="room-1", subject="@backend @frontend both", task_id="t2"
    )

    binding = service.bindings()[0]
    service.prepare_room(binding)
    service.prepare_room(binding)

    assert dag.get_task(db, room_id="room-1", task_id="t1")["status"] == "pending"
    assert dag.get_task(db, room_id="room-1", task_id="t2")["status"] == "pending"
    kinds = [event["kind"] for event in service._events("room-1")]
    assert "message.user" not in kinds

def test_c5_unroutable_head_does_not_block_later_valid_task(tmp_path: Path, store):
    from gateway import room_task_dag as dag

    db = tmp_path / "state.db"
    service = HostedRoomService(_server(), store=store, placement="profile")
    service.rpc = _FakeRPC()
    service.runtime.rpc = service.rpc
    service.local_profiles = lambda: ("default", "backend", "frontend")
    service.create_room(
        room_id="room-1",
        name="DAG room",
        members=[
            {"member_id": "backend", "profile": "backend", "handle": "backend"},
            {
                "member_id": "frontend",
                "profile": "frontend",
                "handle": "frontend",
            },
        ],
    )
    dag.create_task(db, room_id="room-1", subject="missing target", task_id="t1")
    dag.create_task(
        db, room_id="room-1", subject="@backend valid work", task_id="t2"
    )

    service.start()
    try:
        _wait_for(
            lambda: dag.get_task(db, room_id="room-1", task_id="t2")["status"]
            == "completed",
            timeout=8.0,
        )
    finally:
        assert service.stop(timeout=2.0)

    assert dag.get_task(db, room_id="room-1", task_id="t1")["status"] == "pending"
    t2 = dag.get_task(db, room_id="room-1", task_id="t2")
    assert t2["status"] == "completed"
    assert t2["owner"] == "backend"
