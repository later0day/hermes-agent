"""Target-issued execution authority for RoomLink member turns."""

from __future__ import annotations

import contextlib
import hashlib
from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping

from gateway.hosted_rooms_common import bounded_int, compact_json, identifier

POLICY_VERSION = 1
MAX_POLICY_TOOLSETS = 128
MAX_POLICY_ITERATIONS = (1 << 53) - 1
_POLICY_FIELDS = {"version", "target_profile", "enabled_toolsets", "approval_mode", "max_iterations", "policy_digest"}


# A Room decider is orchestration-only: it plans, asks clarifying questions,
# and publishes @mentions that the durable Room scheduler turns into member
# work.  It must not receive generic ``delegate_task``: that tool spawns an
# ephemeral subagent outside the frozen Room roster, bypasses the append-only
# discussion log, and competes with the @mention dispatch protocol.  A live
# qwen-plus E2E exposed the failure mode: the decider repeatedly delegated to
# ordinary subagents while the configured Room worker never received a turn.
#
# ``bot_room`` is deliberately an empty schema marker.  The member's final
# conversational text is the verified room voice; @mentions in that text are
# the SendMessage analogue and the only worker-dispatch mechanism.
ORCHESTRATION_ONLY_TOOLSETS = frozenset(
    {
        "bot_room",  # verified room voice; @mentions ARE the dispatch
        "todo",  # Workflow — plan/track the orchestration
        "clarify",  # ask the user for missing information
    }
)


def orchestration_only_toolsets(base: Iterable[str] | None) -> list[str]:
    """Intersect a member's toolset with the orchestration-only allow-set.

    Faithful to CC's ``applyCoordinatorToolFilter``: a decider keeps only the
    orchestration toolsets it already had (never gaining new ones), and always
    retains ``bot_room`` so it can still speak/@mention. ``base is None`` means
    "every toolset enabled", which collapses to exactly the allow-set.
    """

    if base is None:
        selected = set(ORCHESTRATION_ONLY_TOOLSETS)
    else:
        selected = {
            str(name) for name in base if str(name) in ORCHESTRATION_ONLY_TOOLSETS
        }
    selected.add("bot_room")
    return sorted(selected)


class RoomExecutionPolicyError(ValueError): """A RoomLink execution policy is malformed or no longer current."""


def _policy_digest(unsigned: Mapping[str, Any]) -> str:
    return hashlib.sha256(compact_json(unsigned).encode("ascii")).hexdigest()


def _identifier(value: Any, *, field: str) -> str:
    # Stringifies first (``None`` -> ""), so non-strings also fail as "is invalid".
    return identifier(str(value or ""), label=field, error=RoomExecutionPolicyError, invalid=f"{field} is invalid")


@dataclass(frozen=True)
class RoomExecutionPolicy:
    """Immutable target policy applied at the agent and approval boundaries."""
    version: int
    target_profile: str
    enabled_toolsets: tuple[str, ...]
    approval_mode: str
    max_iterations: int
    policy_digest: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> RoomExecutionPolicy:
        if not isinstance(value, Mapping) or set(value) != _POLICY_FIELDS:
            raise RoomExecutionPolicyError("execution policy fields are invalid")
        if value["version"] != POLICY_VERSION:
            raise RoomExecutionPolicyError("execution policy version is unsupported")
        target_profile = _identifier(value["target_profile"], field="target_profile")
        raw_toolsets = value["enabled_toolsets"]
        if not isinstance(raw_toolsets, list) or not 1 <= len(raw_toolsets) <= MAX_POLICY_TOOLSETS:
            raise RoomExecutionPolicyError("enabled_toolsets are invalid")
        toolsets = tuple(sorted(_identifier(item, field="enabled_toolset") for item in raw_toolsets))
        if len(set(toolsets)) != len(toolsets) or "bot_room" not in toolsets:
            raise RoomExecutionPolicyError("enabled_toolsets are invalid")
        approval_mode = str(value["approval_mode"] or "").strip().lower()
        if approval_mode not in {"manual", "smart", "off"}:
            raise RoomExecutionPolicyError("approval_mode is invalid")
        max_iterations = bounded_int(
            value["max_iterations"], error=RoomExecutionPolicyError, message="max_iterations is invalid", low=1,
            high=MAX_POLICY_ITERATIONS)
        unsigned = {
            "version": POLICY_VERSION, "target_profile": target_profile, "enabled_toolsets": list(toolsets),
            "approval_mode": approval_mode, "max_iterations": max_iterations}
        supplied = str(value["policy_digest"] or "").strip().lower()
        if supplied != _policy_digest(unsigned):
            raise RoomExecutionPolicyError("policy_digest does not match the execution policy")
        return cls(**unsigned, policy_digest=supplied)

    def as_mapping(self) -> dict[str, Any]:
        return {**asdict(self), "enabled_toolsets": list(self.enabled_toolsets)}


@contextlib.contextmanager
def _launch_room_profile_scope():
    """Keep launch credentials available if multiplexing activates midway through policy resolution."""
    from tui_gateway.launch_profile_policy import launch_body, launch_profile_scope_if_multiplexed
    with launch_body(), launch_profile_scope_if_multiplexed():
        yield


def _served_profile_scope(target_profile: str):
    """Runtime scope of the SERVED profile: the launch scope for ``default``, the existing scope when
    the target is already active, else the profile's own home + secret scope (fail closed on an
    unknown profile). The advertised policy is signed for ``target_profile``, so its config and
    credentials must be read there, never from the launch profile's env or whatever home happens to
    be active (#116900)."""
    from hermes_cli.profiles import get_profile_dir, normalize_profile_name, profile_exists, profile_matches_home
    # "default" is the launch home (a `-p x` multiplexer hosts it too), never a switch to ~/.hermes.
    if normalize_profile_name(target_profile) == "default":
        return _launch_room_profile_scope()
    if profile_matches_home(target_profile):
        return contextlib.nullcontext()
    if not profile_exists(target_profile):
        raise RoomExecutionPolicyError(f"target_profile {target_profile!r} is not a live profile")
    from gateway.run import _profile_runtime_scope
    return _profile_runtime_scope(get_profile_dir(target_profile))


def execution_policy_mapping(*, target_profile: str, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve the effective API-server policy from the served ``target_profile``'s own config."""
    target_profile = _identifier(target_profile, field="target_profile")
    if config is None:
        from gateway.run import _load_gateway_config
        with _served_profile_scope(target_profile):
            config = _load_gateway_config()
            return execution_policy_mapping(target_profile=target_profile, config=config)
    if not isinstance(config, Mapping):
        raise RoomExecutionPolicyError("gateway config is invalid")
    from hermes_cli.config import resolve_turn_limit
    from tools.toolsets import _get_platform_tools
    from approval.gate import _YOLO_MODE_FROZEN
    from approval.context import _normalize_approval_mode
    toolsets = sorted({*_get_platform_tools(dict(config), "api_server"), "bot_room"})
    agent = config.get("agent") if isinstance(config.get("agent"), Mapping) else {}
    raw_approvals = config.get("approvals")
    approvals = raw_approvals if isinstance(raw_approvals, Mapping) else {}
    mode = _normalize_approval_mode(approvals.get("mode", "manual"))
    unsigned = {
        "version": POLICY_VERSION, "target_profile": _identifier(target_profile, field="target_profile"),
        "enabled_toolsets": toolsets,
        # Another machine's room never runs unprompted: a profile with approvals off lends as manual,
        # which the turn's bound policy enforces. Process-wide YOLO outranks that policy, so it stays
        # "off" and the catalog refuses it.
        "approval_mode": "off" if _YOLO_MODE_FROZEN else "manual" if mode == "off" else mode,
        "max_iterations": min(resolve_turn_limit(agent.get("max_turns")), MAX_POLICY_ITERATIONS)}
    value = {**unsigned, "policy_digest": _policy_digest(unsigned)}
    return RoomExecutionPolicy.from_mapping(value).as_mapping()


_CURRENT_POLICY: ContextVar[RoomExecutionPolicy | None] = ContextVar("hosted_room_execution_policy", default=None)
_PROFILE_ROUTED: ContextVar[bool] = ContextVar("hosted_room_profile_routed", default=False)


def bind_room_execution_policy(policy: RoomExecutionPolicy) -> Token:
    return _CURRENT_POLICY.set(policy)


def reset_room_execution_policy(token: Token) -> None:
    _CURRENT_POLICY.reset(token)


def current_room_execution_policy() -> RoomExecutionPolicy | None:
    return _CURRENT_POLICY.get()


def bind_profile_routed() -> Token:
    """Mark this scope as a subagent routed to another profile.

    The room policy was signed for the room MEMBER's profile; a child the member delegates to a
    different profile executes as that profile, so its approval mode is the stricter of the room's
    and that profile's own (``approval.context._get_approval_mode``). The mark is set by the
    profile route's own scope, never inferred from profile-name comparisons: a ``-p x`` gateway
    serves its launch home as ``default``."""
    return _PROFILE_ROUTED.set(True)


def reset_profile_routed(token: Token) -> None:
    _PROFILE_ROUTED.reset(token)


def profile_routed() -> bool:
    return _PROFILE_ROUTED.get()


__all__ = [
    "MAX_POLICY_ITERATIONS", "ORCHESTRATION_ONLY_TOOLSETS", "POLICY_VERSION", "RoomExecutionPolicy",
    "RoomExecutionPolicyError", "bind_profile_routed", "bind_room_execution_policy",
    "current_room_execution_policy", "execution_policy_mapping", "orchestration_only_toolsets",
    "profile_routed", "reset_profile_routed", "reset_room_execution_policy"]
