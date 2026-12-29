"""What a cron fire reads from its persisted job origin: the DM shape and relay egress discriminators."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import time
from typing import Any, Optional

logger = logging.getLogger("cron.scheduler")

# Gateway platforms whose adapter declares ``supports_async_delivery = False`` (request/response
# only, ``send()`` is a stub) — a cron report can never reach them, so they are never a
# deliver=origin destination.
_NON_PUSH_ORIGIN_PLATFORMS = frozenset({"api_server"})


def _origin_thread_is(job: dict, thread_id) -> bool:
    """Whether ``thread_id`` is the thread/topic recorded on the job's own origin."""
    origin_thread = (_resolve_origin(job) or {}).get("thread_id")
    return origin_thread is not None and str(origin_thread) == str(thread_id)


def _resolve_origin(job: dict) -> Optional[dict]:
    """Extract origin info from a job. Non-dict origins (provenance strings, hand-edited
    jobs.json) are treated as missing — otherwise every fire crashed on ``origin.get``.

    Without this guard, a job tagged with e.g. ``"combined-digest-replaces-x-and-y"`` crashed every fire
    attempt with ``'str' object has no attribute 'get'`` — ``mark_job_run`` recorded the failure, but the
    next tick re-loaded the same poisoned origin and crashed identically until the field was patched
    manually (#18722).
    """
    origin = job.get("origin")
    if isinstance(origin, dict) and origin.get("platform") and origin.get("chat_id"):
        # Jobs stamped before non-push origins stopped being captured (#69304): the api_server
        # adapter's send() is a stub, so honouring this origin fails every fire with
        # last_status=ok. Treat it as missing so deliver=origin takes the home-channel fallback.
        if str(origin["platform"]).lower() in _NON_PUSH_ORIGIN_PLATFORMS:
            return None
        return origin
    return None


def _target_matches_origin(origin: dict, platform_name: str, chat_id: str,
                           thread_id: Optional[str]) -> bool:
    """True when a delivery target is the job's own origin conversation. A pinned origin
    thread_id must match — a target without it is a different lane. Mirror eligibility for
    non-origin targets is decided by ``_target_mirror_eligible``."""
    if (
        not origin
        or str(origin.get("platform", "")).lower() != str(platform_name).lower()
        or str(origin.get("chat_id", "")) != str(chat_id)
    ):
        return False
    origin_thread = origin.get("thread_id")
    return origin_thread is None or str(origin_thread) == str(thread_id or "")


def _is_origin_chat(origin: dict, platform_name: str, chat_id) -> bool:
    return (str(origin.get("platform", "")).lower() == str(platform_name).lower()
            and str(origin.get("chat_id", "")) == str(chat_id))


def target_is_dm(origin: dict, platform_name: str, chat_id) -> bool:
    """Whether a delivery target is a DM, for the seed's chat_type and the in_channel gate. The
    origin's chat_type decides when the target is the origin's chat (any thread in it); any other
    target, and every target of an origin-less job (a manifest-defined or explicitly targeted
    one), reads its own id: Slack DM ids start with "D", and a Telegram private chat's id is the
    user's, always positive (groups and channels are negative). A wrong answer seeds a row the
    reply never resolves to: ``group`` for a DM-topic reply, ``dm`` for a group-topic one."""
    from gateway.delivery import looks_like_telegram_private_chat_id
    origin = origin or {}
    origin_chat_type = str(origin.get("chat_type") or "").lower()
    if origin_chat_type and _is_origin_chat(origin, platform_name, chat_id):
        return origin_chat_type == "dm"
    if str(chat_id).startswith("D"):
        return True
    return (str(platform_name).lower() == "telegram"
            and looks_like_telegram_private_chat_id(str(chat_id)))


def inchannel_seed_allowed(*, is_dm: bool, user_id: Optional[str]) -> bool:
    """Whether the flat in_channel seed may run. Group keys are user-isolated
    (``…:group:<chat_id>:<user_id>``): seeding without a real user_id creates an orphan session no
    reply resolves to — worse than no seed. DM keys omit user_id, so DMs are always seedable."""
    return bool(is_dm or user_id)


def flat_dm_seedable(origin: dict, chat_id) -> bool:
    """Whether a DM that is not the job's origin may get the ``in_channel`` flat seed. The seed takes
    its workspace from the origin and replaces a stopped session, so a job from a group leaves
    another chat's DM to the plain mirror; so does an id that does not say it is a Slack DM."""
    origin_chat_type = str(origin.get("chat_type") or "").lower()
    return origin_chat_type == "dm" or (not origin_chat_type and str(chat_id).startswith("D"))


def _reply_scope_id(t: Any) -> Optional[str]:
    """Workspace id a reply in the target chat carries; None when unknown or claimed by several.
    The origin's own id says nothing about another chat."""
    scope = t.origin.get("scope_id") if _is_origin_chat(t.origin, t.platform_name, t.chat_id) else None
    resolver = getattr(t.runtime_adapter, "scope_id_for_chat", None)
    if not scope and callable(resolver):
        with contextlib.suppress(Exception):
            scope = resolver(str(t.chat_id))
    return scope if isinstance(scope, str) and scope else None


def _per_user_threads(t: Any) -> bool:
    """``thread_sessions_per_user`` as the session store keys it. On a gateway serving several
    profiles that is the launch profile's value, not the job profile's."""
    store_config = getattr(getattr(t.runtime_adapter, "_session_store", None), "config", None)
    value = getattr(store_config, "thread_sessions_per_user", None)
    if isinstance(value, bool):
        return value
    extra = getattr(t.pconfig, "extra", None) or {}
    # The top-level setting reaches platform extras only on adapters the runner starts, not on this config.
    return bool(extra.get("thread_sessions_per_user") or getattr(t.config, "thread_sessions_per_user", False))


def named_thread_seed_kwargs(t: Any, seed_kwargs: dict) -> Optional[dict]:
    """Seed arguments that key a named thread/topic target exactly like its reply, or None to leave
    the brief to the plain mirror, which only appends and so loses it when the thread has no session
    yet (#157965): when the reply's key cannot be known, and when the mirror already
    finds the thread's session (it appends without touching it). Known are Telegram, Slack and
    Discord threads, and a Matrix room only through an origin that names its type (a room id does
    not). Per-user threads key on the replier, so the seed carries the scheduling user."""
    platform = str(t.platform_name).lower()
    if platform == "matrix":
        if (not _is_origin_chat(t.origin, platform, t.chat_id)
                or str(t.origin.get("chat_type") or "").lower() not in ("dm", "group")):
            return None
    elif platform not in ("telegram", "slack", "discord"):
        return None
    kwargs = {**seed_kwargs, "scope_id": _reply_scope_id(t), "keep_existing": True}
    if platform == "slack" and not kwargs["scope_id"]:
        return None
    if platform == "telegram":
        if not str(t.chat_id).lstrip("-").isdigit():
            return None  # an @name target: its replies key on the numeric id
        if t.is_dm_target:
            kwargs["user_id"] = str(t.chat_id)  # a private chat's id is its user's; /topic mode is stored per user
    if not t.is_dm_target and _per_user_threads(t):
        if not t.origin_user_id:
            return None
        kwargs["user_id"] = str(t.origin_user_id)
        return kwargs  # the mirror would settle for another member's session here
    from gateway.mirror import _find_session_id
    if _find_session_id(platform, str(t.chat_id), thread_id=str(t.thread_id), user_id=t.origin_user_id):
        return None
    return kwargs


def stamp_origin_discriminators(t: Any, route_metadata: dict, media_metadata: dict) -> None:
    """Stamp the origin's ``scope_id`` / ``user_id`` / ``chat_type`` / ``user_id_alt`` onto a live send's metadata.

    Relay egress is fail-closed on a discriminator and the RelayAdapter's caches are cold after every
    boot, so the persisted origin supplies them. Origin targets only (a fan-out target's recipient is not
    the origin's author); ``setdefault`` never overrides router or home stamping; ``user_id`` is read by
    relay transports only.
    """
    origin = t.origin if t.origin_target else {}
    discriminators = (
        ("scope_id", origin.get("scope_id")),
        ("user_id", t.origin_user_id if t.is_relay else None),
        # Conversation kind + alternate sender id: an adapter whose send API differs for DMs (DingTalk
        # 1:1 vs group robot send) otherwise guesses "group" once a restart cleared its message cache.
        ("chat_type", origin.get("chat_type")),
        ("user_id_alt", origin.get("user_id_alt")),
    )
    for key, value in discriminators:
        if value:
            route_metadata.setdefault(key, str(value))
            media_metadata.setdefault(key, str(value))


def _binding_session_webhook_status(extra: dict | None) -> tuple[str | None, str | None]:
    """Return a valid DingTalk session webhook, or why it cannot be used."""
    if not isinstance(extra, dict):
        return None, "DingTalk fallback webhook is missing. Send `/agent webhook` from this chat."
    webhook = str(extra.get("session_webhook") or "").strip()
    if not webhook.startswith(("http://", "https://")):
        return None, "DingTalk fallback webhook is missing. Send `/agent webhook` from this chat."
    try:
        expires_ms = int(extra.get("session_webhook_expired_time") or 0)
    except (TypeError, ValueError):
        expires_ms = 0
    if expires_ms and expires_ms <= int(time.time() * 1000):
        return None, "DingTalk session_webhook is expired. Send `/agent webhook` from this chat again."
    return webhook, None


def _job_profile_candidates(job: dict) -> list[str]:
    """Return possible profile names for matching source-agent bindings."""
    origin = _resolve_origin(job) or {}
    candidates: list[str] = []
    value = str(origin.get("profile_name") or "").strip()
    if value:
        candidates.append(value)
    for key in ("run_profile", "profile", "owner_profile"):
        value = str(job.get(key) or "").strip()
        if value and value not in candidates:
            candidates.append(value)
    return candidates


def _resolve_dingtalk_origin_session_webhook_status(
    job: dict, chat_id: str,
) -> tuple[str | None, str | None]:
    """Resolve a DingTalk session webhook captured by ``/agent webhook``."""
    origin = _resolve_origin(job) or {}
    if str(origin.get("platform") or "").lower() != "dingtalk":
        return None, None
    target_chat_id = str(chat_id or origin.get("chat_id") or "").strip()
    if not target_chat_id:
        return None, None

    try:
        from gateway.source_agent_binding import SourceAgentBindingStore
    except ImportError as exc:
        logger.debug("DingTalk origin webhook lookup unavailable: %s", exc)
        return None, None

    store = None
    try:
        store = SourceAgentBindingStore()
        profile_candidates = _job_profile_candidates(job)
        bindings = []
        if profile_candidates:
            seen_keys = set()
            for profile_name in profile_candidates:
                for binding in store.list_bindings(profile_name=profile_name):
                    key = getattr(binding, "source_binding_key", None)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        bindings.append(binding)
        else:
            bindings = store.list_bindings()

        matched_issue = None
        for binding in bindings:
            target = getattr(binding, "fallback_target", None) or {}
            if not isinstance(target, dict):
                continue
            if str(target.get("platform") or "").lower() != "dingtalk":
                continue
            if str(target.get("chat_id") or "").strip() != target_chat_id:
                continue
            webhook, issue = _binding_session_webhook_status(
                getattr(binding, "fallback_extra", None))
            if webhook:
                return webhook, None
            matched_issue = issue or matched_issue
        if matched_issue:
            return None, matched_issue
    except (OSError, sqlite3.Error) as exc:
        logger.warning(
            "Job '%s': failed to resolve DingTalk origin session_webhook: %s",
            job.get("id", "?"), exc)
        return None, "failed to resolve DingTalk origin session_webhook"
    finally:
        if store is not None:
            try:
                store.close()
            except sqlite3.Error:
                logger.debug("Failed to close DingTalk origin binding store", exc_info=True)
    return None, None


async def _send_dingtalk_session_webhook(session_webhook: str, content: str) -> dict:
    """Send cron output through a captured DingTalk session webhook."""
    try:
        import httpx
    except ImportError:
        return {"error": "httpx not installed"}

    payload = {
        "msgtype": "markdown",
        "markdown": {"title": "Hermes", "text": str(content or "")},
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            resp = await client.post(session_webhook, json=payload)
        if resp.status_code >= 300:
            return {"error": (
                f"DingTalk session_webhook send failed HTTP {resp.status_code}: {resp.text[:200]}")}
        try:
            data = resp.json()
        except ValueError:
            return {"error": "DingTalk session_webhook returned a non-JSON success response"}
        if not isinstance(data, dict):
            return {"error": "DingTalk session_webhook returned an invalid success response"}
        if data.get("errcode") != 0:
            detail = str(data.get("errmsg") or "unknown")[:200]
            return {"error": f"DingTalk session_webhook API error {data.get('errcode')}: {detail}"}
        return {"success": True, "platform": "dingtalk"}
    except (httpx.HTTPError, ValueError) as exc:
        detail = str(exc).replace(session_webhook, "<redacted>")[:300]
        return {"error": f"DingTalk session_webhook send failed: {detail}"}
