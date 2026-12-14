"""Shared fixtures for hosted-room service tests."""

from __future__ import annotations

import pytest
from persistence_assembly import open_persistence
from persistence_assembly import profile_scope


@pytest.fixture(name="store")
def store_fixture(tmp_path):
    """A store handle on the test home, closed at teardown."""
    handle = open_persistence(profile_scope(home=tmp_path))
    yield handle
    handle.close()
