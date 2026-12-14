"""``platforms.telegram.extra.cron_fresh_thread_per_run`` lets a topic-born continuable cron job
open a fresh thread per run (#76548). Off by default: such a job keeps delivering to its origin
topic, the guard b693bee100bd added. Drives the production ``_deliver_result`` with a live adapter
whose ``create_handoff_thread`` is the only thread primitive."""

from concurrent.futures import Future
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from cron.scheduler import _deliver_result
from gateway.config import Platform


def _deliver(extra, *, origin_thread="100", deliver="origin"):
    adapter = AsyncMock()
    adapter.send.return_value = MagicMock(success=True, message_id="m1", raw_response=None)
    adapter.create_handoff_thread = AsyncMock(return_value="42")
    adapter._session_store = MagicMock()
    pconfig = MagicMock(enabled=True, extra=extra)
    cfg = MagicMock(platforms={Platform.TELEGRAM: pconfig})
    loop = MagicMock()
    loop.is_running.return_value = True

    def run_coro(coro, _loop):
        import asyncio
        future = Future()
        future.set_result(asyncio.run(coro))
        return future

    origin = {"platform": "telegram", "chat_id": "123456789", "user_id": "987654321", "chat_type": "dm"}
    if origin_thread is not None:
        origin["thread_id"] = origin_thread
    job = {"id": "topic-job", "name": "Topic Brief", "deliver": deliver, "attach_to_session": True, "origin": origin}
    with patch("gateway.config.load_gateway_config", return_value=cfg), \
            patch("cron.scheduler.load_config", return_value={"cron": {"wrap_response": False}}), \
            patch("asyncio.run_coroutine_threadsafe", side_effect=run_coro), \
            patch("gateway.mirror.mirror_to_session", return_value=True):
        _deliver_result(job, "Brief content.", adapters={Platform.TELEGRAM: adapter}, loop=loop)
    sent_threads = [(c.kwargs.get("metadata") or {}).get("thread_id") for c in adapter.send.await_args_list]
    return adapter.create_handoff_thread.await_count, sent_threads


@pytest.mark.parametrize("origin, thread, expected", [
    ({"platform": "telegram", "chat_id": "123", "thread_id": 100}, "100", True),
    ({"platform": "telegram", "chat_id": "123", "thread_id": "100"}, 101, False),
    ({"platform": "telegram", "chat_id": "123"}, None, False),
    ({"platform": "API_SERVER", "chat_id": "123", "thread_id": 100}, 100, False),
    ("legacy-provenance", 100, False),
])
def test_origin_thread_identity_and_profile_candidates(origin, thread, expected):
    from cron.scheduler_delivery import _origin_thread_is
    from cron.scheduler_delivery_origin import _job_profile_candidates

    job = {"origin": origin, "run_profile": "run-owner", "profile": "fallback-owner"}
    if isinstance(origin, dict):
        origin["profile_name"] = "origin-owner"
    assert _origin_thread_is(job, thread) is expected
    candidates = _job_profile_candidates(job)
    valid_origin = isinstance(origin, dict) and origin["platform"] == "telegram"
    assert candidates == (["origin-owner"] if valid_origin else []) + ["run-owner", "fallback-owner"]


def test_non_push_origin_falls_back_to_home_channel(monkeypatch):
    from cron.scheduler_delivery import _resolve_delivery_target

    monkeypatch.setenv("TELEGRAM_HOME_CHANNEL", "home-chat")
    job = {"deliver": "origin", "origin": {"platform": "API_SERVER", "chat_id": "old-api-chat"}}
    target = _resolve_delivery_target(job)
    assert target["platform"] == "telegram"
    assert target["chat_id"] == "home-chat"
    assert target["_resolved_from"] == "origin_fallback"


def test_opt_in_opens_a_fresh_thread_for_a_topic_born_job():
    created, sent = _deliver({"cron_fresh_thread_per_run": True})
    assert created == 1
    assert sent and set(sent) == {"42"}


@pytest.mark.parametrize("extra", [{}, {"cron_fresh_thread_per_run": False}, {"cron_fresh_thread_per_run": "yes"}])
def test_default_keeps_delivering_to_the_origin_topic(extra):
    created, sent = _deliver(extra)
    assert created == 0
    assert sent and set(sent) == {"100"}


def test_opt_in_never_replaces_an_explicitly_chosen_topic():
    """A job created outside any topic, delivering to an explicit topic of its own chat: the origin's
    missing thread matches any thread as a wildcard, but the named topic is the user's choice."""
    created, sent = _deliver({"cron_fresh_thread_per_run": True}, origin_thread=None, deliver="telegram:123456789:100")
    assert created == 0
    assert sent and set(sent) == {"100"}
