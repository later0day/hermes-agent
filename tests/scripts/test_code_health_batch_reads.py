"""Bulk tree measurement keeps blob fidelity without a Git process per file."""

from scripts.code_health import gitio
from scripts.code_health.measure import Measurer
from scripts.code_health.config import rule_applies, rule_applies_after_a_move
from scripts.code_health.ruff_runner import resolve_ruff
import pytest
from tests.scripts.test_code_health import _git, _repo


def test_revision_measurement_reads_blobs_in_one_process(tmp_path, monkeypatch):
    repo, _ = _repo(tmp_path)
    blobs = {
        "pkg/bom.py": b"\xef\xbb\xbfVALUE = 1\r\n",
        "pkg/space name.py": b"VALUE = '\xff'\n",
        "pkg/line\nbreak.py": b"",
    }
    for name, data in blobs.items():
        (repo / name).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "binary-safe source fixtures")
    revision = _git(repo, "rev-parse", "HEAD")
    paths = [*blobs, "pkg/missing\nname.py", "pkg/a.py"]
    expected = {path: text for path in paths
                if (text := gitio.read_file(repo, revision, path)) is not None}
    calls = []
    original_run = gitio.subprocess.run

    def run(*args, **kwargs):
        calls.append(args[0])
        return original_run(*args, **kwargs)

    monkeypatch.setattr(gitio.subprocess, "run", run)
    measurer = Measurer(repo, [], set(), frozenset())
    monkeypatch.setattr(measurer, "_measure_in", lambda root, contents, applies: contents)
    assert measurer.measure(revision, paths) == expected
    assert len(calls) == 1


def test_worktree_measurement_reads_live_files_without_git(tmp_path, monkeypatch):
    repo, _ = _repo(tmp_path)
    path = repo / "pkg/a.py"
    path.write_bytes(b"\xef\xbb\xbfVALUE = 2\r\n")
    measurer = Measurer(repo, [], set(), frozenset())
    monkeypatch.setattr(measurer, "_measure_in", lambda root, contents, applies: contents)

    def unexpected_git(*args, **kwargs):
        raise AssertionError("worktree reads must not spawn Git")

    monkeypatch.setattr(gitio.subprocess, "run", unexpected_git)
    assert measurer.measure(None, ["pkg/a.py", "pkg/missing.py"]) == {
        "pkg/a.py": "VALUE = 2\n",
    }


@pytest.mark.parametrize("applies", [rule_applies, rule_applies_after_a_move])
def test_parallel_measurements_match_serial_findings_and_parse_errors(tmp_path, monkeypatch, applies):
    repo, _ = _repo(tmp_path)
    source = "import os\nVALUE = os.getenv('HERMES_UNKNOWN')\ndef legacy():\n    try:\n        pass\n    except Exception:\n        pass\n"
    contents = {f"pkg/module_{index}.py": source for index in range(128)}
    contents["pkg/broken.py"] = "def broken(:\n"
    for path, text in contents.items():
        (repo / path).write_text(text)
    measurer = Measurer(repo, resolve_ruff(repo), set(), frozenset())
    monkeypatch.setattr("scripts.code_health.measure.os.cpu_count", lambda: 1)
    serial = measurer._measure_in(repo, contents, applies)
    monkeypatch.setattr("scripts.code_health.measure.os.cpu_count", lambda: 2)
    parallel = measurer._measure_in(repo, contents, applies)
    assert parallel == serial
    assert parallel["pkg/broken.py"].error
    assert parallel["pkg/module_0.py"].hits
