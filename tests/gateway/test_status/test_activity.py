"""Active-agent persistence and gateway busy-state tests."""


import json

from gateway import status


class TestParseActiveAgents:
    """The shared read-side coercion used by BOTH HTTP surfaces (/api/status
    and /health/detailed) so the exposed active_agents field is consistent and
    never negative regardless of what the status file holds."""

    def test_valid_int_passthrough(self):
        assert status.parse_active_agents(3) == 3

    def test_zero(self):
        assert status.parse_active_agents(0) == 0


class TestActiveAgentsTurnBoundaryWrite:
    """The load-bearing Phase 1a contract: writing the in-flight count at a
    turn boundary must PRESERVE the lifecycle gateway_state. The whole readout
    depends on active_agents being refreshed per-turn while gateway_state is
    only touched by lifecycle transitions — so an active_agents-only write must
    not clobber it."""

    def test_active_agents_only_write_preserves_gateway_state(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))

        # Lifecycle transition sets running.
        status.write_runtime_status(gateway_state="running", active_agents=0)
        assert status.read_runtime_status()["gateway_state"] == "running"

        # Turn-boundary write: ONLY active_agents (gateway_state left _UNSET).
        status.write_runtime_status(active_agents=2)

        rec = status.read_runtime_status()
        assert rec["active_agents"] == 2
        # The state must survive the per-turn write — this is what makes the
        # _persist_active_agents helper safe to call on every turn.
        assert rec["gateway_state"] == "running"

    def test_status_writes_never_restore_a_stale_desired_state(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        state = tmp_path / "gateway_state.json"
        state.write_text(json.dumps({"gateway_state": "running", "desired_state": "running"}), encoding="utf-8")
        status.write_runtime_status(gateway_state="running")  # snapshot now holds desired_state=running

        state.write_text(json.dumps({**json.loads(state.read_text(encoding="utf-8")), "desired_state": "stopped"}),
                         encoding="utf-8")  # an operator stop, written out of process
        status.write_runtime_status(gateway_state="stopped")

        assert status.read_runtime_status()["desired_state"] == "stopped"

    def test_status_writes_never_add_back_a_desired_state_the_file_no_longer_has(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        state = tmp_path / "gateway_state.json"
        state.write_text(json.dumps({"gateway_state": "running", "desired_state": "running"}), encoding="utf-8")
        status.write_runtime_status(gateway_state="running")
        state.write_text(json.dumps({"gateway_state": "running"}), encoding="utf-8")

        status.write_runtime_status(gateway_state="stopped")

        assert "desired_state" not in status.read_runtime_status()


class TestGatewayBusyDerivation:
    """Pure contract for derive_gateway_busy / derive_gateway_drainable — the
    single shared definition both /api/status and /health/detailed consume."""

    def test_busy_requires_running_state_and_positive_count(self):
        assert status.derive_gateway_busy(
            gateway_running=True, gateway_state="running", active_agents=1
        ) is True
        assert status.derive_gateway_busy(
            gateway_running=True, gateway_state="running", active_agents=0
        ) is False


    def test_drainable_is_running_and_live_independent_of_count(self):
        # Idle running gateway is drainable but NOT busy.
        assert status.derive_gateway_drainable(
            gateway_running=True, gateway_state="running"
        ) is True
        assert status.derive_gateway_busy(
            gateway_running=True, gateway_state="running", active_agents=0
        ) is False

    def test_degraded_gateway_with_work_is_busy_and_drainable(self):
        # Serving with a parked platform (#91547): in-flight turns must not look idle to NAS.
        assert status.derive_gateway_busy(
            gateway_running=True, gateway_state="degraded", active_agents=2
        ) is True
        assert status.derive_gateway_drainable(
            gateway_running=False, gateway_state="degraded"
        ) is False
