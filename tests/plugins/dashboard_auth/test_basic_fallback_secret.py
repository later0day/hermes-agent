"""An unconfigured signing key survives repeated registration for the same home."""
from __future__ import annotations

import importlib


def test_unconfigured_secret_is_stable_across_re_registration(monkeypatch):
    basic = importlib.import_module("plugins.dashboard_auth.basic")
    monkeypatch.delenv("HERMES_DASHBOARD_BASIC_AUTH_SECRET", raising=False)

    first = basic._resolve_secret({})

    assert first and basic._resolve_secret({}) == first
    assert basic._resolve_secret({"secret": "explicit-key"}) != first  # an explicit secret still wins
