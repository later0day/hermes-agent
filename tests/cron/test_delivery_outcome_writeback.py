"""A queued cron delivery's real outcome is written back onto the run that queued it.

The in-process run hands its send to the durable queue and books ``delivery_queued`` /
ledger ``queued``. Once a gateway drain sends or refuses it, the job and the ledger must
say what actually happened (main's inline ``ok``/``delivered`` and ``delivery_failed``/
``failed`` + error) — including when the drain wins the race against the run's own
bookkeeping write.
"""
import pytest

from cron import executions, jobs, scheduler
from gateway.config import GatewayConfig, Platform, PlatformConfig


@pytest.mark.parametrize("capped", [False, True], ids=["natural", "iteration_cap"])
@pytest.mark.parametrize("drain_timing", ["after_run", "before_bookkeeping"])
@pytest.mark.parametrize("transport_ok", [True, False], ids=["sent", "refused"])
def test_drained_delivery_outcome_is_written_back(tmp_path, monkeypatch, transport_ok, drain_timing, capped):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    config = GatewayConfig()
    config.platforms[Platform.TELEGRAM] = PlatformConfig(enabled=True)
    monkeypatch.setattr("gateway.config.load_gateway_config", lambda: config)
    sent = []

    async def send(platform, pconfig, chat_id, text, **kwargs):
        sent.append(text)
        return {"success": transport_ok, "message_id": "r",
                "error": None if transport_ok else "transport refused"}

    monkeypatch.setattr("gateway.outbound.send._send_to_platform", send)

    def run_job(job, **kwargs):
        if capped:
            job["_max_iteration_handoff"] = True
        return True, "raw", "the result", None

    monkeypatch.setattr(scheduler, "run_job", run_job)
    if drain_timing == "before_bookkeeping":
        from cron import delivery_queue
        real_enqueue = delivery_queue.enqueue

        def enqueue_then_drain(*args, **kwargs):
            queued = real_enqueue(*args, **kwargs)
            assert scheduler.drain_delivery_queue({}, None) == 1
            return queued

        monkeypatch.setattr(delivery_queue, "enqueue", enqueue_then_drain)

    job = jobs.create_job(prompt="p", schedule="every 1h", deliver="telegram:fixture")
    scheduler.run_one_job(job)
    if drain_timing == "after_run":
        assert sent == [], "the run only queues; the gateway drain sends"
        assert scheduler.drain_delivery_queue({}, None) == 1

    assert len(sent) == 1
    saved = jobs.get_job(job["id"])
    row = executions.latest_execution(job["id"])
    if transport_ok:
        expected_status = "degraded" if capped else "ok"
        assert (saved["last_status"], saved["last_delivery_error"]) == (expected_status, None)
        assert saved["last_error"] is None
        assert saved["failure_streak"] == 0
        assert row["status"] == "completed"
        assert row["delivery_outcome"] == "delivered"
    else:
        assert saved["last_status"] == "delivery_failed"
        assert "transport refused" in saved["last_delivery_error"]
        assert row["delivery_outcome"] == "failed"
