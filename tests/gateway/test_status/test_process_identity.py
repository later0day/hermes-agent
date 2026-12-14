"""Process fingerprints, termination, and strict identity tests."""


import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import status


class TestGetProcessStartTime:
    """Start-time fingerprint backing the PID-reuse guard (#43846 / #50468).

    Must be stable across repeated reads of the same live process and degrade to
    a cross-platform psutil fallback when /proc is unavailable (macOS/Windows),
    so the guard isn't a Linux-only no-op.
    """

    def test_live_process_is_stable_int(self):
        import subprocess
        p = subprocess.Popen(["sleep", "20"])
        try:
            a = status._get_process_start_time(p.pid)
            time.sleep(0.2)
            b = status._get_process_start_time(p.pid)
            assert a is not None and isinstance(a, int)
            assert a == b  # same process → identical fingerprint
        finally:
            p.kill()
            p.wait()


class TestTerminatePid:
    @pytest.mark.platforms("windows")
    def test_force_uses_taskkill_on_windows(self, monkeypatch):
        # Faking _IS_WINDOWS on POSIX could not reproduce the real
        # CREATE_NO_WINDOW creationflags value that windows_hide_flags()
        # returns only on Windows (it is 0 elsewhere).
        calls = []

        def fake_run(cmd, capture_output=False, text=False, timeout=None, creationflags=0, **kwargs):
            calls.append((cmd, capture_output, text, timeout, creationflags))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(status.subprocess, "run", fake_run)

        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 456)

        status.terminate_pid(123, force=True, expected_start_time=456)

        # taskkill is spawned with the no-window flag so the windowless
        # pythonw.exe backend doesn't flash a conhost window on force-kill.
        from hermes_cli._subprocess_compat import windows_hide_flags

        assert calls == [
            (["taskkill", "/PID", "123", "/T", "/F"], True, True, 10, windows_hide_flags())
        ]

    @pytest.mark.platforms("windows")
    def test_windows_force_refuses_pid_without_start_time_guard(self, monkeypatch):
        calls = []
        monkeypatch.setattr(status.subprocess, "run", lambda *args, **kwargs: calls.append(args))

        with pytest.raises(OSError, match="without a process start-time guard"):
            status.terminate_pid(123, force=True)

        assert calls == []

    @pytest.mark.platforms("windows")
    def test_windows_force_refuses_reused_pid(self, monkeypatch):
        monkeypatch.setattr(status, "_get_process_start_time", lambda pid: 999)
        calls = []
        monkeypatch.setattr(status.subprocess, "run", lambda *args, **kwargs: calls.append(args))

        with pytest.raises(OSError, match="process identity changed"):
            status.terminate_pid(123, force=True, expected_start_time=456)

        assert calls == []


class TestPidExistsZombieProbe:
    """#115578: the psutil ``status()`` zombie probe is POSIX-only. On Windows it costs ~7 ms per
    pid, runs once per registry entry inside the session-registry file lock, and can never
    report a zombie (Windows has no such state), so pollers starve at a handful of leases."""

    @staticmethod
    def _spy_status(monkeypatch):
        psutil = pytest.importorskip("psutil")
        calls = []
        real_status = psutil.Process.status

        def spy(self):
            calls.append(self.pid)
            return real_status(self)

        monkeypatch.setattr(psutil.Process, "status", spy)
        return calls

    @pytest.mark.platforms("windows")
    def test_windows_skips_zombie_status_probe(self, monkeypatch):
        # Faking os.name on POSIX proves nothing about the cost on the real host; the wine2e
        # runner receipt (red on main, green on the fix) is the live repro for this test.
        calls = self._spy_status(monkeypatch)
        assert status._pid_exists(os.getpid()) is True
        assert calls == []

    @pytest.mark.platforms("windows")
    def test_windows_never_touches_psutil_at_all(self, monkeypatch):
        """#142085: the Windows branch goes straight to the ctypes probe and never calls psutil, so
        the liveness check carries no psutil dependency on this hot path. (The measured GIL stall is
        ``Process.status()``, covered in test_process_identity; ``pid_exists`` itself is ~4 us.)"""
        psutil = pytest.importorskip("psutil")
        calls = []
        real_pid_exists = psutil.pid_exists

        def spy(pid):
            calls.append(pid)
            return real_pid_exists(pid)

        monkeypatch.setattr(psutil, "pid_exists", spy)
        # Also assert Process.status was never reached (the zombie probe is POSIX-only anyway).
        self._spy_status(monkeypatch)

        assert status._pid_exists(os.getpid()) is True
        assert status._pid_exists(999999) is False
        assert calls == []

    @pytest.mark.platforms("linux")
    def test_posix_still_probes_zombie_status(self, monkeypatch):
        # Control: on POSIX a zombie still answers pid_exists(), so the probe must survive.
        calls = self._spy_status(monkeypatch)
        assert status._pid_exists(os.getpid()) is True
        assert calls == [os.getpid()]


class TestReadProcessCmdlinePsFallback:
    """Tests for _read_process_cmdline falling back to ps on non-Linux."""

    def test_ps_fallback_when_proc_unavailable(self, monkeypatch):
        monkeypatch.setattr(status.Path, "read_bytes", lambda self: (_ for _ in ()).throw(FileNotFoundError))
        # psutil sits between /proc and ps; left real, it reads whatever process holds this pid on the
        # host (CI saw `/usr/sbin/haveged` at 873) and ps is never reached.
        def _no_such_process(pid):
            raise ProcessLookupError(pid)

        monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(Process=_no_such_process))
        monkeypatch.setattr(
            status.subprocess, "run",
            lambda args, **kwargs: SimpleNamespace(returncode=0, stdout="/usr/libexec/bluetoothuserd\n"),
        )
        result = status._read_process_cmdline(873)
        assert result == "/usr/libexec/bluetoothuserd"


    def test_proc_cmdline_takes_priority_over_ps(self, monkeypatch):
        calls = []

        def fake_read_bytes(self):
            calls.append("proc")
            return b"python\x00hermes_cli/main.py\x00gateway\x00"

        monkeypatch.setattr(status.Path, "read_bytes", fake_read_bytes)
        result = status._read_process_cmdline(12345)
        assert "hermes_cli/main.py" in result
        assert calls == ["proc"]


def test_strict_gateway_identity_returns_none_for_confirmed_absence(tmp_path):
    assert status.get_running_pid_identity_strict(tmp_path / "gateway.pid") is None


def test_strict_gateway_identity_raises_when_metadata_stat_is_denied(
    tmp_path, monkeypatch
):
    pid_path = tmp_path / "gateway.pid"
    original_stat = Path.stat

    def denied_stat(self, *args, **kwargs):
        if self == pid_path:
            raise PermissionError("denied")
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied_stat)

    with pytest.raises(RuntimeError, match="not inspectable"):
        status.get_running_pid_identity_strict(pid_path)


def test_strict_gateway_identity_raises_on_malformed_active_metadata(
    tmp_path, monkeypatch
):
    pid_path = tmp_path / "gateway.pid"
    lock_path = tmp_path / "gateway.lock"
    pid_path.write_text("bad", encoding="utf-8")
    lock_path.write_text("bad", encoding="utf-8")
    monkeypatch.setattr(status, "_get_gateway_lock_path", lambda _path=None: lock_path)
    monkeypatch.setattr(status, "_is_gateway_runtime_lock_active_strict", lambda _path=None: True)

    with pytest.raises(RuntimeError, match="malformed"):
        status.get_running_pid_identity_strict(pid_path)


def test_strict_gateway_identity_rejects_reused_pid(tmp_path, monkeypatch):
    pid_path = tmp_path / "gateway.pid"
    lock_path = tmp_path / "gateway.lock"
    record = {"pid": 123, "start_time": 10.0, "kind": "hermes-gateway"}
    pid_path.write_text(json.dumps(record), encoding="utf-8")
    lock_path.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(status, "_get_gateway_lock_path", lambda _path=None: lock_path)
    monkeypatch.setattr(status, "_is_gateway_runtime_lock_active_strict", lambda _path=None: True)
    monkeypatch.setattr(status, "_pid_exists", lambda _pid: True)
    monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 20.0)

    with pytest.raises(RuntimeError, match="identity changed"):
        status.get_running_pid_identity_strict(pid_path)


def test_strict_gateway_identity_adopts_held_lock_when_pid_file_is_gone(tmp_path, monkeypatch):
    """A held lock whose record validates against the live process IS the gateway's identity: a
    --replace relaunch (or a launch-service gateway, #110166) leaves gateway.lock without
    gateway.pid, and raising there aborted every following `hermes update` (#123430)."""
    pid_path = tmp_path / "gateway.pid"
    lock_path = tmp_path / "gateway.lock"
    record = {"pid": 123, "start_time": 10.0, "kind": "hermes-gateway",
              "argv": ["python", "-m", "hermes_cli.main", "gateway", "run", "--replace"]}
    lock_path.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(status, "_get_gateway_lock_path", lambda _path=None: lock_path)
    monkeypatch.setattr(status, "_is_gateway_runtime_lock_active_strict", lambda _path=None: True)
    monkeypatch.setattr(status, "_pid_exists", lambda _pid: True)
    monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 10.0)
    monkeypatch.setattr(status, "_read_process_cmdline", lambda _pid: "python -m hermes_cli.main gateway run --replace")
    monkeypatch.setattr(status, "_IS_WINDOWS", False)

    assert status.get_running_pid_identity_strict(pid_path) == (123, 10.0)
    # The lock alone is still held to the full proof: a recycled PID is refused, not adopted.
    monkeypatch.setattr(status, "_get_process_start_time", lambda _pid: 20.0)
    with pytest.raises(RuntimeError, match="identity changed"):
        status.get_running_pid_identity_strict(pid_path)
