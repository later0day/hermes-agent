"""System units resolve the target user's home and executable search path."""

from pathlib import Path

import pytest

import hermes_cli.gateway as gateway_cli


@pytest.mark.platforms("posix")
def test_remaps_default_home(monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: Path("/root")))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setattr(gateway_cli, "get_hermes_home", lambda: Path("/root/.hermes"))
    assert gateway_cli._hermes_home_for_target_user("/home/alice") == "/home/alice/.hermes"


@pytest.mark.platforms("linux")
def test_system_unit_includes_local_bin_in_path(monkeypatch, tmp_path):
    monkeypatch.setattr(gateway_cli, "_system_service_identity",
                        lambda run_as_user=None: ("alice", "alice", str(tmp_path), 1001))
    monkeypatch.setattr(
        gateway_cli, "_build_user_local_paths",
        lambda home_path, existing: [str(home_path / ".local" / "bin")],
    )
    unit = gateway_cli.generate_systemd_unit(system=True)
    assert "/.local/bin" in unit
