"""Hosted-room integration with the real TUI runtime."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from gateway import hosted_rooms
from tui_gateway.hosted_room_service import HostedRoomService
from persistence_assembly import open_persistence
from persistence_assembly import profile_scope
from ._support import (
    _server,
    _wait_for,
)


def test_real_service_runtime_rpc_prompt_agent_terminal_publication_e2e(
    tmp_path: Path, monkeypatch, request
):
    """The real turn's terminal callback commits SQLite before its settled session.info."""

    import tui_gateway.server as real_server

    home = tmp_path / ".hermes"
    (home / "profiles" / "ops").mkdir(parents=True)
    (home / "profiles" / "reviewer").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    seen_prompts: list[str] = []

    class _DeterministicAgent:
        session_id = ""
        model = "deterministic-model"
        provider = "deterministic"
        base_url = ""
        api_key = ""
        api_mode = ""
        _config_context_length = None
        interim_assistant_callback = None

        def clear_interrupt(self):
            return None

        def run_conversation(
            self,
            prompt,
            *,
            conversation_history=None,
            stream_callback=None,
            persist_user_message=None,
            task_id=None,
        ):
            del conversation_history, persist_user_message, task_id
            seen_prompts.append(str(prompt))
            if stream_callback is not None:
                stream_callback("worker done")
            return {
                "final_response": "worker done",
                "messages": [
                    {"role": "user", "content": str(prompt)},
                    {"role": "assistant", "content": "worker done"},
                ],
                "completed": True,
            }

    def _schedule_build(sid):
        session = real_server._sessions[sid]
        agent = _DeterministicAgent()
        agent.session_id = session["session_key"]
        session["agent"] = agent
        session["agent_ready"].set()

    monkeypatch.setattr(real_server, "_schedule_agent_build", _schedule_build)
    monkeypatch.setattr(real_server, "_start_agent_build", lambda _sid, _session: None)
    monkeypatch.setattr(real_server, "_schedule_session_cap_enforcement", lambda: None)
    monkeypatch.setattr(real_server, "_ensure_active_session_slot", lambda *_args: None)
    monkeypatch.setattr(real_server, "_sync_agent_model_with_config", lambda *_args: None)
    monkeypatch.setattr(real_server, "_sync_agent_compression_with_config", lambda *_args: None)
    monkeypatch.setattr(real_server, "_sync_bot_capabilities", lambda *_args: None)
    monkeypatch.setattr(real_server, "make_stream_renderer", lambda _cols: None)
    monkeypatch.setattr(real_server, "render_message", lambda _raw, _cols: None)
    monkeypatch.setattr(real_server, "_get_usage", lambda _agent: {})
    emitted = []
    settled_info_observations = []

    class _CaptureTransport:
        def write(self, frame):
            emitted.append(frame)
            params = frame.get("params") or {}
            payload = params.get("payload") or {}
            if (
                frame.get("method") == "event"
                and params.get("type") == "session.info"
                and payload.get("running") is False
            ):
                with sqlite3.connect(db) as conn:
                    turn_settled_persisted = conn.execute(
                        """SELECT 1 FROM hosted_room_events
                           WHERE room_id = 'room-e2e' AND kind = 'turn.settled'
                           LIMIT 1"""
                    ).fetchone() is not None
                settled_info_observations.append((params, turn_settled_persisted))
            return True

    monkeypatch.setattr(real_server, "_stdio_transport", _CaptureTransport())

    with real_server._sessions_lock:
        prior_sessions = dict(real_server._sessions)
        real_server._sessions.clear()

    def _restore_sessions():
        with real_server._sessions_lock:
            real_server._sessions.clear()
            real_server._sessions.update(prior_sessions)

    request.addfinalizer(_restore_sessions)
    service = None
    try:
        db = hosted_rooms.default_db_path()
        store = open_persistence(profile_scope(home=home))
        request.addfinalizer(store.close)
        service = HostedRoomService(real_server, store=store, placement="shared")
        service.local_profiles = lambda: ("ops", "reviewer")
        service.create_room(
            room_id="room-e2e",
            name="Production chain",
            members=[
                {"member_id": "ops", "profile": "ops", "handle": "ops"},
                {
                    "member_id": "reviewer",
                    "profile": "reviewer",
                    "handle": "reviewer",
                },
            ],
        )
        from gateway import room_mirror_db
        from gateway.config import Platform
        from gateway.platforms.base import MessageEvent
        from gateway.run import GatewayRunner
        from gateway.session import SessionSource
        from tui_gateway import methods_groups
        import asyncio

        room_mirror_db.create_sub(
            db,
            room_id="room-e2e",
            platform="telegram",
            chat_id="chat-e2e",
            inbound=True,
        )
        monkeypatch.setattr(
            methods_groups, "get_hosted_room_service", lambda: service
        )
        inbound = MessageEvent(
            text="@ops execute the production chain",
            message_id="external-1",
            source=SessionSource(
                platform=Platform.TELEGRAM,
                user_id="platform-user",
                chat_id="chat-e2e",
                chat_type="group",
            ),
        )
        runner = GatewayRunner.__new__(GatewayRunner)
        # The gateway's mirror watcher loads the in-memory inbound index at startup (and /room mirror refreshes it);
        # an unbound chat is rejected from that index before any I/O, so mirror the watcher here.
        runner._reload_room_inbound_sources()
        service.start()
        assert asyncio.run(
            runner._maybe_route_inbound_to_room(inbound, inbound.source)
        ) is None
        # Platform redelivery must route idempotently, never mint another turn.
        assert asyncio.run(
            runner._maybe_route_inbound_to_room(inbound, inbound.source)
        ) is None
        _wait_for(
            lambda: any(
                event["kind"] == "message.member"
                for event in service._events("room-e2e")
            ),
            timeout=8.0,
        )
    finally:
        if service is not None:
            assert service.stop(timeout=3.0)

    with real_server._sessions_lock:
        run_threads = [
            session.get("_run_thread") for session in real_server._sessions.values()
        ]
    for run_thread in run_threads:
        if run_thread is not None:
            run_thread.join(timeout=5.0)
            assert not run_thread.is_alive()

    events = service._events("room-e2e")
    completed = [
        frame["params"]
        for frame in emitted
        if frame.get("method") == "event"
        and (frame.get("params") or {}).get("type") == "message.complete"
    ]
    assert len(completed) == 1
    final_infos = [
        (params, turn_settled_persisted)
        for params, turn_settled_persisted in settled_info_observations
        if params["session_id"] == completed[0]["session_id"]
        and params["seq"] > completed[0]["seq"]
    ]
    assert len(final_infos) == 1
    settled_info, turn_settled_persisted = final_infos[0]
    assert settled_info["payload"]["running"] is False
    assert turn_settled_persisted is True

    member = next(event for event in events if event["kind"] == "message.member")
    assert member["actor"] == {"kind": "member", "id": "ops", "profile": "ops"}
    assert member["payload"]["text"] == "worker done"
    assert any(event["kind"] == "turn.settled" for event in events)
    assert sum(event["kind"] == "message.user" for event in events) == 1
    user_event = next(event for event in events if event["kind"] == "message.user")
    assert user_event["actor"] == {"kind": "user", "id": "platform-user"}
    assert user_event["payload"]["thread_id"].startswith("inbound:")
    assert member["payload"]["thread_id"] == user_event["payload"]["thread_id"]
    assert len(seen_prompts) == 1
    assert "execute the production chain" in seen_prompts[0]
    resolved = service.rpc.resolve_exact(
        profile="ops", title="Group: room-e2e", source="bot_room"
    )
    assert resolved is not None
    assert settled_info["payload"]["stored_session_id"] == resolved["session_id"]
    assert settled_info["payload"]["profile_name"] == "ops"
    with real_server._sessions_lock:
        assert len(real_server._sessions) == 1

def test_f1_decider_member_is_restricted_to_orchestration_only_tools(
    tmp_path: Path, monkeypatch, store
):
    """A decider member's live agent is built with orchestration-only tools.

    This is the hard, build-time enforcement of the decider's "schedule-only"
    contract — the Hermes analogue of Claude Code's applyCoordinatorToolFilter.
    A decider bound to a full engineer profile (file/terminal/code_execution/
    web/browser) has those stripped down to the orchestration allow-set
    (bot_room/todo/clarify), always retaining bot_room so it can still @mention
    and speak. Generic delegation is stripped because Room workers must be
    dispatched through the durable @mention protocol, not ephemeral subagents.
    A worker in the same room keeps its full toolset.
    """

    from tui_gateway import server as tui_server

    service = HostedRoomService(_server(), store=store, placement="profile")
    service.local_profiles = lambda: ("lead", "backend")
    service.create_room(
        room_id="room-1",
        name="Decider room",
        members=[
            {
                "member_id": "lead",
                "profile": "lead",
                "handle": "lead",
                "role": "decider",
            },
            {"member_id": "backend", "profile": "backend", "handle": "backend"},
        ],
    )

    full_engineer = [
        "bot_room",
        "browser",
        "clarify",
        "code_execution",
        "delegation",
        "file",
        "terminal",
        "todo",
        "web",
    ]

    def _room_session(profile: str) -> dict:
        return {
            "source": "bot_room",
            "title": "Group: room-1",
            "profile_home": str(tmp_path / "profiles" / profile),
        }

    def _room_toolsets(session: dict, toolsets):
        return tui_server._room_decider_toolset_filter(
            session, toolsets, persistence=store, placement="profile")

    # Decider: intersected with the orchestration-only allow-set — the write /
    # execution / browsing toolsets are gone, the room voice survives.
    decider_tools = _room_toolsets(
        _room_session("lead"), list(full_engineer)
    )
    assert decider_tools == ["bot_room", "clarify", "todo"]
    assert "file" not in decider_tools
    assert "terminal" not in decider_tools
    assert "code_execution" not in decider_tools
    assert "browser" not in decider_tools
    assert "bot_room" in decider_tools
    assert "delegation" not in decider_tools

    # Worker: untouched — the same full engineer toolset passes through.
    worker_tools = _room_toolsets(
        _room_session("backend"), list(full_engineer)
    )
    assert worker_tools == full_engineer

    # A decider bound to "every toolset enabled" (base None) still collapses to
    # exactly the orchestration allow-set — it can never gain write tools.
    decider_from_all = _room_toolsets(
        _room_session("lead"), None
    )
    assert decider_from_all == ["bot_room", "clarify", "todo"]

    # Normal sessions are untouched. A malformed bot_room session fails closed
    # because its worker/decider role cannot be positively established.
    assert (
        _room_toolsets(
            {"source": "desktop", "title": "Group: room-1"}, list(full_engineer)
        )
        == full_engineer
    )
    assert _room_toolsets(
        {"source": "bot_room", "title": "Untitled"}, list(full_engineer)
    ) == ["bot_room", "clarify", "todo"]

    # Regression (real-E2E): ``session.create`` stashes the room name under
    # ``pending_title`` — not ``title`` — because no DB row exists yet at the
    # ``_make_agent`` build seam (the row is created lazily on the first
    # prompt). An earlier revision read only ``title``, so the decider's first
    # LIVE turn fell open and received the FULL engineer toolset (file /
    # terminal / code_execution). The filter must bind off ``pending_title``
    # too, or F1 silently no-ops on turn one. This is exactly the seam that a
    # real qwen-plus room run exposed.
    decider_pending = _room_toolsets(
        {
            "source": "bot_room",
            "pending_title": "Group: room-1",
            "profile_home": str(tmp_path / "profiles" / "lead"),
        },
        list(full_engineer),
    )
    assert decider_pending == ["bot_room", "clarify", "todo"]
    worker_pending = _room_toolsets(
        {
            "source": "bot_room",
            "pending_title": "Group: room-1",
            "profile_home": str(tmp_path / "profiles" / "backend"),
        },
        list(full_engineer),
    )
    assert worker_pending == full_engineer

    unknown_profile = _room_toolsets(
        {
            "source": "bot_room",
            "pending_title": "Group: room-1",
            "profile_home": str(tmp_path / "profiles" / "unknown"),
        },
        list(full_engineer),
    )
    assert unknown_profile == ["bot_room", "clarify", "todo"]

    monkeypatch.setattr(
        "gateway.hosted_rooms.room_state",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("db unavailable")),
    )
    unavailable = _room_toolsets(
        _room_session("backend"), list(full_engineer)
    )
    assert unavailable == ["bot_room", "clarify", "todo"]
