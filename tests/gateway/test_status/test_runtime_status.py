"""Runtime status persistence, writer, and timestamp tests."""


import json
import os
import threading
from datetime import UTC
from pathlib import Path

import pytest

from gateway import status


class TestGatewayRuntimeStatus:
    def test_clear_profile_platforms_preserves_primary_entries(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        (tmp_path / "gateway_state.json").write_text(
            json.dumps({
                "platforms": {
                    "telegram": {"state": "connected"},
                    "reviewer:discord": {
                        "state": "fatal",
                        "error_code": "duplicate_credential",
                    },
                }
            }),
            encoding="utf-8",
        )

        status.write_runtime_status(clear_profile_platforms=True)

        payload = status.read_runtime_status()
        assert payload["platforms"] == {"telegram": {"state": "connected"}}

    def test_clear_profile_platforms_and_write_are_one_atomic_update(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        (tmp_path / "gateway_state.json").write_text(
            json.dumps({
                "platforms": {
                    "old:discord": {"state": "fatal"},
                    "telegram": {"state": "connected"},
                }
            }),
            encoding="utf-8",
        )

        status.write_runtime_status(
            platform="reviewer:slack",
            platform_state="connected",
            clear_profile_platforms=True,
        )

        platforms = status.read_runtime_status()["platforms"]
        assert set(platforms) == {"telegram", "reviewer:slack"}
        assert platforms["telegram"] == {"state": "connected"}
        assert platforms["reviewer:slack"]["state"] == "connected"

    def test_platform_writes_are_stamped_with_writer_identity(
        self, tmp_path, monkeypatch
    ):
        # The /api/status cross-profile aggregation must distinguish entries
        # written by the CURRENT process from entries preserved across a
        # restart (a wall-clock freshness window admits stale failures
        # written moments before a fast restart).  Every platform write is
        # therefore stamped with the writer's (pid, start_time) identity —
        # the same PID-reuse fingerprint the liveness checks use — so
        # ownership is exact equality, not clock heuristics.
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        status.write_runtime_status(platform="telegram", platform_state="connected")

        entry = status.read_runtime_status()["platforms"]["telegram"]
        assert entry["writer_pid"] == os.getpid()
        assert entry["writer_start_time"] == status._get_process_start_time(
            os.getpid()
        )

    def test_clear_profile_platforms_repairs_malformed_platforms(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        (tmp_path / "gateway_state.json").write_text(
            json.dumps({"platforms": ["not", "a", "mapping"]}),
            encoding="utf-8",
        )

        status.write_runtime_status(clear_profile_platforms=True)

        assert status.read_runtime_status()["platforms"] == {}


    def test_write_runtime_status_overwrites_stale_pid_on_restart(self, tmp_path, monkeypatch):
        """Regression: setdefault() preserved stale PID from previous process (#1631)."""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        # Simulate a previous gateway run that left a state file with a stale PID
        state_path = tmp_path / "gateway_state.json"
        state_path.write_text(json.dumps({
            "pid": 99999,
            "start_time": 1000.0,
            "kind": "hermes-gateway",
            "platforms": {},
            "updated_at": "2025-01-01T00:00:00Z",
        }))

        status.write_runtime_status(gateway_state="running")

        payload = status.read_runtime_status()
        assert payload["pid"] == os.getpid(), "PID should be overwritten, not preserved via setdefault"
        assert payload["start_time"] != 1000.0, "start_time should be overwritten on restart"

    def test_write_runtime_status_overwrites_stale_argv_on_restart(self, tmp_path, monkeypatch):
        """Regression: gateway_state.json must not keep the previous launch argv."""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        state_path = tmp_path / "gateway_state.json"
        state_path.write_text(json.dumps({
            "pid": 99999,
            "start_time": 1000.0,
            "kind": "hermes-gateway",
            "argv": ["/old/path/hermes", "gateway", "run"],
            "platforms": {},
            "updated_at": "2025-01-01T00:00:00Z",
        }))

        monkeypatch.setattr(status.sys, "argv", ["/new/path/hermes", "gateway", "run"])
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 2000)

        status.write_runtime_status(gateway_state="running")

        payload = status.read_runtime_status()
        assert payload["argv"] == ["/new/path/hermes", "gateway", "run"]
        assert payload["pid"] == os.getpid()
        assert payload["start_time"] == 2000

    def test_write_runtime_status_records_gateway_runtime_marker(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setattr(status, "_current_process_is_gateway_runtime", False)
        monkeypatch.setattr(
            status.sys,
            "argv",
            ["python", "-m", "hermes_cli.main", "gateway", "restart"],
        )

        status.mark_current_process_as_gateway_runtime()
        status.write_runtime_status(gateway_state="running")

        payload = status.read_runtime_status()
        assert payload["runtime"] == "gateway-runtime"
        assert payload["argv"] == ["python", "-m", "hermes_cli.main", "gateway", "restart"]

    def test_runtime_status_running_pid_rejects_stale_record_for_supervisor_pid(self, monkeypatch):
        """Regression: stale profile runtime state must not mark s6 supervisors live.

        Docker per-profile supervision can leave a named profile with
        ``gateway_state=running`` metadata while the real gateway process is gone
        and the recorded PID now belongs to ``s6-supervise`` or ``s6-log``.  If
        the live command line is readable, it wins over the stale record argv.
        """
        payload = {
            "pid": 132,
            "start_time": 123,
            "gateway_state": "running",
            "kind": "hermes-gateway",
            "argv": ["/opt/hermes/.venv/bin/hermes", "gateway", "run", "--replace"],
        }

        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: "s6-supervise gateway-coder")

        assert status.get_runtime_status_running_pid(payload) is None

    def test_runtime_status_running_pid_uses_record_when_cmdline_unreadable(self, monkeypatch):
        """Keep the cross-platform fallback for hosts where cmdline is unavailable."""
        payload = {
            "pid": 132,
            "start_time": 123,
            "gateway_state": "running",
            "kind": "hermes-gateway",
            "argv": ["/opt/hermes/.venv/bin/hermes", "gateway", "run", "--replace"],
        }

        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)

        assert status.get_runtime_status_running_pid(payload) == 132

    def test_runtime_status_running_pid_rejects_pid_reused_by_other_profile(self, monkeypatch):
        """Regression (user report): a stale profile's recycled PID must not be
        reported running just because it now hosts a DIFFERENT profile's gateway.

        Per-profile Docker supervision: ``coder``'s gateway died leaving a
        ``gateway_state=running`` record at PID 139.  The OS then recycled 139
        onto the live *default* gateway (``hermes gateway run``).  The recorded
        ``start_time`` is absent (older state file), so the start-time PID-reuse
        guard does not catch it.  Without the profile scope the live command
        line still ``looks_like_gateway`` and ``coder`` is wrongly reported up.
        """
        payload = {
            "pid": 139,
            "gateway_state": "running",
            "kind": "hermes-gateway",
            "argv": ["hermes", "gateway", "run"],
        }
        coder_home = Path("/opt/data/profiles/coder")

        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: None)
        # PID 139 is now the live DEFAULT gateway (bare, no -p coder).
        monkeypatch.setattr(
            status, "_read_process_cmdline", lambda pid: "hermes gateway run --replace"
        )

        assert (
            status.get_runtime_status_running_pid(payload, expected_home=coder_home)
            is None
        )

    def test_runtime_status_running_pid_accepts_matching_profile_cmdline(self, monkeypatch):
        """A genuinely-live named gateway carries ``-p <profile>`` / ``--profile``
        on its command line and must be reported running for that profile."""
        payload = {
            "pid": 139,
            "gateway_state": "running",
            "kind": "hermes-gateway",
            "argv": ["hermes", "gateway", "run"],
            "start_time": 1000,
        }
        coder_home = Path("/opt/data/profiles/coder")

        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 1000)
        for cmdline in (
            "hermes -p coder gateway run --replace",
            "/opt/hermes/.venv/bin/hermes --profile coder gateway run --replace",
            "hermes_home=/opt/data/profiles/coder hermes gateway run --replace",
        ):
            monkeypatch.setattr(status, "_read_process_cmdline", lambda pid, c=cmdline: c)
            assert (
                status.get_runtime_status_running_pid(payload, expected_home=coder_home)
                == 139
            ), cmdline


    def test_command_line_belongs_to_profile_accepts_explicit_default(self):
        """``--profile default`` names THE DEFAULT PROFILE: a hand-written launchd plist that
        mirrors the named-profile service shape must still count as the default home's gateway
        (#100817), while a foreign ``-p coder`` keeps being rejected."""
        default_home = Path("/opt/hermes-data")
        for cmdline in (
            "hermes --profile default gateway run --replace --external-supervisor",
            "/opt/hermes/.venv/bin/hermes -p default gateway run",
        ):
            assert status._command_line_belongs_to_profile(cmdline, default_home) is True, cmdline
        assert status._command_line_belongs_to_profile("hermes -p coder gateway run", default_home) is False

    def test_command_line_belongs_to_profile_normalizes_separators(self):
        """A Windows argv renders HERMES_HOME with backslashes while the
        profile's Path may carry forward slashes (and, on Windows, vice
        versa).  The separator difference must not defeat the match."""
        home = Path("c:/opt/data/profiles/coder")
        cmdline = r"hermes_home=c:\opt\data\profiles\coder hermes gateway run --replace"
        assert status._command_line_belongs_to_profile(cmdline, home) is True

    def test_command_line_belongs_to_profile_rejects_sibling_homes(self):
        """A substring test let ``HERMES_HOME=/root/profiles/ops2`` satisfy the ``ops`` profile's
        predicate, so a stale state record could borrow the sibling's live gateway identity (same
        shape as the ``-p ops`` vs ``-p ops-2`` token rule) -- on the named AND the default branch
        (#115031). An exact or absent assignment still matches."""
        home = Path("/fixture/profiles/ops")
        for cmdline in (
            "HERMES_HOME=/fixture/profiles/ops2 hermes gateway run",
            "HERMES_HOME=/fixture/profiles/ops-backup hermes gateway run",
            "HERMES_HOME=/fixture/profiles/ops/2 hermes gateway run",
        ):
            assert not status._command_line_belongs_to_profile(cmdline, home), cmdline
        default_home = Path("/opt/hermes-data")
        assert not status._command_line_belongs_to_profile("HERMES_HOME=/opt/hermes-data2 hermes gateway run", default_home)
        assert status._command_line_belongs_to_profile("HERMES_HOME=/opt/hermes-data hermes gateway run", default_home)
        assert status._command_line_belongs_to_profile("hermes gateway run", default_home)

    def test_command_line_belongs_to_profile_matches_own_home_spellings_only(self):
        """Token-bounded value AND name: quoted values (ps/wmic re-quoting) and a trailing separator
        (systemd ``Environment=``, ``sh -c`` wrappers) are the same home; ``FOO=hermes_home=/x``
        embeds the name inside another token and is not an assignment."""
        home = Path("/opt/data/profiles/coder with space")
        assert status._command_line_belongs_to_profile(
            'hermes_home="/opt/data/profiles/coder with space" hermes gateway run', home)
        # /proc and psutil hand argv back space-joined, so an unquoted value with a space is cut at
        # the space by the token parser; the whole-home literal match must still claim it.
        assert status._command_line_belongs_to_profile(
            "HERMES_HOME=/opt/data/profiles/coder with space hermes gateway run", home)
        assert status._command_line_belongs_to_profile(
            r"HERMES_HOME=C:\Users\John Doe\.hermes hermes gateway run", Path(r"C:\Users\John Doe\.hermes"))
        assert not status._command_line_belongs_to_profile(
            "HERMES_HOME=/opt/data/profiles/coder with spaces hermes gateway run", home)
        home = Path("/fixture/profiles/ops")
        assert status._command_line_belongs_to_profile("HERMES_HOME=/fixture/profiles/ops/ hermes gateway run", home)
        assert status._command_line_belongs_to_profile("HERMES_HOME=/opt/hermes-data/ hermes gateway run", Path("/opt/hermes-data"))
        assert not status._command_line_belongs_to_profile("FOO=hermes_home=/fixture/profiles/ops hermes gateway run", home)


    def test_write_runtime_status_explicit_none_clears_stale_fields(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        status.write_runtime_status(
            gateway_state="startup_failed",
            exit_reason="stale error",
            platform="discord",
            platform_state="fatal",
            error_code="discord_timeout",
            error_message="stale platform error",
        )

        status.write_runtime_status(
            gateway_state="running",
            exit_reason=None,
            platform="discord",
            platform_state="connected",
            error_code=None,
            error_message=None,
        )

        payload = status.read_runtime_status()
        assert payload["gateway_state"] == "running"
        assert payload["exit_reason"] is None
        assert payload["platforms"]["discord"]["state"] == "connected"
        assert payload["platforms"]["discord"]["error_code"] is None
        assert payload["platforms"]["discord"]["error_message"] is None

    def test_write_runtime_status_does_not_clobber_other_live_gateway(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        current_pid = 111
        owner_pid = 222
        state_path = tmp_path / "gateway_state.json"
        state_path.write_text(json.dumps({
            "pid": owner_pid,
            "kind": "hermes-gateway",
            "runtime": "gateway-runtime",
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "restart"],
            "start_time": 200,
            "gateway_state": "running",
            "platforms": {
                "dingtalk": {
                    "state": "connected",
                    "updated_at": "2026-06-20T00:00:00+00:00",
                }
            },
            "updated_at": "2026-06-20T00:00:00+00:00",
        }), encoding="utf-8")

        monkeypatch.setattr(status.os, "getpid", lambda: current_pid)
        monkeypatch.setattr(status, "_pid_exists", lambda pid: pid == owner_pid)
        monkeypatch.setattr(
            status,
            "_get_process_start_time",
            lambda pid: 200 if pid == owner_pid else 100,
        )
        monkeypatch.setattr(status, "_looks_like_gateway_process", lambda pid: False)

        status.write_runtime_status(
            gateway_state="running",
            platform="dingtalk",
            platform_state="disconnected",
            error_code=None,
            error_message=None,
        )

        payload = status.read_runtime_status()
        assert payload["pid"] == owner_pid
        assert payload["platforms"]["dingtalk"]["state"] == "connected"

    @pytest.mark.parametrize("via", ["startup_stamp", "adapter_mark_connected"])
    def test_connected_clears_needs_attention_from_any_writer(self, tmp_path, monkeypatch, via):
        """The reconnect-loop escalation (needs_attention + retrying_since) must end on EVERY
        ``connected`` write, not only the watcher's. A gateway restart after an escalation stamps
        ``connected`` from the startup path / adapter, which left the flag sticky for weeks on a
        healthy Telegram record."""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        status.write_runtime_status(
            platform="telegram", platform_state="retrying", needs_attention=True,
            retrying_since="2026-08-30T07:53:47+00:00",
        )
        if via == "startup_stamp":
            status.write_runtime_status(
                platform="telegram", platform_state="connected", error_code=None, error_message=None)
        else:
            from gateway.platforms.base import BasePlatformAdapter
            adapter = object.__new__(type("_Adapter", (BasePlatformAdapter,), {
                m: (lambda *a, **k: None) for m in ("connect", "disconnect", "get_chat_info", "send")}))
            adapter._runtime_status_platform_key = "telegram"
            adapter._fatal_error_code = adapter._fatal_error_message = None
            adapter._fatal_error_retryable = True
            adapter._mark_connected()
        assert status.flush_runtime_status(timeout=2.0)
        entry = status.read_runtime_status()["platforms"]["telegram"]
        assert entry["state"] == "connected"
        assert entry["needs_attention"] is False
        assert entry["retrying_since"] is None


class TestRuntimeStatusBackgroundWriter:
    def test_blocked_write_does_not_block_publish_and_burst_coalesces(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        write_started = threading.Event()
        release_write = threading.Event()
        publish_returned = threading.Event()
        writes = []

        def controlled_write(_path, payload):
            writes.append(payload)
            if len(writes) == 1:
                write_started.set()
                assert release_write.wait(timeout=5.0)

        writer = status._RuntimeStatusWriter(write_fn=controlled_write)
        monkeypatch.setattr(status, "_runtime_status_writer", writer)

        def publish_initial_status():
            status.publish_runtime_status(
                platform="reviewer:slack", platform_state="fatal"
            )
            publish_returned.set()

        caller = threading.Thread(target=publish_initial_status)
        caller.start()
        try:
            assert write_started.wait(timeout=2.0)
            assert publish_returned.wait(timeout=2.0)
            status.publish_runtime_status(
                gateway_state="running",
                active_work=["telegram:dm:1"],
                multiplex_standalone_reason="single-profile",
            )
            status.publish_runtime_status(
                platform="telegram",
                platform_state="connected",
                ingress_url="https://example.test/p/default/telegram",
                listener_base="http://127.0.0.1:8080",
            )
            status.publish_runtime_status(drop_profile_platforms="reviewer")
            for active_agents in range(50):
                status.publish_runtime_status(active_agents=active_agents)
        finally:
            release_write.set()
            caller.join(timeout=2.0)

        assert writer.flush(timeout=2.0)
        assert len(writes) == 2
        final = writes[-1]
        assert final["gateway_state"] == "running"
        assert final["active_agents"] == 49
        assert final["active_work"] == ["telegram:dm:1"]
        assert final["multiplex_standalone_reason"] == "single-profile"
        assert "reviewer:slack" not in final["platforms"]
        assert final["platforms"]["telegram"]["ingress_url"].endswith("/telegram")
        assert final["platforms"]["telegram"]["listener_base"] == "http://127.0.0.1:8080"

    def test_sync_write_can_bound_a_blocked_persistence_wait(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        write_started = threading.Event()
        release_write = threading.Event()

        def blocked_write(_path, _payload):
            write_started.set()
            assert release_write.wait(timeout=5.0)

        writer = status._RuntimeStatusWriter(write_fn=blocked_write)
        monkeypatch.setattr(status, "_runtime_status_writer", writer)
        try:
            persisted = status.write_runtime_status(
                gateway_state="starting", wait_timeout=0.05
            )
            assert write_started.wait(timeout=2.0)
            assert persisted is False
        finally:
            release_write.set()
        assert writer.flush(timeout=2.0)
    def test_write_runtime_status_records_platform_metrics(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        status.write_runtime_status(
            platform="api_server",
            platform_state="connected",
            platform_metrics={
                "last_heartbeat": "2026-06-25T00:00:00+00:00",
                "metrics_today": {"requests": 3, "tokens": 42},
            },
        )

        payload = status.read_runtime_status()
        api_status = payload["platforms"]["api_server"]
        assert api_status["state"] == "connected"
        assert api_status["metrics"]["last_heartbeat"] == "2026-06-25T00:00:00+00:00"
        assert api_status["metrics"]["metrics_today"]["requests"] == 3
        assert api_status["metrics"]["metrics_today"]["tokens"] == 42


class TestNormalizeUpdatedAt:
    """Unit tests for the updated_at RFC3339|None normalization funnel."""

    def test_epoch_int_converts_to_utc_iso(self):
        from datetime import datetime, timezone

        result = status.normalize_updated_at(1750000000)
        assert isinstance(result, str)
        parsed = datetime.fromisoformat(result)
        assert parsed.tzinfo is not None
        assert parsed == datetime.fromtimestamp(1750000000, tz=UTC)


    def test_iso_with_z_suffix_accepted(self):
        from datetime import datetime, timezone

        result = status.normalize_updated_at("2026-07-21T12:00:00Z")
        assert result is not None
        parsed = datetime.fromisoformat(result)
        assert parsed.tzinfo is not None
        assert parsed == datetime(2026, 7, 21, 12, 0, 0, tzinfo=UTC)

    def test_naive_iso_coerced_to_utc(self):
        from datetime import datetime, timezone

        result = status.normalize_updated_at("2026-07-21T12:00:00")
        assert result is not None
        parsed = datetime.fromisoformat(result)
        assert parsed.tzinfo is not None
        assert parsed.utcoffset().total_seconds() == 0
        assert parsed == datetime(2026, 7, 21, 12, 0, 0, tzinfo=UTC)

    def test_offset_aware_iso_round_trips_canonically(self):
        canonical = "2026-07-21T12:00:00+00:00"
        assert status.normalize_updated_at(canonical) == canonical


    def test_epoch_before_2000_rejected(self):
        assert status.normalize_updated_at(0) is None
        assert status.normalize_updated_at(946684799) is None  # 1999-12-31T23:59:59Z
        assert status.normalize_updated_at(-1750000000) is None


class TestRuntimeStatusUpdatedAtContract:
    def test_write_then_read_updated_at_parses_tz_aware(self, tmp_path, monkeypatch):
        """write_runtime_status persists an updated_at that fromisoformat
        parses as a timezone-aware datetime — the writer side of the
        string|null contract every emit surface relies on."""
        from datetime import datetime

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        status.write_runtime_status(gateway_state="running")

        payload = status.read_runtime_status()
        updated_at = payload["updated_at"]
        assert isinstance(updated_at, str)
        parsed = datetime.fromisoformat(updated_at)
        assert parsed.tzinfo is not None
        # And it survives the normalization funnel unchanged (canonical form).
        assert status.normalize_updated_at(updated_at) == updated_at


def test_retained_gateway_state_keeps_watchdog_degraded_like_startup_failed():
    """A watchdog-stamped ``degraded`` of a dead process is a current failure under the same rule as
    ``startup_failed`` (#113372): kept while the operator wants the gateway running, ``stopped`` once
    ``hermes gateway stop`` records the intent. The startup-time ``degraded`` (retryable platforms, no
    watchdog exit_reason) of a dead process is just ``stopped``."""
    watchdog = {"gateway_state": "degraded", "exit_reason": "loop_liveness_watchdog"}
    assert status.retained_gateway_state(watchdog) == "degraded"
    assert status.retained_gateway_state({**watchdog, "exit_reason": "shutdown_watchdog"}) == "degraded"
    assert status.retained_gateway_state({**watchdog, "desired_state": "stopped"}) == "stopped"
    assert status.retained_gateway_state({"gateway_state": "degraded", "exit_reason": None}) == "stopped"
    assert status.retained_gateway_state({"gateway_state": "startup_failed", "exit_reason": "x"}) == "startup_failed"


def test_a_turn_count_update_reads_no_identity_and_a_transition_still_does(tmp_path, monkeypatch):
    """Every turn's start and end publishes its count on the event loop: the process's own identity is read
    once, and the profile lookup (three path resolves) only when a state changed."""
    from agent.monitoring import gateway_health
    from gateway import status_pid_records
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(status_pid_records, "_own_start_time", None)
    monkeypatch.setattr(status, "_runtime_status_state", None)
    monkeypatch.setattr(status, "_runtime_status_state_path", None)
    reads, profiles, events = [], [], []
    start = status._get_process_start_time
    monkeypatch.setattr(status, "_get_process_start_time", lambda pid: reads.append(pid) or start(pid))
    monkeypatch.setattr(gateway_health, "_safe_profile", lambda: profiles.append(1) or "work")
    monkeypatch.setattr(gateway_health.emitter, "emit", events.append)
    status.publish_runtime_status(gateway_state="running")
    status.publish_runtime_status(platform="telegram", platform_state="connected")
    assert [(event.name, event.profile) for event in events] == [
        ("gateway.lifecycle", "work"), ("platform.state_change", "work")]
    reads.clear()
    profiles.clear()
    for count in (1, 0, 1):
        status.publish_runtime_status(active_agents=count)
    assert (reads, profiles, len(events)) == ([], [], 2)
    payload = status._runtime_status_state
    assert (payload["pid"], payload["start_time"]) == (os.getpid(), start(os.getpid()))
    assert payload["platforms"]["telegram"]["writer_start_time"] == payload["start_time"]

    forked = os.getpid() + 1
    monkeypatch.setattr(status.os, "getpid", lambda: forked)  # after a fork: another process, its own start
    status.publish_runtime_status(active_agents=0)
    # A new process checks the previous record's liveness before publishing its identity.
    assert reads == [forked, forked - 1]
    assert status._runtime_status_state["pid"] == forked
