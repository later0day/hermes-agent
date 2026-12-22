"""Deleting a profile from the dashboard tells each chat bound to it (``/agent use``) that it was unbound.

``/agent delete`` in chat notifies the other bound chats; a dashboard delete settled the bindings away
silently, so those chats quietly fell back to the default profile. The fork notified them
(a6f96a72c6). Real router, real binding store and profile delete against a temp HERMES_HOME;
a test-local DingTalk platform records successful standalone sends without external HTTP.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

CID = "cidBOUNDxxxxxxxxxxxxxxxxx=="


@pytest.fixture()
def registered_dingtalk():
    from gateway.platform_registry import PlatformEntry, platform_registry

    sent: list[tuple[str, str]] = []

    async def standalone_sender(pconfig, chat_id, message, *, thread_id=None,
                                media_files=None, force_document=False):
        sent.append((chat_id, message))
        return {"success": True, "message_id": "test-notice"}

    platform_registry.register(PlatformEntry(
        name="dingtalk", label="DingTalk", adapter_factory=lambda config: None,
        check_fn=lambda: True, source="plugin", standalone_sender_fn=standalone_sender,
    ))
    try:
        yield sent
    finally:
        platform_registry.unregister("dingtalk")


@pytest.fixture()
def client(tmp_path, monkeypatch, registered_dingtalk):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "config.yaml").write_text("platforms:\n  dingtalk:\n    enabled: true\n", encoding="utf-8")
    from hermes_cli import web_server

    with TestClient(web_server.app, raise_server_exceptions=False) as c:
        c.headers["Authorization"] = f"Bearer {web_server._SESSION_TOKEN}"
        yield c


def test_dashboard_delete_notifies_and_unbinds_the_bound_chat(client, monkeypatch, registered_dingtalk):
    from gateway.source_agent_binding import SourceAgentBindingStore, source_agent_bindings_db_path
    from hermes_cli import profiles as profiles_mod

    monkeypatch.setattr(profiles_mod, "seed_profile_skills", lambda *a, **k: None)
    assert client.post("/api/profiles", json={"name": "ops"}).status_code == 200
    store = SourceAgentBindingStore(db_path=source_agent_bindings_db_path())
    store.set_binding("source:dingtalk:group:" + CID, "ops",
                      fallback_target={"platform": "dingtalk", "chat_id": CID, "chat_type": "group"})
    store.close()
    sent = registered_dingtalk

    resp = client.delete("/api/profiles/ops")

    assert resp.status_code == 200, resp.text
    assert resp.json()["notified_chats"] == 1
    assert [chat_id for chat_id, _ in sent] == [CID]
    assert "ops" in sent[0][1]
    store = SourceAgentBindingStore(db_path=source_agent_bindings_db_path())
    try:
        assert store.list_bindings(profile_name="ops") == []
    finally:
        store.close()
