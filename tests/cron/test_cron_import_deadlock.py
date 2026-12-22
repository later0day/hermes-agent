"""Cold-import regression tests for the public :mod:`cron` package."""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

_IMPORT_SURFACE = """
import importlib
import sys

import cron

assert "cron.scheduler" not in sys.modules
assert "cron.scheduler_delivery" not in sys.modules
assert "cron.delivery_queue" in sys.modules

public_tick = cron.tick
scheduler_tick = importlib.import_module("cron.scheduler").tick
assert public_tick is scheduler_tick
assert cron.tick is scheduler_tick

try:
    cron.not_a_public_export
except AttributeError:
    pass
else:
    raise AssertionError("unknown cron attributes must raise AttributeError")
"""

_GATED_IMPORT_RACE = r"""
import importlib
import importlib.machinery
import json
import sys
import threading
import time
import traceback

jobs_loader_entered = threading.Event()
release_jobs_loader = threading.Event()
errors = []


class GateCronJobsLoader:
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "cron.jobs":
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None:
            return None
        original_loader = spec.loader

        class Loader:
            def create_module(self, spec):
                return original_loader.create_module(spec)

            def exec_module(self, module):
                jobs_loader_entered.set()
                if not release_jobs_loader.wait(20):
                    raise RuntimeError("timed out waiting to release cron.jobs loader")
                original_loader.exec_module(module)

        spec.loader = Loader()
        return spec


def import_target(name):
    try:
        importlib.import_module(name)
    except Exception as exc:
        errors.append({
            "target": name,
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        })


def waiting_for_cron_lock(thread):
    frame = sys._current_frames().get(thread.ident)
    while frame is not None:
        lock = frame.f_locals.get("self")
        if frame.f_code.co_name == "acquire" and getattr(lock, "name", None) == "cron":
            return True
        frame = frame.f_back
    return False


sys.meta_path.insert(0, GateCronJobsLoader())
package_thread = threading.Thread(target=import_target, args=("cron",), daemon=True)
package_thread.start()
if not jobs_loader_entered.wait(20):
    raise RuntimeError("cron import did not reach the gated cron.jobs loader")

delivery_thread = threading.Thread(
    target=import_target, args=("cron.scheduler_delivery",), daemon=True
)
delivery_thread.start()
deadline = time.monotonic() + 20
while not waiting_for_cron_lock(delivery_thread) and time.monotonic() < deadline:
    time.sleep(0.001)
observed_parent_wait = waiting_for_cron_lock(delivery_thread)
release_jobs_loader.set()

for thread in (package_thread, delivery_thread):
    thread.join(timeout=20)

print(json.dumps({
    "observed_parent_wait": observed_parent_wait,
    "alive": [thread.name for thread in (package_thread, delivery_thread) if thread.is_alive()],
    "errors": errors,
}))
"""


def _run_snippet(snippet: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, "-c", snippet],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=REPO_ROOT,
        check=False,
    )


def test_package_import_preserves_completion_tail_and_lazily_exports_tick():
    proc = _run_snippet(_IMPORT_SURFACE)
    assert proc.returncode == 0, proc.stderr


def test_gated_package_and_scheduler_delivery_imports_do_not_deadlock():
    proc = _run_snippet(_GATED_IMPORT_RACE)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["observed_parent_wait"] is True, result
    assert result["alive"] == [], result
    assert result["errors"] == [], result
