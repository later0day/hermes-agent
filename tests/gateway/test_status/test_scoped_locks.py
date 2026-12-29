"""Credential-scoped lock ownership and takeover tests."""


import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import status
from gateway.status_scoped_locks import release_all_scoped_locks, release_scoped_lock


class TestScopedLocks:
    @pytest.mark.platforms("windows")
    def test_windows_file_lock_uses_high_offset(self, tmp_path, monkeypatch):
        # Faking _IS_WINDOWS on POSIX could not reproduce the msvcrt
        # byte-range locking path at all: msvcrt does not exist off Windows,
        # so the stub below had to invent the module as well as the host.
        lock_path = tmp_path / "gateway.lock"
        handle = open(lock_path, "a+", encoding="utf-8")
        fd = handle.fileno()
        calls = []

        def fake_locking(fd, mode, size):
            calls.append((fd, mode, size, handle.tell()))

        monkeypatch.setattr(
            status,
            "msvcrt",
            SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=fake_locking),
            raising=False,
        )

        try:
            assert status._try_acquire_file_lock(handle) is True
            status._release_file_lock(handle)
        finally:
            handle.close()

        assert calls == [
            (fd, 1, 1, status._WINDOWS_LOCK_OFFSET),
            (fd, 2, 1, status._WINDOWS_LOCK_OFFSET),
        ]
        assert lock_path.read_text(encoding="utf-8") == "\n"

    def test_acquire_scoped_lock_rejects_live_other_process(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "telegram-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": 99999,
            "start_time": 123,
            "kind": "hermes-gateway",
        }))

        # Post-#21561 the liveness probe routes through
        # ``gateway.status._pid_exists`` (psutil-first, safe on Windows).
        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 123)

        acquired, existing = status.acquire_scoped_lock("telegram-bot-token", "secret", metadata={"platform": "telegram"})

        assert acquired is False
        assert existing["pid"] == 99999

    def test_acquire_scoped_lock_replaces_pid_reused_by_unrelated_process(self, tmp_path, monkeypatch):
        """macOS regression: PID reused by an unrelated process with start_time=None.

        On macOS /proc is unavailable, so both the lock record and the live
        process report start_time=None.  The live PID is alive (os.kill
        succeeds) but belongs to a completely different program.  The lock
        must be treated as stale.
        """
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "telegram-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": 873,
            "start_time": None,
            "kind": "hermes-gateway",
            "argv": ["/Users/user/.hermes/hermes-agent/hermes_cli/main.py", "gateway", "run", "--replace"],
        }))

        # Post-#21561 the liveness probe routes through
        # ``gateway.status._pid_exists`` (psutil-first, safe on Windows),
        # not ``os.kill``.
        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: None)
        monkeypatch.setattr(status, "_looks_like_gateway_process", lambda pid: False)
        # On macOS ``ps`` is available, so _read_process_cmdline returns the
        # unrelated process's name.  This confirms the PID was reused.
        monkeypatch.setattr(status, "_read_process_cmdline", lambda pid: "/usr/libexec/bluetoothuserd")

        acquired, _existing = status.acquire_scoped_lock("telegram-bot-token", "secret", metadata={"platform": "telegram"})

        assert acquired is True
        payload = json.loads(lock_path.read_text())
        assert payload["pid"] == os.getpid()
        assert payload["metadata"]["platform"] == "telegram"

    def test_acquire_scoped_lock_self_reacquires_when_disk_start_time_null(
        self, tmp_path, monkeypatch
    ):
        """#81468: same PID with on-disk start_time=null must self-reacquire.

        After Discord 503 reconnect, the scoped lock still names this process
        but may carry ``start_time: null`` (psutil miss at first write). The
        freshly built record has a real fingerprint. Requiring equality made
        the gateway report its own PID as a foreign token squatter.
        """
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "discord-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": os.getpid(),
            "start_time": None,
            "kind": "hermes-gateway",
            "argv": ["hermes_cli/main.py", "--profile", "milena", "gateway", "run", "--replace"],
            "scope": "discord-bot-token",
        }))

        # Live process can resolve start_time; disk cannot — the mismatch
        # that previously failed the self-reacquire short-circuit.
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 987654321)
        # If we wrongly fall through to staleness, a gateway-looking self PID
        # would be treated as a live foreign holder (return False).
        monkeypatch.setattr(status, "_pid_exists", lambda pid: True)
        monkeypatch.setattr(status, "_looks_like_gateway_process", lambda pid: True)

        acquired, existing = status.acquire_scoped_lock(
            "discord-bot-token", "secret", metadata={"platform": "discord"}
        )

        assert acquired is True
        assert existing["pid"] == os.getpid()
        payload = json.loads(lock_path.read_text())
        assert payload["pid"] == os.getpid()
        assert payload["start_time"] == 987654321
        assert payload["metadata"]["platform"] == "discord"

    def test_release_scoped_lock_allows_null_disk_start_time(self, tmp_path, monkeypatch):
        """#81468: release must not no-op when disk start_time is null."""
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "discord-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": os.getpid(),
            "start_time": None,
            "kind": "hermes-gateway",
        }))
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 987654321)

        release_scoped_lock("discord-bot-token", "secret")

        assert not lock_path.exists()

    def test_acquire_scoped_lock_self_reacquires_when_start_times_differ(
        self, tmp_path, monkeypatch
    ):
        """Same PID with two known, differing start_time values must self-reacquire.

        The on-disk record may carry a stale integer (from a previous run or a
        psutil transient) while the live process now reports a different value.
        Since the PID is ours, start_time equality is not required.
        """
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "discord-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": os.getpid(),
            "start_time": 111,
            "kind": "hermes-gateway",
            "argv": ["hermes_cli/main.py", "gateway", "run", "--replace"],
            "scope": "discord-bot-token",
        }))

        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 987654321)

        acquired, existing = status.acquire_scoped_lock(
            "discord-bot-token", "secret", metadata={"platform": "discord"}
        )

        assert acquired is True
        assert existing["pid"] == os.getpid()
        payload = json.loads(lock_path.read_text())
        assert payload["pid"] == os.getpid()
        assert payload["start_time"] == 987654321

    @pytest.mark.platforms("windows")  # the rename fallback; POSIX takes the flock path below
    def test_acquire_scoped_lock_race_second_acquirer_loses(self, tmp_path, monkeypatch):
        """Two racing starters both observe the same stale lock. The loser's
        os.replace() hits FileNotFoundError (winner already claimed the stale
        file) and the winner's FRESH lock must survive: the loser must fall
        through to O_EXCL and lose, not clobber it like the old unlink() did."""
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "telegram-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        stale_record = {
            "pid": 99999,
            "start_time": 123,
            "kind": "hermes-gateway",
        }
        lock_path.write_text(json.dumps(stale_record))
        monkeypatch.setattr(status, "_pid_exists", lambda pid: False)

        winner_record = {
            "pid": 424242,
            "start_time": 456,
            "kind": "hermes-gateway",
            "scope": "telegram-bot-token",
        }
        real_replace = os.replace

        def racing_replace(src, dst, *args, **kwargs):
            if str(src) == str(lock_path):
                # Simulate the winner completing removal + O_EXCL create
                # between our staleness check and our removal attempt.
                lock_path.write_text(json.dumps(winner_record))
                raise FileNotFoundError(2, "No such file or directory", str(src))
            return real_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr(status.os, "replace", racing_replace)

        acquired, existing = status.acquire_scoped_lock("telegram-bot-token", "secret", metadata={"platform": "telegram"})

        assert acquired is False
        assert existing is not None
        assert existing["pid"] == 424242
        # The winner's fresh lock must be untouched on disk.
        assert json.loads(lock_path.read_text())["pid"] == 424242


    def test_acquire_scoped_lock_replaces_stale_record(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = tmp_path / "locks" / "telegram-bot-token-2bb80d537b1da3e3.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": 99999,
            "start_time": 123,
            "kind": "hermes-gateway",
        }))

        # Post-#21561: simulate "PID gone" via _pid_exists returning False.
        monkeypatch.setattr(status, "_pid_exists", lambda pid: False)

        acquired, _existing = status.acquire_scoped_lock("telegram-bot-token", "secret", metadata={"platform": "telegram"})

        assert acquired is True
        payload = json.loads(lock_path.read_text())
        assert payload["pid"] == os.getpid()
        assert payload["metadata"]["platform"] == "telegram"


    def test_release_all_scoped_locks_can_target_single_owner(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_dir = tmp_path / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True)

        target_lock = lock_dir / "telegram-bot-token-target.lock"
        other_lock = lock_dir / "slack-app-token-other.lock"
        target_lock.write_text(json.dumps({
            "pid": 111,
            "start_time": 222,
            "kind": "hermes-gateway",
        }))
        other_lock.write_text(json.dumps({
            "pid": 999,
            "start_time": 333,
            "kind": "hermes-gateway",
        }))

        removed = release_all_scoped_locks(
            owner_pid=111,
            owner_start_time=222,
        )

        assert removed == 1
        assert not target_lock.exists()
        assert other_lock.exists()

    def test_acquire_scoped_lock_stamps_profile_label(self, tmp_path, monkeypatch):
        """OOF-3: scoped locks are machine-global — record which profile owns them."""
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "lead-gen-outreach"))

        acquired, _existing = status.acquire_scoped_lock(
            "telegram-bot-token", "secret", metadata={"platform": "telegram"}
        )

        assert acquired is True
        lock_path = tmp_path / "locks" / (
            "telegram-bot-token-" + status._scope_hash("secret") + ".lock"
        )
        payload = json.loads(lock_path.read_text())
        assert payload["profile"] == "lead-gen-outreach"

    def test_acquire_scoped_lock_omits_profile_when_not_inferable(self, tmp_path, monkeypatch):
        """No label for unrecognizable custom homes — field omitted, not null."""
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "some-custom-dir"))
        monkeypatch.setattr(status, "_profile_label_for_home", lambda home: None)

        acquired, _ = status.acquire_scoped_lock("telegram-bot-token", "secret")

        assert acquired is True
        lock_path = tmp_path / "locks" / (
            "telegram-bot-token-" + status._scope_hash("secret") + ".lock"
        )
        payload = json.loads(lock_path.read_text())
        assert "profile" not in payload


class TestScopedLockOwnerLabel:
    """OOF-3: attribute a machine-global credential lock to its owning profile."""

    def test_profile_label_for_named_profile_home(self, tmp_path):
        home = tmp_path / "profiles" / "lead-gen-outreach"
        assert status._profile_label_for_home(home) == "lead-gen-outreach"

    def test_profile_label_for_docker_profile_home(self):
        assert (
            status._profile_label_for_home("/opt/data/profiles/zerocool")
            == "zerocool"
        )

    def test_profile_label_for_root_home_is_default(self, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", "/opt/data")
        assert status._profile_label_for_home("/opt/data") == "default"

    def test_profile_label_for_unknown_layout_is_none(self, monkeypatch):
        monkeypatch.delenv("HERMES_HOME", raising=False)
        assert status._profile_label_for_home("/somewhere/else") is None

    def test_profile_label_rejects_invalid_directory_names(self, tmp_path):
        # Directory names outside the profile-id grammar must not be
        # reported as profiles (they flow into a suggested CLI command).
        home = tmp_path / "profiles" / "Bad Name!"
        assert status._profile_label_for_home(home) is None

    def test_owner_label_prefers_explicit_profile_field(self):
        record = {"profile": "coder", "hermes_home": "/opt/data/profiles/other"}
        assert status.scoped_lock_owner_label(record) == "coder"

    def test_owner_label_rejects_malformed_profile_field(self):
        # Lock files are plain JSON on disk — a tampered/corrupt profile
        # string must never reach log lines or CLI guidance.
        assert status.scoped_lock_owner_label({"profile": "Bad Name!"}) is None
        assert status.scoped_lock_owner_label({"profile": "  "}) is None
        assert status.scoped_lock_owner_label({"profile": 42}) is None

    def test_owner_label_ignores_invalid_profile_and_uses_home(self):
        # An invalid persisted profile string must not block the safe
        # hermes_home fallback — attribution degrades, never corrupts.
        record = {
            "profile": "bad; rm -rf /",
            "hermes_home": "/opt/data/profiles/zerocool",
        }
        assert status.scoped_lock_owner_label(record) == "zerocool"

    def test_owner_label_falls_back_to_hermes_home(self):
        # Locks written before the profile field existed still attribute.
        record = {"pid": 559, "hermes_home": "/opt/data/profiles/zerocool"}
        assert status.scoped_lock_owner_label(record) == "zerocool"

    def test_owner_label_none_for_legacy_and_malformed_records(self):
        assert status.scoped_lock_owner_label({"pid": 99999}) is None
        assert status.scoped_lock_owner_label(None) is None
        assert status.scoped_lock_owner_label("not-a-dict") is None

    def test_conflict_with_unresolvable_holder_home_reads_foreign(self, tmp_path, monkeypatch):
        # A home stamp that cannot be resolved proves nothing: foreign, exactly like no stamp.
        from gateway.status_scoped_locks import scoped_lock_conflict
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        loop = tmp_path / "loop"
        loop.symlink_to(loop)
        for home in (str(loop), "/bad\0home"):
            assert scoped_lock_conflict({"pid": 4242, "hermes_home": home}, "Telegram bot token") == (
                "Telegram bot token already in use (PID 4242). Stop the other gateway first.", False)


class TestScopedLockTakeover:
    """Cross-home takeover requires explicit, corroborated process identity."""

    @staticmethod
    def _owner_record(target_home: Path, *, pid: int = 4242, start_time: int = 123):
        target_home.mkdir(parents=True, exist_ok=True)
        record = {
            "pid": pid,
            "kind": "hermes-gateway",
            "argv": ["python", "-m", "hermes_cli.main", "gateway", "run"],
            "start_time": start_time,
            "hermes_home": str(target_home),
        }
        (target_home / "gateway.pid").write_text(json.dumps(record))
        return record

    def test_verified_distinct_home_handoff_marks_target_before_sigterm(
        self, tmp_path, monkeypatch
    ):
        replacer_home = tmp_path / "replacer"
        target_home = tmp_path / "target"
        replacer_home.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(replacer_home))
        record = self._owner_record(target_home)

        alive = iter([True, True, False])
        monkeypatch.setattr(status, "_pid_exists", lambda _pid: next(alive))
        monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 123)
        monkeypatch.setattr(
            status,
            "_read_process_cmdline",
            lambda _pid: "python -m hermes_cli.main gateway run",
        )
        # Fake PID 4242 can be a live ancestor of this worker on CI; a real
        # psutil snapshot of its descendants would include pytest itself and
        # reap_gateway_children would SIGTERM the test process.
        monkeypatch.setattr(status, "_snapshot_gateway_children", lambda _pid: [])
        calls = []

        def terminate(pid, *, force=False):
            marker_path = target_home / ".gateway-takeover.json"
            assert marker_path.exists()
            payload = json.loads(marker_path.read_text())
            assert payload["target_hermes_home"] == str(target_home)
            assert payload["replacer_hermes_home"] == str(replacer_home)
            calls.append((pid, force))

        monkeypatch.setattr(status, "terminate_pid", terminate)

        owner_pid = status.take_over_scoped_lock_holder(
            record, graceful_attempts=1
        )

        assert owner_pid == 4242
        assert calls == [(4242, False)]
        assert not (target_home / ".gateway-takeover.json").exists()
        assert not (replacer_home / ".gateway-takeover.json").exists()

    def test_handoff_rejects_uncorroborated_target_home(self, tmp_path, monkeypatch):
        target_home = tmp_path / "target"
        record = self._owner_record(target_home)
        # The lock claims target_home, but that home's PID record names a
        # different process identity.
        bad_pid_record = dict(record, pid=9999)
        (target_home / "gateway.pid").write_text(json.dumps(bad_pid_record))

        monkeypatch.setattr(status, "_pid_exists", lambda _pid: True)
        monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 123)
        monkeypatch.setattr(
            status,
            "_read_process_cmdline",
            lambda _pid: "python -m hermes_cli.main gateway run",
        )
        calls = []
        monkeypatch.setattr(
            status, "terminate_pid", lambda *args, **kwargs: calls.append(args)
        )

        assert status.take_over_scoped_lock_holder(record) is None
        assert calls == []
        assert not (target_home / ".gateway-takeover.json").exists()


    @pytest.mark.platforms("posix")
    def test_acquire_scoped_lock_keeps_a_lock_installed_after_the_staleness_read(self, tmp_path, monkeypatch):
        """Two starters both judge the same leftover dead. The first replaces it with its own lock
        before the second removes what it read: the second must lose, not take the live lock too."""
        from gateway import status_scoped_locks

        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = status._get_scope_lock_path("telegram-bot-token", "secret")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({"pid": 99999, "start_time": 123, "kind": "hermes-gateway"}))
        winner = {"pid": 424242, "start_time": 456, "kind": "hermes-gateway"}

        def racing_is_stale(record, pid):
            if pid == 99999 and json.loads(lock_path.read_text())["pid"] == 99999:
                lock_path.unlink()
                lock_path.write_text(json.dumps(winner))
            return pid == 99999

        monkeypatch.setattr(status_scoped_locks, "_scoped_lock_record_is_stale", racing_is_stale)

        acquired, existing = status.acquire_scoped_lock("telegram-bot-token", "secret")

        assert acquired is False
        assert existing == winner
        assert json.loads(lock_path.read_text()) == winner



    def test_acquire_scoped_lock_does_not_allow_dual_ownership_during_initial_write(self, tmp_path, monkeypatch):
        """A contender must not unlink a lock file that is still being initialized."""
        import threading

        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))

        original_dump = status.json.dump
        first_writer_started = threading.Event()
        allow_first_writer = threading.Event()
        second_writer_finished = threading.Event()
        call_count = 0
        call_count_lock = threading.Lock()

        def coordinated_dump(obj, handle, *args, **kwargs):
            nonlocal call_count
            with call_count_lock:
                call_count += 1
                call_number = call_count

            if call_number == 1:
                first_writer_started.set()
                assert allow_first_writer.wait(timeout=5)
            else:
                original_dump(obj, handle, *args, **kwargs)
                second_writer_finished.set()
                return

            original_dump(obj, handle, *args, **kwargs)

        monkeypatch.setattr(status.json, "dump", coordinated_dump)

        results = []

        def acquire():
            results.append(
                status.acquire_scoped_lock(
                    "slack-app-token",
                    "secret",
                    metadata={"platform": "slack"},
                )
            )

        first = threading.Thread(target=acquire)
        second = threading.Thread(target=acquire)

        first.start()
        assert first_writer_started.wait(timeout=5)

        second.start()
        assert second_writer_finished.wait(timeout=5)

        allow_first_writer.set()
        first.join(timeout=5)
        second.join(timeout=5)

        assert not first.is_alive()
        assert not second.is_alive()
        assert sum(acquired for acquired, _ in results) == 1



    def test_acquire_scoped_lock_keeps_a_rival_lock_published_after_its_read(self, tmp_path, monkeypatch):
        """A read that found no lock is stale by the time the leftover check runs: a rival's
        complete lock published in between must survive, and this contender must lose."""
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
        lock_path = status._get_scope_lock_path("telegram-bot-token", "secret")
        rival = {"pid": 424242, "start_time": 456, "kind": "hermes-gateway"}
        real_read = status._read_json_file
        reads = []

        def read_then_rival_publishes(path, **kwargs):
            result = real_read(path, **kwargs)
            if not reads:
                reads.append(path)
                path.write_text(json.dumps(rival))
            return result

        monkeypatch.setattr(status, "_read_json_file", read_then_rival_publishes)

        acquired, existing = status.acquire_scoped_lock("telegram-bot-token", "secret")

        assert acquired is False
        assert existing["pid"] == 424242
        assert json.loads(lock_path.read_text())["pid"] == 424242
