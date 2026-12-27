"""Each identity scenario supplies its own process-start probe and cache."""

import pytest

from gateway import status_pid_records


@pytest.fixture(autouse=True)
def fresh_process_start_cache(monkeypatch):
    monkeypatch.setattr(status_pid_records, "_own_start_time", None)
