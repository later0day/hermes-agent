"""Shared gateway liveness resolution tests."""


from gateway import status


class TestResolveGatewayLiveness:
    """The single liveness ladder both dashboard status surfaces share.

    Before this existed, /api/status and /api/messaging/platforms each
    open-coded their own ladder and disagreed on the same page load — the
    sidebar read "running" while the Channels page rendered "The gateway is
    not running." These pin the ladder's ordering and its fail-open signal.
    """

    def test_pid_rung_wins_and_skips_later_rungs(self):
        calls = {"health": 0, "runtime_pid": 0}

        def _health():
            calls["health"] += 1
            return True, {"pid": 999}

        def _runtime_pid(runtime, **kw):
            calls["runtime_pid"] += 1
            return 888

        result = status.resolve_gateway_liveness(
            runtime=None,
            health_probe=_health,
            pid_probe=lambda *a, **k: 4242,
            runtime_pid_probe=_runtime_pid,
        )

        assert result.running is True
        assert result.pid == 4242
        assert result.source == "pid"
        # The authoritative rung answered: no lower rung should have run.
        assert calls == {"health": 0, "runtime_pid": 0}


    def test_probe_exception_degrades_instead_of_raising(self, tmp_path, monkeypatch):
        """A raising rung must fall through, never propagate.

        Status endpoints poll this constantly; an exotic /proc or a
        permissions error must not turn into a 500.
        """
        # Empty rendezvous dir: no host gateway owns the role, so the multiplexer rung stays quiet.
        monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path))

        def _boom(*a, **k):
            raise RuntimeError("probe exploded")

        result = status.resolve_gateway_liveness(
            runtime=None,
            health_probe=None,
            pid_probe=_boom,
            runtime_pid_probe=lambda *a, **k: None,
        )

        assert result.running is False
        # probe_error distinguishes "down" from "couldn't tell" for callers
        # that must fail OPEN (the kanban dispatcher warning).
        assert result.probe_error is True


    def test_profile_dir_scopes_every_read_to_that_profile(self, tmp_path):
        """Gateway identity files live in the per-profile home.

        The status readers resolve process-level paths and deliberately
        ignore the HERMES_HOME contextvar override (#56986), so the profile
        directory must be threaded through explicitly or a scoped request
        silently reports a DIFFERENT profile's gateway (#71211).
        """
        profile_dir = tmp_path / "profiles" / "worker"
        profile_dir.mkdir(parents=True)
        seen = {}

        def _pid(pid_path=None, **kw):
            seen["pid_path"] = pid_path

        def _reader(path=None):
            seen["status_path"] = path

        def _runtime_pid(runtime, *, expected_home=None):
            seen["expected_home"] = expected_home

        status.resolve_gateway_liveness(
            profile_dir=profile_dir,
            health_probe=None,
            pid_probe=_pid,
            runtime_reader=_reader,
            runtime_pid_probe=_runtime_pid,
        )

        assert seen["pid_path"] == profile_dir / "gateway.pid"
        assert seen["status_path"] == profile_dir / "gateway_state.json"
        # expected_home is what stops a recycled PID belonging to another
        # profile's live gateway from being reported as this profile's.
        assert seen["expected_home"] == profile_dir
