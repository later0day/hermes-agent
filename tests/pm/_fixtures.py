"""Real artifacts and isolated PM workers shared by lifecycle tests."""
from __future__ import annotations

from functools import partial
from contextlib import contextmanager
import errno
import hashlib
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import threading
import zipfile
from unittest.mock import patch

import pytest


def windows_account(sid: str) -> str:
    """How ``icacls`` names a well-known *sid* on this machine: ``BUILTIN\\Users`` is
    ``VORDEFINIERT\\Benutzer`` on German Windows, so ACL assertions compare against this."""
    import win32security

    name, domain, _ = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid(sid))
    return f"{domain}\\{name}"


def _wheel(directory: Path, name: str, version: str = "1.0", requirements=(), extra=None) -> Path:
    """Build a wheel whose bytes depend only on its arguments.

    A name/version on a real index is one immutable artifact, and uv keeps a seeded lock's hash
    for an unchanged path-wheel version. A wheel rebuilt in place (``installing_member`` for a
    second plugin) must therefore hash the same: ``writestr(name, ...)`` stamps the wall clock,
    so a rebuild that crosses a 2-second zip-time tick failed ``uv sync`` with a hash mismatch.
    """
    metadata = f"{name}-{version}.dist-info"
    entries = {
        f"{name}/__init__.py": f"__version__ = {version!r}\n",
        f"{metadata}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        + "".join(f"Requires-Dist: {requirement}\n" for requirement in requirements),
        f"{metadata}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        **(extra or {}),
    }
    entries[f"{metadata}/RECORD"] = "".join(f"{path},,\n" for path in entries)
    wheel = directory / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, body in entries.items():
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            archive.writestr(info, body)
    return wheel


def installing_member(plugin: Path, name: str, wheels: Path, *, requires_python: str = ">=3.11") -> None:
    """Give *plugin* a pyproject that installs one real package, resolvable offline.

    Only a plugin that installs something is a dependency-workspace member: ``dependencies = []``
    leaves the environment alone, so it cannot stand in for a member.
    """
    wheels.mkdir(parents=True, exist_ok=True)
    wheel = _wheel(wheels, "member_dep")
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "pyproject.toml").write_text(
        f'[project]\nname="{name}"\nversion="1"\nrequires-python="{requires_python}"\n'
        'dependencies=["member-dep==1.0"]\n[tool.uv]\npackage=false\n'
        f'[tool.uv.sources]\nmember-dep = {{ path = {json.dumps(wheel.as_posix())} }}\n', encoding="utf-8")


def stage_host_python(python: Path) -> Path:
    """Place a runnable copy of the test host's interpreter at ``python`` (``<root>/bin/python…``).

    CI's test interpreter is a relocatable python-build-standalone whose prefix is wherever the
    binary sits, so a bare copy cannot find its stdlib (``No module named 'encodings'``). Copy the
    host's stdlib beside it (a real copy, not a link: payload guards refuse links that escape the
    tree); site-packages and the test suite stay out. Production's package stage ships the whole
    distribution.
    """
    python.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(sys._base_executable).resolve(), python)
    host_lib = Path(sys.base_prefix) / "lib"
    stdlib = next((d for d in host_lib.glob("python3.*") if (d / "os.py").is_file()), None)
    if stdlib is not None and not (python.parent.parent / "lib" / stdlib.name).exists():
        shutil.copytree(stdlib, python.parent.parent / "lib" / stdlib.name,
                        ignore=shutil.ignore_patterns("site-packages", "test", "__pycache__", "idlelib", "tkinter"),
                        symlinks=True)
    return python


def _run(command, *, cwd: Path, env: dict) -> str:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _copy_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True)
    with os.scandir(source) as entries:
        for entry in entries:
            src, dst = Path(entry.path), target / entry.name
            if entry.is_symlink():
                dst.symlink_to(os.readlink(src))
            elif entry.is_dir(follow_symlinks=False):
                _copy_tree(src, dst)
            else:
                try:
                    os.link(src, dst)
                except OSError as exc:
                    if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EACCES}:
                        raise
                    shutil.copy2(src, dst)


def _seed_locked_tools(home: Path, repo: Path) -> None:
    from pm.lock import Facts, Lockfile
    from pm.install import _identity
    from pm.registry import get_package
    from pm.store import Store, current_target, digest_matches, tree_digest

    lock = Lockfile(repo / "pm/lock.json")
    target = current_target()
    store = Store(home / "tools")
    store.root.mkdir(parents=True, exist_ok=True)
    facts = Facts(store.root / "facts.json")
    prepared = Path(sys.prefix) / "locked-tools"
    sources = {
        "python": prepared / "python" if (prepared / "python").is_dir() else Path(sys._base_executable).resolve().parents[1],
        "uv": prepared / "uv" if (prepared / "uv").is_dir() else Path(shutil.which("uv")).resolve().parent,
    }
    for name, source in sources.items():
        package = get_package(name)
        version = lock.version(name)
        entry_name = package.store_entry(version, target)
        binary = package.binary(source, target)
        assert binary is not None and binary.is_file()
        expected_version = "Python " + version.split("+", 1)[0] if name == "python" else "uv " + version
        actual_version = subprocess.run([str(binary), "--version"], capture_output=True, text=True,
                                        check=False).stdout.strip()
        assert actual_version == expected_version if name == "python" else actual_version.startswith(expected_version + " ")
        assert not package.verify(source, target)
        for link in source.rglob("*"):
            if link.is_symlink():
                assert link.resolve().is_relative_to(source.resolve())
        destination = store.entry(entry_name)
        assert not destination.exists()
        shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copy2)
        digest = tree_digest(destination)
        identity = _identity(lock, name, target)
        assert digest_matches(destination, digest)
        assert not package.verify(destination, target)
        facts.record(name, version, destination.name, {"PATH": [str(binary.parent).replace(str(source), str(destination))]},
                     store.root, target=target, artifacts=list(identity[1]) if identity else None, digest=digest)
        assert facts.installed(name, version, store.root, identity)


def seed_warm_pm(home: Path, repo: Path) -> None:
    """Keep real CLI tests independent of cold PM provisioning and network speed."""
    import pm.runtime as pm_runtime
    from pm.environments import install_key, store_root, venv_python
    from pm.extras import committed_generation_extras
    from pm.lock import Lockfile
    from pm.packages import Venv
    from pm.paths import lockfile_path
    from pm.registry import get_package
    from pm.store import current_target

    source_venv = Path(sys.prefix)
    source_generation = source_venv.parent
    assert source_generation.parent.name == "test-environment", source_generation
    state = home / "installs" / install_key(repo)
    app_generation = state / "environments" / "e2e"
    _copy_tree(source_generation, app_generation)
    app_python = venv_python(app_generation / "venv")
    facts_path = state / "facts.json"
    facts_path.write_text(json.dumps({
        "schema": 1,
        "packages": {"venv": {
            "environment": str(app_python.parent.parent),
            "extras": [],
            "resolved_lock": str(repo / "uv.lock"),
            "stamp": Venv(repo).expected_stamp([], plugin_dirs=[]),
        }},
    }), encoding="utf-8")
    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        os.environ.pop("HERMES_RUNTIME_DIR", None)
        extras = committed_generation_extras(repo)
        python_package = get_package("python")
        target = current_target()
        version = Lockfile(lockfile_path()).version("python")
        pinned_python = python_package.binary(
            store_root(repo) / python_package.store_entry(version, target), target)
        inputs = pm_runtime._inputs(Path(pm_runtime.__file__).resolve().parent, pinned_python)
    facts_path.write_text(json.dumps({
        "schema": 1,
        "packages": {"venv": {
            "environment": str(app_python.parent.parent),
            "extras": extras,
            "resolved_lock": str(repo / "uv.lock"),
            "stamp": Venv(repo).expected_stamp(extras, plugin_dirs=[]),
        }},
    }), encoding="utf-8")

    pm_generation = state / "pm-runtime" / "generations" / "seed"
    _copy_tree(source_venv, pm_generation)
    (pm_generation / "pm-runtime.json").write_text(json.dumps({"inputs": inputs}), encoding="utf-8")
    (state / "pm-runtime" / "selected.json").write_text(json.dumps({
        "inputs": inputs, "generation": "generations/seed",
    }), encoding="utf-8")
    _seed_locked_tools(home, repo)


def _ar_member(name: str, data: bytes) -> bytes:
    hdr = (
        name.ljust(16).encode()
        + b"0".ljust(12)
        + b"0".ljust(6)
        + b"0".ljust(6)
        + b"100644".ljust(8)
        + str(len(data)).encode().ljust(10)
        + b"`\n"
    )
    pad = b"\n" if len(data) % 2 else b""
    return hdr + data + pad



def make_tar(docroot: Path, name: str, files: dict[str, str]) -> tuple[str, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
    payload = buf.getvalue()
    (docroot / name).write_bytes(payload)
    return name, hashlib.sha256(payload).hexdigest()


@contextmanager
def threaded_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture
def served(tmp_path):
    docroot = tmp_path / "www"
    docroot.mkdir()
    handler = partial(SimpleHTTPRequestHandler, directory=str(docroot))
    with threaded_server(handler) as server:
        yield docroot, f"http://127.0.0.1:{server.server_port}"


def _locked_pm_wheelhouse():
    import tomllib

    from packaging.tags import sys_tags
    from packaging.utils import parse_wheel_filename

    prepared = Path(sys.prefix) / "pm-wheelhouse"
    if not prepared.is_dir():
        return None
    project = Path(__file__).resolve().parents[2] / "pm"
    lock = tomllib.loads((project / "uv.lock").read_text(encoding="utf-8-sig"))
    tags = set(sys_tags())
    for package in lock["package"]:
        if "registry" not in package.get("source", {}):
            continue
        wheels = [wheel for wheel in package["wheels"]
                  if parse_wheel_filename(wheel["url"].rsplit("/", 1)[1])[3] & tags]
        assert wheels, f"no host wheel for {package['name']}"
        wheel = wheels[0]
        data = (prepared / wheel["url"].rsplit("/", 1)[1]).read_bytes()
        assert "sha256:" + hashlib.sha256(data).hexdigest() == wheel["hash"]
    return prepared


@pytest.fixture(scope="module")
def isolated_python(tmp_path_factory):
    from pm.runtime_stage import stage_runtime

    root = tmp_path_factory.mktemp("pm-python")
    uv = shutil.which("uv")
    assert uv, "the worker contract requires real uv"
    python = stage_runtime(Path(uv), Path(sys.executable), root, wheelhouse=_locked_pm_wheelhouse())
    _run([str(python), "-I", "-c", "import importlib.util; assert importlib.util.find_spec('yaml') is None"],
         cwd=root, env=dict(os.environ))
    return python


@pytest.fixture
def client(tmp_path, monkeypatch, isolated_python):
    from pm import paths

    client = importlib.import_module("pm.client")
    monkeypatch.setattr("pm.runtime.runtime_python", lambda **kwargs: isolated_python)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(tmp_path / "store"))
    monkeypatch.setattr(paths, "lockfile_path", lambda: tmp_path / "lock.json")
    return client


def worker_toolchain(client, monkeypatch, isolated_python, injection=""):
    uv = shutil.which("uv")
    assert uv
    worker = Path(client.__file__).with_name("worker.py")
    script = (
        "import runpy, sys, os; from pathlib import Path; "
        f"sys.path.insert(0, {str(worker.parent.parent)!r}); "
        "import pm._uv; "
        f"pm._uv._toolchain = lambda **kwargs: (Path({uv!r}), Path({sys.executable!r}));\n"
        + injection + f"\nrunpy.run_path({str(worker)!r}, run_name='__main__')"
    )
    monkeypatch.setattr(client, "runtime_command", lambda path, **kwargs: [str(isolated_python), "-I", "-B", "-c", script])



@pytest.fixture
def build_worker(client, isolated_python, monkeypatch):
    """Inject prepared real tools only inside the independent worker process."""
    worker_toolchain(client, monkeypatch, isolated_python)
    monkeypatch.setattr(client, "is_runtime", lambda: False)

    def caller_engine(*args, **kwargs):
        pytest.fail("dependency engine ran in the caller, not the PM worker")

    for module, names in {
        "pm.operations": ("build_environment", "lock_project"),
        "pm.build_operations": ("build_requirements_environment", "export_requirements", "check_project_lock"),
    }.items():
        for name in names:
            monkeypatch.setattr(importlib.import_module(module), name, caller_engine)
    return client