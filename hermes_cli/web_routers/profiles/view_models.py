"""Pure profile-list filters, pinned reach, project-tree folding and PR result parsing."""

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from persistence import AuthorityRefusal, SessionId
from persistence.conversation.sessions import SessionQuery, SessionWindow

_PR_URL_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)/?$")


def _recency(s: dict[str, Any]) -> Any:
    return s.get("last_active") or s.get("started_at") or 0



def _csv_list(value: Optional[str]) -> list[str]:
    return [s.strip() for s in (value or "").split(",") if s.strip()]



def _fold_case(text: str) -> str:
    """Case-fold that matches whatever a client locale lowers to: Turkish dotted/dotless I fold to ``i``, so
    the server's matches are a superset of the client's own locale-aware filter, which still runs."""
    return text.casefold().replace("\u0307", "").replace("\u0131", "i")



class _PinnedReach:
    """Whether a listed row's delete would remove a pinned record, by the writer's own target walk
    (``delete_footprint``: every segment of the conversation, a sibling continuation, a delegate subtree),
    so no unlisted record escapes the check. A walk the store refuses counts as pinned: a clean-up must not
    offer what it cannot vouch for.

    The walk scans the store, so it runs only for rows that share a family with a pinned record. Every edge
    the walk follows (a continuation, a reset segment, a delegate child) is a parent link or a
    ``_delegate_from`` marker, so one read of those links per profile tells which rows can reach a pin."""

    def __init__(self, store, owner) -> None:
        self._store, self._owner = store, owner
        self._hot: Optional[set[str]] = None

    def _families_with_a_pin(self) -> set[str]:
        entries = self._store.sessions.list_sessions(
            SessionQuery(include_children=True, include_subagents=True, include_archived=True, include_hidden=True,
                         include_pinned=True, project_compression_tips=False),
            SessionWindow(limit=None), compact_rows=True, include_preview=False)
        link: dict[str, str] = {}  # union-find over parent links and delegate markers

        def root(sid: str) -> str:
            while (up := link.get(sid, sid)) != sid:
                link[sid] = link.get(up, up)
                sid = up
            return sid

        def join(child: str, parent: Optional[str]) -> None:
            if parent:
                link[root(child)] = root(parent)

        pinned = []
        for entry in entries:
            record = entry.session
            join(record.session_id, record.parent_session_id)
            if record.pinned:
                pinned.append(record.session_id)
        for sid in self._store.sessions.session_ids_with_model_config_key("_delegate_from") if pinned else ():
            record = self._store.sessions.get(sid)
            marker = None if record is None else record.model_config.get("_delegate_from")
            join(sid, marker if isinstance(marker, str) else None)
        hot = {root(sid) for sid in pinned}
        return {entry.session.session_id for entry in entries if root(entry.session.session_id) in hot}

    def __call__(self, row: dict[str, Any]) -> bool:
        if row.get("pinned"):
            return True
        if self._hot is None:
            self._hot = self._families_with_a_pin()
        if row["id"] not in self._hot:
            return False
        try:
            targets = self._store.runtime.delete_footprint(SessionId(row["id"]), owner=self._owner).targets
        except AuthorityRefusal:
            return True
        return any((record := self._store.sessions.get(SessionId(sid))) is not None and record.pinned for sid in targets)



@dataclass(frozen=True)
class _ListRowFilter:
    """Row predicates a client would otherwise apply over EVERY page (#165272): Desktop's History
    search (``search`` in a row's title, first-message preview or id, case-insensitive) and its
    clean-up dry run (``active_before``: last activity before that epoch; ``max_messages``;
    ``exclude_pinned``: no chat whose delete would remove a pinned record, by the delete's own target walk).
    While one is set the profile is read once and matched here, ``total`` counts the matches, and the
    archived view is a predicate (a pinned back-fill row outside it is not a match)."""

    archived: str
    search: str = ""
    active_before: Optional[float] = None
    max_messages: Optional[int] = None
    exclude_pinned: bool = False
    #: The owner rule the delete walk reads stored owners by (the canonical delete's own ``owner_rule()``).
    owner: Any = None

    @property
    def active(self) -> bool:
        return (bool(self.search) or self.active_before is not None or self.max_messages is not None
                or self.exclude_pinned)

    def matches(self, row: dict[str, Any], pinned: Optional[Callable[[dict[str, Any]], bool]]) -> bool:
        """``pinned``: the profile's :class:`_PinnedReach` while ``exclude_pinned`` is set."""
        if self.archived != "include" and bool(row.get("archived")) != (self.archived == "only"):
            return False
        haystack = _fold_case(f"{row.get('title') or ''}\n{row.get('preview') or ''}\n{row.get('id') or ''}")
        last_active = row.get("last_active") or row.get("started_at") or 0
        return ((not self.search or self.search in haystack)
                and (self.active_before is None or 0 < last_active < self.active_before)
                and (self.max_messages is None or (row.get("message_count") or 0) <= self.max_messages)
                and not (pinned is not None and pinned(row)))



def _merge_by_id(into: dict[str, dict[str, Any]], entries: list[dict[str, Any]], child_key: str) -> None:
    """Fold ``entries`` into ``into`` by id, recursing through one child list (repos merge
    their lanes, lanes merge their sessions). Counts add up; everything else is
    first-writer, since the entries describe the same path either way."""
    for entry in entries:
        existing = into.get(entry["id"])
        if existing is None:
            into[entry["id"]] = entry
            continue
        if child_key == "sessions":
            existing["sessions"].extend(entry.get("sessions") or [])
        else:
            children: dict[str, dict[str, Any]] = {c["id"]: c for c in existing.get(child_key) or []}
            _merge_by_id(children, entry.get(child_key) or [], "sessions")
            existing[child_key] = list(children.values())
        if "sessionCount" in existing:
            existing["sessionCount"] = (existing.get("sessionCount") or 0) + (entry.get("sessionCount") or 0)



def _merge_profile_tree(
    merged: dict[str, dict[str, Any]], projects: list[dict[str, Any]], profile: str,
    preview_limit: int) -> None:
    """Fold one profile's projects into the shared tree, keyed by folder: the same checkout
    in two profiles is one group, as is ``__no_project__`` (else one "Home" per profile), and
    a declared project (``p_<hash>``) folds with another profile's auto entry for the same
    folder. Sessions carry the owning profile; a group header never claims a single owner."""
    for project in projects:
        lane_sessions = (s for r in project.get("repos") or []
                         for lane in r.get("groups") or []
                         for s in lane.get("sessions") or [])
        for session in [*lane_sessions, *(project.get("previewSessions") or [])]:
            session["profile"] = profile
            session["is_default_profile"] = profile == "default"

        # Same folder-identity notion the per-profile tree builder uses (``_path_key``):
        # shape-derived — Windows paths case-fold on any host, separators unify, NFC —
        # so the cross-profile merge agrees by construction with the trees it merges.
        from tui_gateway.project_tree import _path_key
        key = _path_key(project.get("path") or project["id"])
        # A per-profile read is merged again by its caller, which cannot compute this key.
        project["mergeKey"] = key
        existing = merged.get(key)
        if existing is None:
            merged[key] = project
            continue

        # A declared project carries the label, color and icon the user chose, so it wins
        # the identity when it meets another profile's auto entry.
        if existing.get("isAuto") and not project.get("isAuto"):
            existing, project = project, existing
            merged[key] = existing

        repos: dict[str, dict[str, Any]] = {r["id"]: r for r in existing.get("repos") or []}
        _merge_by_id(repos, project.get("repos") or [], "groups")
        existing["repos"] = list(repos.values())
        for total_key in ("sessionCount", "totalTokens", "totalCostUsd"):
            existing[total_key] = (existing.get(total_key) or 0) + (project.get(total_key) or 0)
        existing["lastActive"] = max(existing.get("lastActive") or 0, project.get("lastActive") or 0)
        previews = (existing.get("previewSessions") or []) + (project.get("previewSessions") or [])
        previews.sort(key=_recency, reverse=True)
        existing["previewSessions"] = previews[:preview_limit]



def _pr_url_from_tool_output(content: str) -> Optional[tuple[int, str]]:
    """The (number, url) a tool result announces, or None."""
    try:
        output = (json.loads(content) or {}).get("output")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None
    if not isinstance(output, str):
        return None
    match = _PR_URL_RE.match(output.strip())
    return (int(match.group(1)), match.group(0)) if match else None
