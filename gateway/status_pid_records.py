"""Which runtime records name the gateway that holds ``gateway.lock`` right now.

``gateway.status.get_running_pid_identity_strict`` validates the PID file and the
lock record against one live process. The PID file is advisory beside a HELD
lock: a launch-service gateway keeps serving after ``gateway.pid`` was unlinked
(#110166), and ``gateway run --replace`` rewrites the lock but can leave the
previous gateway's PID file behind (#143331). That leftover names a different
process instance (its own start time) that is gone or whose PID was recycled,
and comparing it with the lock aborted every following ``hermes update`` at the
Windows gateway pause stage until the file was removed by hand.

A PID file claiming the lock holder's own start time under another PID is not a
leftover but garbled state, so it still reaches the comparison and fails closed;
so does a PID file naming another LIVE instance.
"""

from __future__ import annotations

import contextlib
import json
import sys
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from utils import atomic_json_write


def _start_times_agree(current: Any, *recorded: Any) -> bool:
    """Same process object: all fingerprints > 0 and within 1ms of ``current``; raises on junk."""
    cur = float(current)
    return cur > 0 and all(r > 0 and abs(r - cur) <= 0.001 for r in map(float, recorded))


def _record_argv() -> list[str]:
    """``sys.argv`` with the inline-source placeholder replaced by the entry point this process runs.

    The published launcher script (``_launchers._launcher_script``: the POSIX ``bin/hermes`` shell
    launcher and the Windows ``.cmd``) imports ``hermes_cli.main`` inside ``python -I -c <script>``,
    so ``sys.argv`` is ``["-c", "gateway", "run"]`` — a record the argv matcher can never accept
    once the live command line is unreadable (Windows/EACCES fallback in
    ``_record_matches_live_gateway_pid``). Recording the module path follows runpy's ``alter_sys``
    convention, which is what the ``--run-module`` and store-launcher forms already persist."""
    argv = list(sys.argv)
    entry = sys.modules.get("hermes_cli.main")
    if argv[:1] == ["-c"] and isinstance(entry_file := getattr(entry, "__file__", None), str) and entry_file:
        argv[0] = entry_file
    return argv


def _record_matches_current_process(record: dict[str, Any], current_record: dict[str, Any]) -> bool:
    record_pid = _pid_from_record(record)
    current_pid = _pid_from_record(current_record)
    if record_pid is None or current_pid is None or record_pid != current_pid:
        return False

    record_start = record.get("start_time")
    current_start = current_record.get("start_time")
    if record_start is not None and current_start is not None:
        return record_start == current_start
    return True


def _read_json_file(path: Path, *, bare_pid_ok: bool = False) -> Optional[dict[str, Any]]:
    """JSON object at ``path``, or None when absent/empty/unreadable/invalid. ``bare_pid_ok`` also
    accepts legacy bare-integer PID files as ``{"pid": N}``."""
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        # OSError: file vanished or permission flipped between exists() and
        # read. UnicodeDecodeError: file holds non-UTF-8 / binary garbage
        # (a truncated or clobbered status file). Either way it's unusable.
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = None
        if bare_pid_ok:
            with contextlib.suppress(ValueError):
                payload = int(raw)
    if bare_pid_ok and isinstance(payload, int):
        return {"pid": payload}
    return payload if isinstance(payload, dict) else None


def _write_json_file(path: Path, payload: dict[str, Any]) -> None:
    atomic_json_write(path, payload, indent=None, separators=(",", ":"))


def _unlink_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _pid_from_record(record: Optional[dict[str, Any]], key: str = "pid") -> Optional[int]:
    try:
        return int(record[key]) if record is not None else None
    except (KeyError, TypeError, ValueError):
        return None


def _start_times_conflict(recorded_start: Any, current_start: Any) -> bool:
    """PID-reuse guard: True only when BOTH start times are known and differ."""
    return None not in (recorded_start, current_start) and current_start != recorded_start


def strict_identity_records(pid_path: Path, lock_record: Optional[dict[str, Any]],
                            pid_exists: bool) -> tuple:
    """Records the strict identity check must agree on; a previous gateway's PID file drops out."""
    from gateway import status

    if not pid_exists:
        return (lock_record,)
    pid_record = status._read_pid_record(pid_path)
    if pid_record and lock_record and names_a_previous_gateway(pid_record, lock_record):
        return (lock_record,)
    return (pid_record, lock_record)


def names_a_previous_gateway(pid_record: dict[str, Any], lock_record: dict[str, Any]) -> bool:
    """True when *pid_record* is another instance than the lock holder and that instance is gone."""
    from gateway import status

    pid = _pid_from_record(pid_record)
    recorded, held = pid_record.get("start_time"), lock_record.get("start_time")
    if pid is None or pid <= 0 or recorded is None or held is None:
        return False
    try:
        if _start_times_agree(held, recorded):
            return False
        if not status._pid_exists(pid):
            return True
        live = status._get_process_start_time(pid)
        return live is not None and not _start_times_agree(live, recorded)
    except (TypeError, ValueError):
        return False


_own_start_time: Optional[tuple[int, int]] = None  # (pid, start time) of this process; read again after a fork


def own_start_time(read: Callable[[int], Optional[int]]) -> Optional[int]:
    """This process's start-time fingerprint, *read* once: it cannot change while the process lives."""
    global _own_start_time
    pid = os.getpid()
    if _own_start_time is None or _own_start_time[0] != pid:
        if (start := read(pid)) is None:
            return None
        _own_start_time = (pid, start)
    return _own_start_time[1]
