"""Offline behavior contracts for scratchpad routing demos and JSON boundaries.

Load core source into a private namespace with a controlled import seam: the
scripts' production sys.path insertion is recorded, never applied, and both
provider bindings are offline. No script entry point is executed.
"""

import builtins
import json
import logging
import re
import sys
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEMOS = ("coordinator_demo", "coordinator_demo2")
SCRIPTS = (*DEMOS, "first_hop_probe")


class OfflineClient:
    def __init__(self, owner, settings):
        self.owner = owner
        self.settings = settings
        self.events = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(side_effect=owner.request))
        )

    async def __aenter__(self):
        self.events.append("enter")
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.events.append(("close", exc))


class OfflineProvider:
    def __init__(self):
        self.request = AsyncMock()
        self.clients = []

    def construct(self, **settings):
        client = OfflineClient(self, settings)
        self.clients.append(client)
        return client


def load_script(name, environment=None):
    path = (ROOT / "scratchpad" / f"{name}.py").resolve()
    assert path.parent == ROOT / "scratchpad"
    provider = OfflineProvider()
    sleep = AsyncMock()
    path_insert = Mock()
    imports = {
        "asyncio": SimpleNamespace(sleep=sleep),
        "json": SimpleNamespace(loads=json.loads),
        "logging": logging,
        "os": SimpleNamespace(environ={} if environment is None else environment),
        "re": re,
        "sys": SimpleNamespace(path=SimpleNamespace(insert=path_insert)),
        "time": SimpleNamespace(time=time.time),
        "agent.auxiliary_client": SimpleNamespace(async_call_llm=provider.request),
        "openai": SimpleNamespace(AsyncOpenAI=provider.construct),
    }

    def offline_import(module_name, globals=None, locals=None, fromlist=(), level=0):
        if module_name == "__future__":
            return builtins.__import__(module_name, globals, locals, fromlist, level)
        if level or module_name not in imports:
            raise AssertionError(f"Unexpected offline import: {module_name}")
        return imports[module_name]

    module_name = f"offline_scratchpad.{name}"
    module = ModuleType(module_name)
    module.__file__ = str(path)
    module.__builtins__ = dict(vars(builtins), __import__=offline_import)
    loader = SourceFileLoader(module_name, str(path))
    exec(compile(loader.get_source(module_name), str(path), "exec"), module.__dict__)
    assert Path(module.__file__).resolve() == path
    path_insert.assert_called_once_with(0, "/opt/hermes-agent")
    return module, provider, sleep


def response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


@pytest.mark.parametrize("name", SCRIPTS)
def test_cold_import_without_environment_never_constructs_client(name):
    module, provider, sleep = load_script(name)
    assert module.__name__ != "__main__"
    assert provider.clients == []
    provider.request.assert_not_called()
    sleep.assert_not_called()


@pytest.mark.parametrize("name", SCRIPTS)
def test_cold_import_does_not_read_environment(name):
    environment = MagicMock()
    environment.get.side_effect = AssertionError("Import-time environment read")
    environment.__getitem__.side_effect = AssertionError("Import-time environment read")
    _, provider, _ = load_script(name, environment)
    assert provider.clients == []
    environment.get.assert_not_called()
    environment.__getitem__.assert_not_called()


ROUTES = (
    ("A", [], "frontend"),
    ("A", ["unknown"], "frontend"),
    ("A", ["qa"], "qa"),
    ("B", ["unknown", "backend"], "backend"),
    ("B", [], "(无匹配 → coordinator/PM 接手)"),
    ("B", ["unknown"], "(无匹配 → coordinator/PM 接手)"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", DEMOS)
@pytest.mark.parametrize("mode,members,route", ROUTES)
async def test_demo_requests_resolve_each_environment_and_preserve_routing(
    name, mode, members, route
):
    env = {"DASHSCOPE_BASE_URL": "https://import.invalid/v1", "DASHSCOPE_API_KEY": "synthetic-import"}
    module, provider, sleep = load_script(name, env)
    provider.request.side_effect = [
        response(json.dumps({"members": members, "reason": "synthetic decision"})),
        response("synthetic reply"),
    ] * 2
    configurations = [
        {"DASHSCOPE_BASE_URL": "https://first.invalid/v1", "DASHSCOPE_API_KEY": "synthetic-first"},
        {"DASHSCOPE_API_KEY": "synthetic-second"},
    ]
    for index, current in enumerate(configurations):
        env.clear()
        env.update(current)
        result = await getattr(module, f"run_{mode}")("synthetic user message")
        assert result == {"routed_to": route, "reason": "synthetic decision", "final_reply": "synthetic reply"}
        base_url = current.get("DASHSCOPE_BASE_URL", DEFAULT_URL)
        routing_messages = [
            {"role": "system", "content": getattr(module, f"build_system_{mode}")()},
            {"role": "user", "content": "【用户消息】synthetic user message"},
        ]
        reply_messages = provider.request.call_args_list[index * 2 + 1].kwargs["messages"]
        assert reply_messages[1] == {"role": "user", "content": "synthetic user message"}
        if route in module.VALID:
            assert reply_messages[0] == {
                "role": "system",
                "content": f"你是 {route}，职责：{dict(module.MEMBERS)[route]}\n请直接回复用户的消息。",
            }
        else:
            assert reply_messages[0] == {
                "role": "system",
                "content": (
                    "你是这个项目的 PM/leader，团队里有 frontend/backend/qa 三个专业角色。\n"
                    "这条消息不属于任何专业角色的职责范畴（已经过路由判断确认），"
                    "现在轮到你处理：你有权直接拍板、给出决策意见，或者反问用户澄清，"
                    "或者决定接下来该由谁配合执行。不要说'我不知道该找谁'，"
                    "你就是那个该做决定的人。"
                ),
            }
        common = {"model": "qwen3.7-max", "timeout": 60 if name == "coordinator_demo2" else 30}
        if name == "coordinator_demo":
            common.update(provider="alibaba", base_url=base_url, api_key=current["DASHSCOPE_API_KEY"])
        expected = [
            dict(common, messages=routing_messages, temperature=0.0, max_tokens=128,
                 extra_body={"response_format": {"type": "json_object"}}),
            dict(common, messages=reply_messages, temperature=0.3, max_tokens=300),
        ]
        assert [call.kwargs for call in provider.request.call_args_list[index * 2:index * 2 + 2]] == expected
        if name == "coordinator_demo2":
            for client in provider.clients[index * 2:index * 2 + 2]:
                assert client.settings == {"base_url": base_url, "api_key": current["DASHSCOPE_API_KEY"]}
                assert client.events == ["enter", ("close", None)]
                assert client.chat.completions.create.await_count == 1
    assert provider.request.await_count == 4
    assert len(provider.clients) == (4 if name == "coordinator_demo2" else 0)
    sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", DEMOS)
async def test_retry_exhaustion_preserves_exception_traceback_and_sleep_order(name):
    module, provider, sleep = load_script(name, {"DASHSCOPE_API_KEY": "synthetic-key"})
    errors = [RuntimeError(f"synthetic failure {index}") for index in range(3)]
    events = []

    async def fail(**kwargs):
        index = provider.request.await_count - 1
        events.append(("attempt", index))
        raise errors[index]

    async def record_sleep(delay):
        events.append(("sleep", delay))

    provider.request.side_effect = fail
    sleep.side_effect = record_sleep
    with pytest.raises(RuntimeError) as raised:
        if name == "coordinator_demo":
            await module._call_with_retry(messages=[])
        else:
            await module._call([], temperature=0.0, max_tokens=128)
    assert raised.value is errors[-1]
    assert provider.request.await_count == 3
    expected_events = [("attempt", 0), ("sleep", 2), ("attempt", 1), ("sleep", 2), ("attempt", 2)]
    if name == "coordinator_demo":
        expected_events.append(("sleep", 2))
    assert events == expected_events
    frames = []
    traceback = raised.value.__traceback__
    while traceback is not None:
        frames.append(traceback.tb_frame.f_code.co_name)
        traceback = traceback.tb_next
    assert frames.count("_call_with_retry" if name == "coordinator_demo" else "_call") == 1
    if name == "coordinator_demo2":
        assert len(provider.clients) == 1
        assert provider.clients[0].events == ["enter", ("close", errors[-1])]
        assert provider.clients[0].chat.completions.create.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("name", DEMOS)
@pytest.mark.parametrize("failures", [0, 1, 2])
async def test_retry_success_preserves_request_and_closes_client(name, failures):
    module, provider, sleep = load_script(name, {"DASHSCOPE_API_KEY": "synthetic-key"})
    expected_response = response("synthetic success")
    provider.request.side_effect = [RuntimeError("synthetic retry")] * failures + [expected_response]
    kwargs = {"messages": [{"role": "user", "content": "synthetic"}], "temperature": 0.3, "max_tokens": 300}
    if name == "coordinator_demo":
        result = await module._call_with_retry(**kwargs)
        expected = kwargs
    else:
        result = await module._call(**kwargs)
        expected = dict(kwargs, model="qwen3.7-max", timeout=60)
    assert result is expected_response
    assert provider.request.await_count == failures + 1
    assert [call.kwargs for call in provider.request.call_args_list] == [expected] * (failures + 1)
    assert [call.args for call in sleep.await_args_list] == [(2,)] * failures
    if name == "coordinator_demo2":
        assert len(provider.clients) == 1
        assert provider.clients[0].events == ["enter", ("close", None)]


@pytest.mark.asyncio
async def test_probe_requests_resolve_current_environment_and_preserve_contract():
    env = {"DASHSCOPE_BASE_URL": "https://import.invalid/v1", "DASHSCOPE_API_KEY": "synthetic-import"}
    module, provider, sleep = load_script("first_hop_probe", env)
    provider.request.return_value = response("synthetic result")
    for current in [
        {"DASHSCOPE_BASE_URL": "https://first.invalid/v1", "DASHSCOPE_API_KEY": "synthetic-first"},
        {"DASHSCOPE_API_KEY": "synthetic-second"},
        {},
    ]:
        env.clear()
        env.update(current)
        assert await module._one_call("synthetic user message") == (True, "synthetic result", "")
        assert provider.request.call_args.kwargs == {
            "provider": "alibaba", "model": "qwen3.7-max",
            "base_url": current.get("DASHSCOPE_BASE_URL", DEFAULT_URL),
            "api_key": current.get("DASHSCOPE_API_KEY", ""),
            "messages": module.build_messages("synthetic user message"),
            "temperature": 0.0, "max_tokens": 200, "timeout": 30,
            "extra_body": {"response_format": {"type": "json_object"}},
        }
    assert provider.request.await_count == 3
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_probe_existing_retry_error_envelope_is_unchanged():
    module, provider, sleep = load_script("first_hop_probe")
    provider.request.side_effect = [RuntimeError("synthetic first"), RuntimeError("synthetic final")]
    assert await module._one_call("synthetic") == (False, "", "RuntimeError: synthetic final")
    assert provider.request.await_count == 2
    assert [call.args for call in sleep.await_args_list] == [(0.8,), (0.8,)]


@pytest.mark.parametrize("raw", ["", "not JSON", "{malformed}"])
def test_probe_expected_json_failures_fall_back(raw):
    module, _, _ = load_script("first_hop_probe")
    assert module.parse(raw) == {}


def test_probe_deep_json_recursion_falls_back():
    module, _, _ = load_script("first_hop_probe")
    raw = '{"x": ' + '[' * 2000 + '0' + ']' * 2000 + '}'
    # Python 3.14's C scanner is iterative. Exercise the stdlib's recursive
    # scanner so this boundary remains reproducible across interpreter versions.
    decoder = json.JSONDecoder()
    decoder.scan_once = json.scanner.py_make_scanner(decoder)
    module.json.loads = decoder.decode
    previous = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(500)
        with pytest.raises(RecursionError):
            decoder.decode(raw)
        assert module.parse(raw) == {}
    finally:
        sys.setrecursionlimit(previous)


def test_probe_valid_json_is_returned_without_changing_routing():
    module, _, _ = load_script("first_hop_probe")
    decision = {"members": ["finance", "unknown"], "reason": "synthetic"}
    assert module.parse("prefix " + json.dumps(decision) + " suffix") == decision


def test_probe_unexpected_decoder_defect_propagates():
    module, _, _ = load_script("first_hop_probe")
    defect = RuntimeError("synthetic decoder defect")
    module.json.loads = Mock(side_effect=defect)
    with pytest.raises(RuntimeError) as raised:
        module.parse('{"members": []}')
    assert raised.value is defect


def test_probe_match_extraction_defect_is_not_json_fallback():
    module, _, _ = load_script("first_hop_probe")
    defect = ValueError("synthetic match defect")
    module.re = SimpleNamespace(
        DOTALL=re.DOTALL,
        search=Mock(return_value=SimpleNamespace(group=Mock(side_effect=defect))),
    )
    with pytest.raises(ValueError) as raised:
        module.parse('{"members": []}')
    assert raised.value is defect
