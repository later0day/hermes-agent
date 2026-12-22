"""Respawn governance and launchd supervision tests."""


from gateway import status


class TestRespawnStormBreaker:
    def test_no_storm_under_threshold(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        for _ in range(5):
            result = status.record_start_and_check_storm(
                max_starts=5, window_s=120.0
            )
            assert result is None


class TestLaunchdPlistRespawnGovernance:
    def test_plist_has_throttle_interval(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        from hermes_cli.gateway import generate_launchd_plist

        plist = generate_launchd_plist()
        assert "<key>ThrottleInterval</key>" in plist
        assert "<key>ExitTimeOut</key>" in plist
        assert "<key>KeepAlive</key>" in plist

    def test_plist_exit_timeout_uses_full_gui_domain_clamp(self, tmp_path, monkeypatch):
        """launchd's gui domain clamps ExitTimeOut at 60s; ask for all of it.

        Anything above 60 is silently clamped, anything below throws away
        drain headroom the gateway could have used before SIGKILL.
        """
        import re

        from gateway.restart import LAUNCHD_GUI_EXIT_TIMEOUT_CLAMP_S, LAUNCHD_STOP_CLEANUP_RESERVE_S
        from hermes_cli.gateway import generate_launchd_plist

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        plist = generate_launchd_plist()
        m = re.search(r"<key>ExitTimeOut</key>\s*<integer>(\d+)</integer>", plist)
        assert m, plist
        # Ask for the whole gui-domain clamp, and leave room for post-drain cleanup inside it.
        assert int(m.group(1)) >= LAUNCHD_GUI_EXIT_TIMEOUT_CLAMP_S > LAUNCHD_STOP_CLEANUP_RESERVE_S
