"""Approved history imports never waive new changes or trust an uncommitted manifest."""

import json
import io
import os
from pathlib import Path
import subprocess

import pytest

from scripts.check_baselines import EMPTY_TREE, MANIFEST, needs_history, resolve_baseline
from scripts import pre_push


def git(repo: Path, *arguments: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.check_output(["git", "-C", str(repo), *arguments], text=True, env=env).strip()


@pytest.fixture
def history(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Baseline Test")
    git(tmp_path, "config", "user.email", "baseline@example.invalid")
    commits = []
    for name in ("destination", "official", "approved"):
        git(tmp_path, "commit", "--allow-empty", "-qm", name)
        commits.append(git(tmp_path, "rev-parse", "HEAD"))
    return tmp_path, commits


def commit_manifest(repo, commits, **overrides):
    entry = dict(zip(("from", "to", "approved_at"), commits))
    entry.update(reason="Explicitly approved history import", **overrides)
    path = repo / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([entry]), encoding="utf-8")
    git(repo, "add", MANIFEST)
    git(repo, "commit", "-qm", "Record approval")
    return git(repo, "rev-parse", "HEAD")


def test_migration_only_applies_to_exact_destination_and_tracked_approval(history):
    repo, commits = history
    assert resolve_baseline(repo, commits[0], "HEAD") == commits[0]
    head = commit_manifest(repo, commits)
    assert resolve_baseline(repo, commits[0], head) == commits[1]
    assert resolve_baseline(repo, commits[1], head) == commits[1]
    assert resolve_baseline(repo, head, head) == head
    (repo / MANIFEST).write_text("invalid dirty approval", encoding="utf-8")
    assert resolve_baseline(repo, commits[0], head) == commits[1]
    assert resolve_baseline(repo, commits[0], commits[2]) == commits[0]


@pytest.mark.parametrize("field", ["from", "to", "approved_at"])
def test_migration_rejects_invalid_or_unrelated_revision(history, field):
    repo, commits = history
    head = commit_manifest(repo, commits, **{field: "f" * 40})
    if field == "from":
        assert resolve_baseline(repo, commits[0], head) == commits[0]
    else:
        with pytest.raises(RuntimeError, match="ancestry"):
            resolve_baseline(repo, commits[0], head)


def test_migration_rejects_approval_that_predates_import(history):
    repo, commits = history
    head = commit_manifest(repo, commits, approved_at=commits[0])
    with pytest.raises(RuntimeError, match="ancestry"):
        resolve_baseline(repo, commits[0], head)


def test_initial_push_keeps_the_empty_tree_baseline(history):
    repo, commits = history
    head = commit_manifest(repo, commits)
    assert resolve_baseline(repo, EMPTY_TREE, head) == EMPTY_TREE


def test_normal_push_uses_approved_range_without_hiding_a_failed_check(history, monkeypatch):
    repo, commits = history
    (repo / "scripts").mkdir()
    (repo / "scripts/check").write_text("print('fixture checker')\n", encoding="utf-8")
    git(repo, "add", "scripts/check")
    git(repo, "commit", "-qm", "Add checker")
    head = commit_manifest(repo, commits)
    monkeypatch.setattr(pre_push.sys, "stdin", io.StringIO(f"refs/heads/main {head} refs/heads/main {commits[0]}\n"))
    observed = []

    def failing_check(repo, base, checked_head, **kwargs):
        observed.append((base, checked_head))
        return 1

    monkeypatch.setattr(pre_push, "_run_for_diff", failing_check)
    assert pre_push._run_from_git_stdin(repo) == 1
    assert observed == [(commits[1], head)]


def test_shallow_ci_fails_closed_until_approved_ancestry_is_available(history):
    repo, commits = history
    head = commit_manifest(repo, commits)
    clone = repo / "shallow-checkout"
    git(repo, "clone", "--quiet", "--depth=1", repo.as_uri(), str(clone))
    git(clone, "fetch", "--quiet", "--depth=1", "origin", commits[0])
    assert needs_history(clone, commits[0], head)
    with pytest.raises(RuntimeError, match="ancestry"):
        resolve_baseline(clone, commits[0], head)
    git(clone, "fetch", "--quiet", "--unshallow", "origin")
    assert resolve_baseline(clone, commits[0], head) == commits[1]
