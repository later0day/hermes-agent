"""PID, lock-record, and scoped gateway identity tests."""


import json
import os
from pathlib import Path

import pytest

from gateway import status


class TestGatewayPidState:
    def test_write_pid_file_records_gateway_metadata(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        status.write_pid_file()

        payload = json.loads((tmp_path / "gateway.pid").read_text())
        assert payload["pid"] == os.getpid()
        assert payload["kind"] == "hermes-gateway"
        assert isinstance(payload["argv"], list)
        assert payload["argv"]

    def test_write_pid_file_is_atomic_against_concurrent_writers(self, tmp_path, monkeypatch):
        """Regression: two concurrent --replace invocations must not both win.

        Without O_CREAT|O_EXCL, two processes racing through start_gateway()'s
        termination-wait would both write to gateway.pid, silently overwriting
        each other and leaving multiple gateway instances alive (#11718).
        """
        import pytest

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        # First write wins.
        status.write_pid_file()
        assert (tmp_path / "gateway.pid").exists()

        # Second write (simulating a racing --replace that missed the earlier
        # guards) must raise FileExistsError rather than clobber the record.
        with pytest.raises(FileExistsError):
            status.write_pid_file()

        # Original record is preserved.
        payload = json.loads((tmp_path / "gateway.pid").read_text())
        assert payload["pid"] == os.getpid()

    def test_get_running_pid_rejects_live_non_gateway_pid(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        pid_path = tmp_path / "gateway.pid"
        pid_path.write_text(str(os.getpid()))

        assert status.get_running_pid() is None
        assert not pid_path.exists()

    def test_get_running_pid_cleans_stale_record_from_dead_process(self, tmp_path, monkeypatch):
        # Simulates the aftermath of a crash: the PID file still points at a
        # process that no longer exists. The next gateway startup must be
        # able to unlink it so ``write_pid_file``'s O_EXCL create succeeds —
        # otherwise systemd's restart loop hits "PID file race lost" forever.
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        pid_path = tmp_path / "gateway.pid"
        dead_pid = 999999  # not our pid, and below we simulate it's dead
        pid_path.write_text(json.dumps({
            "pid": dead_pid,
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "run"],
            "start_time": 111,
        }))

        def _dead_process(pid, sig):
            raise ProcessLookupError

        monkeypatch.setattr(status.os, "kill", _dead_process)

        assert status.get_running_pid() is None
        assert not pid_path.exists()

    def test_get_running_pid_accepts_gateway_metadata_when_cmdline_unavailable(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        pid_path = tmp_path / "gateway.pid"
        pid_path.write_text(json.dumps({
            "pid": os.getpid(),
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway"],
            "start_time": 123,
        }))

        monkeypatch.setattr(status.os, "kill", lambda pid, sig: None)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)

        assert status.acquire_gateway_runtime_lock() is True
        try:
            assert status.get_running_pid() == os.getpid()
        finally:
            status.release_gateway_runtime_lock()

    def test_get_running_pid_accepts_script_style_gateway_cmdline(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        pid_path = tmp_path / "gateway.pid"
        pid_path.write_text(json.dumps({
            "pid": os.getpid(),
            "kind": "hermes-gateway",
            "argv": ["/venv/bin/python", "/repo/hermes_cli/main.py", "gateway", "run", "--replace"],
            "start_time": 123,
        }))

        monkeypatch.setattr(status.os, "kill", lambda pid, sig: None)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(
            status,
            "_read_process_cmdline",
            lambda pid: "/venv/bin/python /repo/hermes_cli/main.py gateway run --replace",
        )

        assert status.acquire_gateway_runtime_lock() is True
        try:
            assert status.get_running_pid() == os.getpid()
        finally:
            status.release_gateway_runtime_lock()

    def test_get_running_pid_accepts_gateway_runtime_marker_for_restart_argv(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setattr(status, "_current_process_is_gateway_runtime", False)
        monkeypatch.setattr(
            status.sys,
            "argv",
            ["python", "-m", "hermes_cli.main", "gateway", "restart"],
        )
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)

        status.mark_current_process_as_gateway_runtime()
        assert status.acquire_gateway_runtime_lock() is True
        try:
            status.write_pid_file()
            payload = json.loads((tmp_path / "gateway.pid").read_text())
            assert payload["runtime"] == "gateway-runtime"
            assert status.get_running_pid() == os.getpid()
        finally:
            status.remove_pid_file()
            status.release_gateway_runtime_lock()

    def test_get_running_pid_accepts_explicit_pid_path_without_cleanup(self, tmp_path, monkeypatch):
        other_home = tmp_path / "profile-home"
        other_home.mkdir()
        pid_path = other_home / "gateway.pid"
        pid_path.write_text(json.dumps({
            "pid": os.getpid(),
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway"],
            "start_time": 123,
        }))

        monkeypatch.setattr(status.os, "kill", lambda pid, sig: None)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)

        lock_path = other_home / "gateway.lock"
        lock_path.write_text(json.dumps({
            "pid": os.getpid(),
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway"],
            "start_time": 123,
        }))
        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", lambda lock_path=None: True)

        assert status.get_running_pid(pid_path, cleanup_stale=False) == os.getpid()
        assert pid_path.exists()

    def test_runtime_lock_claims_and_releases_liveness(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        assert status.is_gateway_runtime_lock_active() is False
        assert status.acquire_gateway_runtime_lock() is True
        assert status.is_gateway_runtime_lock_active() is True

        status.release_gateway_runtime_lock()

        assert status.is_gateway_runtime_lock_active() is False

    def test_runtime_lock_probe_never_creates_the_lock_file(self, tmp_path):
        class RemovedSinceItsCheck(type(tmp_path)):
            def exists(self, *, follow_symlinks=True):  # the file was there when the probe looked
                return True

        lock = RemovedSinceItsCheck(tmp_path / "gateway.lock")

        assert status.is_gateway_runtime_lock_active(lock) is False
        assert not (tmp_path / "gateway.lock").exists()


    def test_get_running_pid_cached_invalidates_when_pid_file_changes(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        status._clear_running_pid_cache()

        pid_path = tmp_path / "gateway.pid"

        def _write_record(pid: int, start_time: int) -> None:
            record = {
                "pid": pid,
                "kind": "hermes-gateway",
                "argv": ["python", "-m", "hermes_cli.main", "gateway"],
                "start_time": start_time,
            }
            pid_path.write_text(json.dumps(record))
            (tmp_path / "gateway.lock").write_text(json.dumps(record))

        _write_record(111, 123)

        calls = {"lock_active": 0}

        def _lock_active(lock_path=None):
            calls["lock_active"] += 1
            return True

        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", _lock_active)
        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123 if pid == 111 else 456)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)

        assert status.get_running_pid_cached(ttl_seconds=60) == 111

        _write_record(2222, 456)

        assert status.get_running_pid_cached(ttl_seconds=60) == 2222
        assert calls["lock_active"] == 2


    def test_get_running_pid_falls_back_to_live_lock_record(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        pid_path = tmp_path / "gateway.pid"
        pid_path.write_text(json.dumps({
            "pid": 99999,
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway"],
            "start_time": 123,
        }))

        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: None)
        monkeypatch.setattr(
            status,
            "_build_pid_record",
            lambda: {
                "pid": os.getpid(),
                "kind": "hermes-gateway",
                "argv": ["python", "-m", "hermes_cli.main", "gateway"],
                "start_time": 123,
            },
        )
        assert status.acquire_gateway_runtime_lock() is True

        def fake_kill(pid, sig):
            if pid == 99999:
                raise ProcessLookupError

        monkeypatch.setattr(status.os, "kill", fake_kill)

        try:
            assert status.get_running_pid() == os.getpid()
        finally:
            status.release_gateway_runtime_lock()

    def test_gateway_identity_files_use_process_home_not_context_override(
        self, tmp_path, monkeypatch
    ):
        """Regression: pid/lock/state files must use process-level HERMES_HOME.

        When a profile context override is active (e.g., during session dispatch
        for a named profile), gateway identity files should still be written to
        the process-level HERMES_HOME, not the profile's directory.  See #56986.
        """
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override

        process_home = tmp_path / "default"
        process_home.mkdir()
        profile_home = tmp_path / "profiles" / "cfo"
        profile_home.mkdir(parents=True)
        monkeypatch.setenv("HERMES_HOME", str(process_home))

        # Simulate a profile context override being active during write.
        token = set_hermes_home_override(str(profile_home))
        try:
            status.write_pid_file()
        finally:
            reset_hermes_home_override(token)

        # PID file must land in the process-level home, not the profile home.
        assert (process_home / "gateway.pid").exists()
        assert not (profile_home / "gateway.pid").exists()

        payload = json.loads((process_home / "gateway.pid").read_text())
        assert payload["pid"] == os.getpid()

        # Cleanup for atexit hooks.
        monkeypatch.setenv("HERMES_HOME", str(process_home))
        (process_home / "gateway.pid").unlink(missing_ok=True)

    def test_unscoped_live_identity_mismatch_never_unlinks_active_files(
        self, tmp_path, monkeypatch
    ):
        """A live PID behind a HELD lock is not stale-cleanup authority, even unscoped: an
        identity rejection (a matcher lagging a launcher shape) must not unlink the live
        gateway's gateway.pid/gateway.lock (#125610, #123109)."""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        record = {
            "pid": 4242, "kind": "hermes-gateway", "start_time": 123,
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "run"],
            "hermes_home": str(tmp_path.resolve()),
        }
        pid_path = tmp_path / "gateway.pid"
        lock_path = tmp_path / "gateway.lock"
        pid_path.write_text(json.dumps(record), encoding="utf-8")
        lock_path.write_text(json.dumps(record), encoding="utf-8")
        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", lambda _path=None: True)
        monkeypatch.setattr(status, "_pid_exists", lambda _pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda _pid: "python -m hermes_cli.main chat")
        monkeypatch.setattr(status, "get_runtime_status_running_pid", lambda: None)

        assert status.get_running_pid() is None
        assert pid_path.exists() and lock_path.exists()

    def test_unscoped_live_cross_home_pid_file_is_unlinked_but_held_lock_stays(
        self, tmp_path, monkeypatch
    ):
        """A live gateway.pid that names ANOTHER home's gateway is poison inside this home and goes
        on refusal (#89315); the HELD gateway.lock is the holder's and stays (#125610)."""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        record = {
            "pid": 4242, "kind": "hermes-gateway", "start_time": 123,
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "run"],
            "hermes_home": str((tmp_path / "other-home").resolve()),
        }
        pid_path = tmp_path / "gateway.pid"
        lock_path = tmp_path / "gateway.lock"
        pid_path.write_text(json.dumps(record), encoding="utf-8")
        lock_path.write_text("", encoding="utf-8")
        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", lambda _path=None: True)
        monkeypatch.setattr(status, "_pid_exists", lambda _pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 123)
        monkeypatch.setattr(status, "_read_process_cmdline", lambda _pid: "python -m hermes_cli.main gateway run")
        monkeypatch.setattr(status, "get_runtime_status_running_pid", lambda: None)

        assert status.get_running_pid() is None
        assert not pid_path.exists()
        assert lock_path.exists()


class TestScopedGatewayPidQuery:
    """get_running_pid(pid_path) is a scoped query into another home's identity files (#106406):
    records are validated against the probed home (not the serve process's) and a live record is
    never cleanup-unlinked, so a scoped status poll must not delete a live foreign gateway's
    gateway.pid/gateway.lock."""

    def _write_scoped_profile(self, tmp_path):
        profile_dir = tmp_path / "profiles" / "wiki"
        profile_dir.mkdir(parents=True)
        record = {
            "pid": 4242,
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "--profile", "wiki"],
            "start_time": 123,
            "hermes_home": str(profile_dir.resolve()),
        }
        pid_path = profile_dir / "gateway.pid"
        pid_path.write_text(json.dumps(record))
        (profile_dir / "gateway.lock").write_text(json.dumps(record))
        return profile_dir, pid_path, record

    def test_scoped_query_reports_live_foreign_profile_pid(self, tmp_path, monkeypatch):
        # The serve process polls from the DEFAULT home; the live wiki record must still count.
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "default-home"))
        profile_dir, pid_path, _ = self._write_scoped_profile(tmp_path)
        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", lambda lock: True)
        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)
        monkeypatch.setattr(
            status, "_read_process_cmdline",
            lambda pid: "python -m hermes_cli.main gateway --profile wiki",
        )
        assert status.get_running_pid(pid_path) == 4242
        assert pid_path.exists()
        assert (profile_dir / "gateway.lock").exists()

    def test_scoped_query_still_cleans_dead_pid_record(self, tmp_path, monkeypatch):
        # A dead PID's stale record is still cleanup-unlinked, scoped or not.
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "default-home"))
        profile_dir, pid_path, _ = self._write_scoped_profile(tmp_path)
        monkeypatch.setattr(status, "is_gateway_runtime_lock_active", lambda lock: True)
        monkeypatch.setattr(status, "_pid_exists", lambda pid: False)
        assert status.get_running_pid(pid_path) is None
        assert not pid_path.exists()
        # gateway.lock is an ownership inode (gateway/runtime_ownership.py): a stale record
        # is cleared through the PID file only; unlinking the lock would let a contender that
        # already opened it become a second owner.
        assert (profile_dir / "gateway.lock").exists()


class TestCorruptStatusFiles:
    """A status / pid file holding non-UTF-8 (binary) bytes must read as
    None, not crash the gateway status path with UnicodeDecodeError."""

    def test_read_json_file_returns_none_on_binary_garbage(self, tmp_path):
        p = tmp_path / "runtime.json"
        p.write_bytes(b"\xff\xfe\x00\x80not utf-8\x81")
        assert status._read_json_file(p) is None

    @pytest.mark.parametrize("raw, expected", [
        ("\ufeff {\"pid\": \"42\", \"start_time\": 123} \n", {"pid": "42", "start_time": 123}),
        (" 42\n", {"pid": 42}),
        ("[]", None), ("broken", None), ("", None),
    ])
    def test_pid_and_lock_readers_accept_only_supported_records(self, tmp_path, raw, expected):
        path = tmp_path / "gateway.pid"
        path.write_text(raw, encoding="utf-8")
        assert status._read_pid_record(path) == expected
        assert status._read_gateway_lock_record(path) == expected

    def test_record_io_roundtrip_and_missing_cleanup(self, tmp_path):
        path = tmp_path / "record.json"
        record = {"pid": 42, "start_time": 123, "argv": ["hermes", "gateway", "run"]}
        status._write_json_file(path, record)
        assert status._read_json_file(path) == record
        status._unlink_quietly(path)
        status._unlink_quietly(path)
        assert status._read_json_file(path) is None

    @pytest.mark.parametrize("live, current, previous", [
        (False, None, True), (True, 200, True), (True, 100, False), (True, None, False),
    ])
    def test_previous_gateway_keeps_status_probe_seams(self, monkeypatch, live, current, previous):
        from gateway.status_pid_records import names_a_previous_gateway

        seen = []
        monkeypatch.setattr(status, "_pid_exists", lambda pid: seen.append(pid) or live)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: current)
        assert names_a_previous_gateway({"pid": "42", "start_time": 100}, {"start_time": 200}) is previous
        assert seen == [42]


def test_pid_record_names_the_entry_point_under_an_inline_launcher(tmp_path, monkeypatch):
    """The published launcher script runs `python -I -c <script> gateway run`, so sys.argv[0] is
    "-c"; the persisted record must still read as a gateway when the live cmdline is unreadable
    (#124029, #123151)."""
    import types

    entry = types.SimpleNamespace(__file__="/opt/Hermes Agent/hermes-agent/hermes_cli/main.py")
    monkeypatch.setitem(status.sys.modules, "hermes_cli.main", entry)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(status.sys, "argv", ["-c", "gateway", "run"])
    record = status._build_pid_record()
    assert record["argv"] == [entry.__file__, "gateway", "run"]
    assert status._record_looks_like_gateway(record)
