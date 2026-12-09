from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from gateway.platforms.base import MessageEvent, MessageType, SendResult
from gateway.run import GatewayRunner
from gateway.run_turn_image_resend import (
    RECENT_IMAGE_RESEND_NOT_HANDLED,
    find_latest_attached_image_path,
    maybe_resend_recent_image,
    wants_recent_image_resend,
)
from gateway.session import SessionSource


@pytest.fixture(autouse=True)
def _chinese_locale(monkeypatch):
    """Preserve the original Chinese-facing contract now that messages use i18n."""
    from agent.i18n import reset_language_cache

    monkeypatch.setenv("HERMES_LANGUAGE", "zh")
    reset_language_cache()
    yield
    reset_language_cache()


@pytest.fixture(autouse=True)
def _dingtalk_platform():
    # Expose DingTalk through the same dynamic registry path as the external plugin.
    from gateway.platform_registry import PlatformEntry, platform_registry

    entry = PlatformEntry(
        name="dingtalk", label="DingTalk", adapter_factory=lambda _config: None,
        check_fn=lambda: True, source="plugin",
    )
    scope = platform_registry.current_scope_key()
    previous = platform_registry.snapshot_registration("dingtalk", scope=scope)
    platform_registry.register(entry, scope=scope)
    try:
        yield
    finally:
        platform_registry.restore_registration("dingtalk", (entry, None), previous, scope=scope)


class _FakeSessionDB:
    def __init__(self, messages):
        self.messages = messages
        self.appended = []

    async def get_messages(self, session_id):
        return self.messages

    async def append_message(self, session_id, role, content, **kwargs):
        self.appended.append((session_id, role, content, kwargs))


def _dingtalk_source():
    return SessionSource(
        platform=Platform("dingtalk"),
        chat_id="cid-test",
        chat_type="group",
        user_id="user-test",
        user_name="tester",
    )


def _dingtalk_event(text, *, media_urls=None):
    source = _dingtalk_source()
    return MessageEvent(
        text=text,
        message_type=MessageType.TEXT,
        source=source,
        message_id="msg-test",
        media_urls=media_urls or [],
    )


def _telegram_source():
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-1001",
        chat_type="group",
        user_id="user-test",
        user_name="tester",
    )


def test_recent_image_resend_intent_detection():
    assert wants_recent_image_resend("图片重新发送给我")
    assert wants_recent_image_resend("刚才那个图片发给我")
    assert wants_recent_image_resend("resend the last image")
    assert not wants_recent_image_resend("这张图片里是什么")
    assert not wants_recent_image_resend("重新解释一下这段话")


def test_find_latest_attached_image_path_uses_newest_existing_file(tmp_path):
    old_image = tmp_path / "old.jpg"
    new_image = tmp_path / "new.png"
    old_image.write_bytes(b"old")
    new_image.write_bytes(b"new")

    messages = [
        {"role": "user", "content": f"[Image attached at: {old_image}]"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "[Image attached at: /missing/image.png]"},
        {"role": "user", "content": f"看这个\n[Image attached at: {new_image}]"},
    ]

    assert find_latest_attached_image_path(messages) == str(new_image)


@pytest.mark.asyncio
async def test_gateway_resends_recent_image_via_native_adapter(tmp_path):
    image_path = tmp_path / "latest.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    session_db = _FakeSessionDB(
        [{"role": "user", "content": f"之前的图片\n[Image attached at: {image_path}]"}]
    )
    adapter = type(
        "FakeAdapter",
        (),
        {
            "send_image_file": AsyncMock(
                return_value=SendResult(success=True, message_id="native-img")
            )
        },
    )()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.adapters = {Platform("dingtalk"): adapter}
    runner._session_db = session_db
    runner._delivery_adapter_for = lambda _source: adapter

    event = _dingtalk_event("图片重新发送给我")
    result = await maybe_resend_recent_image(
        runner, event, event.source, "session-id"
    )

    assert result is None
    adapter.send_image_file.assert_awaited_once_with(
        chat_id="cid-test",
        image_path=str(image_path),
        caption="最近一张图片重新发给你。",
        reply_to="msg-test",
        metadata=None,
    )
    assert session_db.appended == [
        (
            "session-id",
            "user",
            "图片重新发送给我",
            {"platform_message_id": "msg-test"},
        ),
        (
            "session-id",
            "assistant",
            f"[resent image attachment: {image_path}]",
            {},
        ),
    ]


@pytest.mark.asyncio
async def test_gateway_recent_image_resend_ignores_non_resend_text(tmp_path):
    image_path = tmp_path / "latest.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    session_db = _FakeSessionDB(
        [{"role": "user", "content": f"[Image attached at: {image_path}]"}]
    )
    adapter = type(
        "FakeAdapter",
        (),
        {"send_image_file": AsyncMock()},
    )()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.adapters = {Platform("dingtalk"): adapter}
    runner._session_db = session_db
    runner._delivery_adapter_for = lambda _source: adapter

    event = _dingtalk_event("这张图片里是什么")
    result = await maybe_resend_recent_image(
        runner, event, event.source, "session-id"
    )

    assert result is RECENT_IMAGE_RESEND_NOT_HANDLED
    adapter.send_image_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_gateway_recent_image_resend_is_dingtalk_only(tmp_path):
    image_path = tmp_path / "latest.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    session_db = _FakeSessionDB(
        [{"role": "user", "content": f"[Image attached at: {image_path}]"}]
    )
    adapter = type(
        "FakeAdapter",
        (),
        {"send_image_file": AsyncMock()},
    )()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner._session_db = session_db
    runner._delivery_adapter_for = lambda _source: adapter
    source = _telegram_source()
    event = MessageEvent(
        text="图片重新发送给我",
        message_type=MessageType.TEXT,
        source=source,
        message_id="msg-test",
    )

    result = await maybe_resend_recent_image(
        runner, event, source, "session-id"
    )

    assert result is RECENT_IMAGE_RESEND_NOT_HANDLED
    adapter.send_image_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_gateway_recent_image_resend_reports_missing_history():
    session_db = _FakeSessionDB([{"role": "assistant", "content": "no image"}])
    adapter = type(
        "FakeAdapter",
        (),
        {"send_image_file": AsyncMock()},
    )()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.adapters = {Platform("dingtalk"): adapter}
    runner._session_db = session_db
    runner._delivery_adapter_for = lambda _source: adapter

    event = _dingtalk_event("刚才那个图片发给我")
    result = await maybe_resend_recent_image(
        runner, event, event.source, "session-id"
    )

    assert "没找到" in result
    adapter.send_image_file.assert_not_awaited()
