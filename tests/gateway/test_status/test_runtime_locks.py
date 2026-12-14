"""Gateway runtime lock safety and probe tests."""


import json
import os

import pytest

from gateway import status


class TestPermissionErrorOnLockFile:
    @pytest.mark.platforms("linux")
    @pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root opens mode-0 files")
    def test_inaccessible_lock_is_not_deleted_or_treated_as_absence(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        lock = tmp_path / "gateway.lock"
        lock.write_text("existing owner")
        # The owner is live (its gateway.pid names a running process). Without one, an unreadable
        # lock is refused with the sudo recovery (test_foreign_stale_gateway_lock).
        (tmp_path / "gateway.pid").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        inode = lock.stat().st_ino
        lock.chmod(0)
        try:
            assert status.is_gateway_runtime_lock_active(lock) is True
            assert status.acquire_gateway_runtime_lock() is False
            assert lock.stat().st_ino == inode
        finally:
            lock.chmod(0o600)
        assert lock.read_text() == "existing owner"
        assert status.acquire_gateway_runtime_lock() is True
        status.release_gateway_runtime_lock()
        assert lock.stat().st_ino == inode

    @pytest.mark.platforms("linux")
    def test_runtime_lock_does_not_follow_symlink(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        target = tmp_path / "unrelated"
        target.write_text("unchanged")
        (tmp_path / "gateway.lock").symlink_to(target)
        assert status.acquire_gateway_runtime_lock() is False
        assert target.read_text() == "unchanged"


@pytest.mark.platforms("windows")
def test_runtime_lock_probe_writes_nothing_into_an_empty_lock_file(tmp_path):
    lock = tmp_path / "gateway.lock"
    lock.write_bytes(b"")

    assert status.is_gateway_runtime_lock_active(lock) is False
    assert lock.read_bytes() == b""
