"""Resolve explicitly approved, exact-destination check-baseline migrations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts.code_health import gitio

MANIFEST = "scripts/ci/check_baseline_migrations.json"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _approved_migration(repo: Path, base: str, head: str) -> dict[str, str] | None:
    content = gitio.read_file(repo, head, MANIFEST)
    if content is None:
        return None
    try:
        entries = json.loads(content)
        if not isinstance(entries, list):
            raise ValueError("expected an array")
        matches = [entry for entry in entries if entry["from"] == base]
        if len(matches) > 1:
            raise ValueError("duplicate destination baseline")
        if not matches:
            return None
        entry = matches[0]
        if any(not re.fullmatch(r"[0-9a-f]{40}", entry[key]) for key in ("from", "to", "approved_at")):
            raise ValueError("migration revisions must be full commit SHAs")
        if not isinstance(entry["reason"], str) or not entry["reason"].strip():
            raise ValueError("migration requires an approval reason")
        return entry
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"Invalid check-baseline migration: {error}") from error


def needs_history(repo: Path, base: str, head: str) -> bool:
    if base == EMPTY_TREE:
        return False
    return _approved_migration(repo, gitio.resolve_rev(repo, base), head) is not None


def resolve_baseline(repo: Path, base: str, head: str) -> str:
    if base == EMPTY_TREE:
        return base
    base = gitio.resolve_rev(repo, base)
    entry = _approved_migration(repo, base, head)
    if entry is None:
        return base
    pairs = ((base, entry["approved_at"]), (entry["to"], entry["approved_at"]), (entry["approved_at"], head))
    for ancestor, descendant in pairs:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo, capture_output=True, stdin=subprocess.DEVNULL, timeout=30, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Cannot verify check-baseline migration ancestry: {ancestor} -> {descendant}")
    print(f"checks: approved baseline migration {base} -> {entry['to']}: {entry['reason']}", file=sys.stderr)
    return entry["to"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--needs-history", action="store_true")
    args = parser.parse_args()
    try:
        if args.needs_history:
            print("true" if needs_history(args.repo, args.base, args.head) else "false")
        else:
            print(resolve_baseline(args.repo, args.base, args.head))
        return 0
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
