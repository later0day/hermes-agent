"""Offline profile isolation at the in-process room's thread and async edges."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.runtime_scope import bind_profile_scope
from agent.secret_scope import current_secret_scope, current_secret_scope_home
from gateway import agent_room_inprocess_runner as inprocess
from hermes_constants import get_hermes_home
from hermes_scope import current_scope
from terminal_backends import terminal_scope


def _snapshot():
    policy = terminal_scope.get_terminal_scope()
    return {
        "home": str(get_hermes_home()),
        "scope": current_scope(),
        "secret_home": current_secret_scope_home(),
        "secret": (current_secret_scope() or {}).get("PROFILE_KEY"),
        "terminal": policy if isinstance(policy, terminal_scope.TerminalPolicyRefusal)
        else dict(policy) if policy is not None else None,
    }


def _environment_snapshot(
    text_environ=os.environ,
    bytes_environ=os.environb if os.supports_bytes_environ else None,
):
    environ = text_environ if bytes_environ is None else bytes_environ
    return tuple(sorted(environ.items()))


@pytest.mark.parametrize("bytes_available", [False, True])
def test_environment_snapshot_preserves_sorted_text_or_raw_bytes(bytes_available):
    text_environ = {"Z": "text value", "A": "unicode-\u2603"}
    bytes_environ = {b"Z": b"\xff\xfe", b"A": b"raw\x80"} if bytes_available else None
    expected = ((b"A", b"raw\x80"), (b"Z", b"\xff\xfe")) if bytes_available else (
        ("A", "unicode-\u2603"), ("Z", "text value"),
    )
    snapshot = _environment_snapshot(text_environ, bytes_environ)
    assert snapshot == expected
    text_environ["A"] = "changed"
    if bytes_environ is not None:
        bytes_environ[b"A"] = b"changed"
    assert snapshot == expected


def test_environment_snapshot_uses_the_native_environment_interface():
    native_environ = os.environb if os.supports_bytes_environ else os.environ
    assert _environment_snapshot() == tuple(sorted(native_environ.items()))


async def _wait_for_firsthop_gate(task, entered, release, caller_snapshot):
    waiting = asyncio.create_task(entered.wait())
    gate_completed = False
    try:
        done, _ = await asyncio.wait((task, waiting), timeout=10, return_when=asyncio.FIRST_COMPLETED)
        assert done, "first-hop provider gate stalled"
        if task.done():
            await task
        assert entered.is_set(), "first-hop provider gate was not entered"
        assert _snapshot() == caller_snapshot, "observer scope must not leak into the waiting caller"
        gate_completed = True
    finally:
        release.set()
        waiting.cancel()
        cleanup = [waiting]
        if not gate_completed:
            if not task.done():
                task.cancel()
            cleanup.append(task)
        await asyncio.gather(*cleanup, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["stall", "wait-error", "caller-scope"])
async def test_firsthop_gate_failure_is_bounded_and_cleans_up_both_tasks(monkeypatch, failure):
    entered, release, started, finalized = (asyncio.Event() for _ in range(4))
    error = RuntimeError("offline gate wait failure")
    waits, gathers = [], []
    real_gather = asyncio.gather

    async def invoke():
        started.set()
        try:
            await release.wait()
        finally:
            finalized.set()

    task = asyncio.create_task(invoke())
    await started.wait()

    async def wait(tasks, **kwargs):
        waits.append((tasks, kwargs))
        if failure == "wait-error":
            raise error
        if failure == "caller-scope":
            entered.set()
            await tasks[1]
            return {tasks[1]}, {task}
        return set(), set(tasks)

    def gather(*tasks, **kwargs):
        gathers.append((tasks, kwargs))
        return real_gather(*tasks, **kwargs)

    monkeypatch.setattr(asyncio, "wait", wait)
    monkeypatch.setattr(asyncio, "gather", gather)
    expected_error = RuntimeError if failure == "wait-error" else AssertionError
    message = {
        "stall": "first-hop provider gate stalled",
        "wait-error": "offline gate wait failure",
        "caller-scope": "observer scope must not leak",
    }[failure]
    try:
        with pytest.raises(expected_error, match=message) as caught:
            await _wait_for_firsthop_gate(task, entered, release, {})
        if failure == "wait-error":
            assert caught.value is error
        assert len(waits) == 1
        tasks, kwargs = waits[0]
        assert kwargs == {"timeout": 10, "return_when": asyncio.FIRST_COMPLETED}
        assert release.is_set()
        assert task.cancelled() and finalized.is_set()
        assert all(pending.done() for pending in tasks)
        if failure == "caller-scope":
            assert tasks[1].result() is True
        else:
            assert tasks[1].cancelled()
        assert set(tasks) <= {pending for cleanup, _ in gathers for pending in cleanup}
        assert all(options == {"return_exceptions": True} for _, options in gathers)
    finally:
        release.set()
        task.cancel()
        cleanup = [task, *(waits[0][0][1:] if waits else ())]
        for pending in cleanup:
            pending.cancel()
        await real_gather(*cleanup, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "early-result", "early-error"])
async def test_firsthop_gate_preserves_invocation_result_and_error_identity(monkeypatch, outcome):
    entered, release, started = (asyncio.Event() for _ in range(3))
    result = object()
    error = RuntimeError("offline invocation failure")
    waits = []
    real_wait = asyncio.wait

    async def invoke():
        started.set()
        if outcome == "early-error":
            raise error
        if outcome == "success":
            entered.set()
            await release.wait()
        return result

    task = asyncio.create_task(invoke())
    await started.wait()

    async def wait(tasks, **kwargs):
        waits.append((tasks, kwargs))
        return await real_wait(tasks, **kwargs)

    monkeypatch.setattr(asyncio, "wait", wait)
    try:
        if outcome == "early-error":
            with pytest.raises(RuntimeError) as caught:
                await _wait_for_firsthop_gate(task, entered, release, _snapshot())
            assert caught.value is error
        elif outcome == "early-result":
            with pytest.raises(AssertionError, match="first-hop provider gate was not entered"):
                await _wait_for_firsthop_gate(task, entered, release, _snapshot())
            assert task.result() is result
        else:
            await _wait_for_firsthop_gate(task, entered, release, _snapshot())
            assert await task is result
        assert not task.cancelled()
        assert release.is_set()
        assert len(waits) == 1
        tasks, kwargs = waits[0]
        assert kwargs == {"timeout": 10, "return_when": asyncio.FIRST_COMPLETED}
        assert all(pending.done() for pending in tasks)
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    return _seed_profiles(tmp_path, monkeypatch)


def _seed_profiles(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir(exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(launch))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: launch))
    monkeypatch.setenv("TERMINAL_CWD", "ambient-cwd")
    monkeypatch.setenv("TERMINAL_ENV", "ambient-backend")
    monkeypatch.setenv("TERMINAL_SSH_HOST", "ambient-host")
    homes = {}
    for name, backend in (("a", "docker"), ("b", "ssh"), ("caller", "local")):
        home = tmp_path / name
        home.mkdir()
        (home / ".env").write_text(
            f"PROFILE_KEY=key-{name}\nTERMINAL_CUSTOM=custom-{name}\n", encoding="utf-8",
        )
        (home / "config.yaml").write_text(
            f"model:\n  default: model-{name}\n  provider: openai\n"
            f"terminal:\n  backend: {backend}\n  cwd: configured-{name}\n"
            f"  ssh_host: host-{name}\n  docker_image: image-{name}\n",
            encoding="utf-8",
        )
        homes[name] = home
    monkeypatch.setattr(inprocess, "_profile_home", lambda profile: homes[profile])
    return homes


def _run(profile="a", toolsets=None):
    return inprocess._run_agent_blocking(
        profile=profile, message="question", system_message="system",
        context_prompt="context", history=[{"role": "user", "content": "prior"}],
        session_id=f"session-{profile}", toolsets=toolsets,
    )


class _Agent:
    def __init__(self, kwargs, observations, *, barrier=None, failure=None):
        self.kwargs = kwargs
        self.observations = observations
        self.barrier = barrier
        self.failure = failure
        self.tools = [{"function": {"name": "allowed"}}, {"function": {"name": "extra"}}]
        self.valid_tool_names = {"allowed", "extra"}
        self.enabled_toolsets = ["default"]
        self.toolsets = ["default"]

    def run_conversation(self, message, **kwargs):
        if self.barrier is not None:
            self.barrier.wait(timeout=10)
        self.observations.append(("run", _snapshot()))
        self.run_environment = dict(os.environ)
        self.conversation = (message, kwargs)
        if self.failure is not None and self.failure[0] == "run":
            raise self.failure[1]
        return {"final_response": "offline reply", "raw": {"keep": True}}

    def close(self):
        self.observations.append(("close", _snapshot()))
        if self.failure is not None and self.failure[0] == "close":
            raise self.failure[1]


@pytest.fixture
def agent_factory(monkeypatch):
    from gateway import agent_room_runner_adapter
    from hermes_cli import config, runtime_provider

    observations = []
    agents = []
    options = {}
    real_load_config = config.load_config

    def load_config(*args, **kwargs):
        observations.append(("config", _snapshot()))
        if options.get("failure", (None,))[0] == "setup":
            raise options["failure"][1]
        return real_load_config(*args, **kwargs)

    def provider(**kwargs):
        observations.append(("provider", _snapshot()))
        return {"provider": "openai", "api_key": "offline-fixture", "api_mode": "chat_completions"}

    def build(**kwargs):
        observations.append(("build", _snapshot()))
        agent = _Agent(kwargs, observations, **options)
        agents.append(agent)
        return agent

    monkeypatch.setattr(config, "load_config", load_config)
    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider", provider)
    monkeypatch.setattr(agent_room_runner_adapter, "build_agent", build)
    return SimpleNamespace(observations=observations, agents=agents, options=options)


def _expect_profile(snapshot, home, backend, *, workspace=True):
    assert snapshot["home"] == str(home)
    assert snapshot["scope"].agent == str(home)
    assert snapshot["secret_home"] == str(home)
    assert snapshot["secret"] == f"key-{home.name}"
    policy = snapshot["terminal"]
    assert policy["TERMINAL_ENV"] == backend
    assert policy["TERMINAL_CWD"] == (str(home / "workspace") if workspace else f"configured-{home.name}")
    assert policy["TERMINAL_SSH_HOST"] == f"host-{home.name}"
    assert policy["TERMINAL_DOCKER_IMAGE"] == f"image-{home.name}"
    assert policy["TERMINAL_CUSTOM"] == f"custom-{home.name}"
    expected = terminal_scope.build_profile_terminal_scope(home)
    if workspace:
        expected["TERMINAL_CWD"] = str(home / "workspace")
    assert policy == expected, "only TERMINAL_CWD may change in the complete profile policy"


@pytest.mark.asyncio
async def test_concurrent_executor_workers_bind_whole_profiles_without_mutating_environment(profiles, agent_factory):
    agent_factory.options["barrier"] = threading.Barrier(2)
    before_env = dict(os.environ)
    loop = asyncio.get_running_loop()

    def worker(name):
        before = _snapshot()
        result = _run(name)
        return before, _snapshot(), result

    with bind_profile_scope(profiles["caller"]):
        caller = _snapshot()
        results = await asyncio.gather(
            loop.run_in_executor(None, worker, "a"),
            loop.run_in_executor(None, worker, "b"),
        )
        assert _snapshot() == caller
    for before, after, result in results:
        assert before["scope"] is None, "run_in_executor does not inherit the caller's scope"
        assert after == before
        assert result == {"final_response": "offline reply", "raw": {"keep": True}}
    for stage, snapshot in agent_factory.observations:
        name = Path(snapshot["home"]).name
        _expect_profile(snapshot, profiles[name], {"a": "docker", "b": "ssh"}[name])
    assert {stage for stage, _ in agent_factory.observations} == {"config", "provider", "build", "run", "close"}
    for agent in agent_factory.agents:
        assert agent.run_environment == before_env
    assert dict(os.environ) == before_env


@pytest.mark.parametrize("failure_stage", [None, "setup", "run", "close"])
def test_worker_restores_callers_scope_and_preserves_failure_contract(profiles, agent_factory, failure_stage):
    error = RuntimeError(f"offline {failure_stage} failure")
    if failure_stage is not None:
        agent_factory.options["failure"] = (failure_stage, error)
    before_env = dict(os.environ)
    with bind_profile_scope(profiles["caller"]):
        before = _snapshot()
        if failure_stage in {"setup", "run"}:
            with pytest.raises(RuntimeError) as caught:
                _run()
            assert caught.value is error
        else:
            assert _run() == {"final_response": "offline reply", "raw": {"keep": True}}
        assert _snapshot() == before
    assert dict(os.environ) == before_env
    for _, snapshot in agent_factory.observations:
        _expect_profile(snapshot, profiles["a"], "docker")
    stages = [stage for stage, _ in agent_factory.observations]
    assert stages == (["config"] if failure_stage == "setup" else ["config", "provider", "build", "run", "close"])


def test_workspace_creation_failure_restores_scope_and_never_constructs_an_agent(profiles, agent_factory):
    (profiles["a"] / "workspace").write_text("not a directory", encoding="utf-8")
    before_env = dict(os.environ)
    with bind_profile_scope(profiles["caller"]):
        before = _snapshot()
        with pytest.raises(FileExistsError):
            _run()
        assert _snapshot() == before
    assert agent_factory.observations == []
    assert dict(os.environ) == before_env


def test_refusal_policy_keeps_identity_and_refuses_terminal_execution(profiles, agent_factory, monkeypatch):
    refusal = terminal_scope.TerminalPolicyRefusal("offline policy unavailable")
    real_prepare = terminal_scope.prepare_profile_terminal_scope
    monkeypatch.setattr(
        terminal_scope, "prepare_profile_terminal_scope",
        lambda home, **kwargs: refusal if Path(home) == profiles["a"] else real_prepare(home, **kwargs),
    )
    real_run = _Agent.run_conversation

    def run(agent, *args, **kwargs):
        real_run(agent, *args, **kwargs)
        terminal_scope.terminal_env("TERMINAL_CWD")

    monkeypatch.setattr(_Agent, "run_conversation", run)
    with bind_profile_scope(profiles["caller"]):
        before = _snapshot()
        with pytest.raises(terminal_scope.TerminalPolicyUnavailable, match="offline policy unavailable"):
            _run()
        assert _snapshot() == before
    assert [stage for stage, _ in agent_factory.observations][-2:] == ["run", "close"]
    for _, snapshot in agent_factory.observations:
        assert snapshot["terminal"] is refusal
        assert type(snapshot["terminal"]) is terminal_scope.TerminalPolicyRefusal
        assert snapshot["secret_home"] == str(profiles["a"])
    assert refusal == {}


@pytest.mark.parametrize("toolsets,expected", [(None, {"allowed", "extra"}), (["fixture"], {"allowed"}), ([], set())])
def test_worker_preserves_toolset_tristate_and_scopes_raw_lockdown(profiles, agent_factory, monkeypatch, toolsets, expected):
    from tools import schemas
    from tools import toolsets as toolset_module

    lockdown_scopes = []

    def definitions(**kwargs):
        lockdown_scopes.append(_snapshot())
        assert kwargs["skip_tool_search_assembly"] is True
        return [{"function": {"name": "allowed"}}, {"function": {"name": "extra"}}]

    monkeypatch.setattr(schemas, "get_tool_definitions", definitions)
    monkeypatch.setattr(toolset_module, "resolve_toolset", lambda name: {"allowed"})
    before = _snapshot()
    assert _run(toolsets=toolsets)["final_response"] == "offline reply"
    assert _snapshot() == before
    agent = agent_factory.agents[0]
    assert agent.valid_tool_names == expected
    assert {tool["function"]["name"] for tool in agent.tools} == expected
    if toolsets is None:
        assert "enabled_toolsets" not in agent.kwargs
        assert agent.enabled_toolsets == ["default"]
        assert lockdown_scopes == []
    else:
        assert agent.kwargs["enabled_toolsets"] == toolsets
        agent.tools.append({"function": {"name": "extra"}})
        assert {tool["function"]["name"] for tool in agent.tools} == expected
        if toolsets:
            assert len(lockdown_scopes) == 1
            _expect_profile(lockdown_scopes[0], profiles["a"], "docker")
        else:
            assert agent.enabled_toolsets == agent.toolsets == []
    assert agent.kwargs["model"] == "model-a"
    assert agent.conversation == (
        "question", {"system_message": "context\n\nsystem", "conversation_history": [{"role": "user", "content": "prior"}]},
    )


@pytest.mark.asyncio
async def test_router_requires_running_loop_not_ambient_event_loop(monkeypatch):
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: pytest.fail("router requires the running loop"))
    runner = inprocess.InProcessRoomRunner(store=object(), msgs_store=object())
    router = runner._make_router(SimpleNamespace())
    assert router._first_hop_runner is not None
    assert router._observer_runner is None and router._synthesis_runner is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", [None, "prepare", "config", "provider", "classifier"])
async def test_firsthop_prepares_off_loop_and_binds_observer_across_await(profiles, monkeypatch, failure_stage):
    await _exercise_firsthop(profiles, monkeypatch, failure_stage)


async def _exercise_firsthop(profiles, monkeypatch, failure_stage):
    from agent import auxiliary_client
    from gateway import agent_room_firsthop
    from hermes_cli import env_loader, profiles as profile_module

    room = SimpleNamespace(
        room_id="offline-room", observer_profile="a", members=("b",),
        resolve_default_member=lambda: "b",
    )
    runner = inprocess.InProcessRoomRunner(store=object(), msgs_store=object())
    monkeypatch.setattr(runner, "_persist_firsthop_route", lambda *args: None)
    monkeypatch.setattr(inprocess, "_read_member_desc", lambda name: "offline member")
    real_model = profile_module._read_config_model
    real_hydrate = env_loader.hydrate_profile_secret_sources
    real_classify = agent_room_firsthop.classify_first_hop
    real_prepare = terminal_scope.prepare_profile_terminal_scope
    real_to_thread = asyncio.to_thread
    observations = []
    hydration_threads = []
    preparation_threads = []
    workers = []
    entered, release = asyncio.Event(), asyncio.Event()
    error = RuntimeError(f"offline {failure_stage} failure")
    before_env = _environment_snapshot()

    async def to_thread(function, *args, **kwargs):
        def worker():
            before = _snapshot()
            try:
                return function(*args, **kwargs)
            finally:
                assert _snapshot() == before, "preparation must restore the worker's whole scope"
                workers.append(threading.get_ident())
        return await real_to_thread(worker)

    def prepare(home, **kwargs):
        preparation_threads.append((Path(home), threading.get_ident()))
        if Path(home) == profiles["a"] and failure_stage == "prepare":
            raise error
        return real_prepare(home, **kwargs)

    def hydrate(home):
        hydration_threads.append((Path(home), threading.get_ident()))
        return real_hydrate(home)

    def model(home):
        observations.append(("model", _snapshot()))
        if failure_stage == "config":
            raise error
        return real_model(home)

    async def classify(**kwargs):
        observations.append(("classifier", _snapshot()))
        if failure_stage == "classifier":
            raise error
        return await real_classify(**kwargs)

    async def provider(**kwargs):
        observations.append(("provider-before", _snapshot()))
        assert (kwargs["model"], kwargs["provider"]) == ((None, None) if failure_stage == "config" else ("model-a", "openai"))
        entered.set()
        await release.wait()
        observations.append(("provider-after", _snapshot()))
        if failure_stage == "provider":
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"members":["b"],"reason":"offline"}'))])

    monkeypatch.setattr(env_loader, "hydrate_profile_secret_sources", hydrate)
    monkeypatch.setattr(terminal_scope, "prepare_profile_terminal_scope", prepare)
    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    monkeypatch.setattr(profile_module, "_read_config_model", model)
    monkeypatch.setattr(agent_room_firsthop, "classify_first_hop", classify)
    monkeypatch.setattr(auxiliary_client, "async_call_llm", provider)
    with bind_profile_scope(profiles["caller"]):
        hydration_threads.clear()
        preparation_threads.clear()
        before = _snapshot()
        router = runner._make_router(room)
        assert router._observer_runner is None and router._synthesis_runner is None

        async def invoke():
            try:
                return await router._first_hop_runner("question", room)
            finally:
                assert _snapshot() == before

        task = asyncio.create_task(invoke())
        if failure_stage in {"prepare", "classifier"}:
            with pytest.raises(RuntimeError) as caught:
                await task
            assert caught.value is error
        else:
            await _wait_for_firsthop_gate(task, entered, release, before)
            result = await task
            assert result.members == ["b"]
            assert result.matched is (failure_stage != "provider")
        assert _snapshot() == before
    assert _environment_snapshot() == before_env
    assert hydration_threads and preparation_threads
    assert all(home == profiles["a"] and tid != threading.get_ident()
               for home, tid in hydration_threads + preparation_threads)
    assert workers and all(tid != threading.get_ident() for tid in workers)
    if failure_stage == "prepare":
        assert observations == []
        return
    for _, snapshot in observations:
        _expect_profile(snapshot, profiles["a"], "docker", workspace=False)
    assert [stage for stage, _ in observations] == (
        ["model", "classifier"] if failure_stage == "classifier"
        else ["model", "classifier", "provider-before", "provider-after"]
    )


@pytest.mark.parametrize("failure_stage", ["success", "prepare", "provider", "classifier"])
def test_cold_firsthop_never_imports_bootstrap_or_mutates_environment(tmp_path, failure_stage):
    code = """
import asyncio
import os
import sys
from pathlib import Path

forbidden = []
def audit(event, args):
    if ((event == "import" and args[0] == "gateway.run")
            or event in {"socket.getaddrinfo", "socket.connect", "socket.sendto", "subprocess.Popen"}):
        forbidden.append(event)
        raise AssertionError(f"cold first-hop forbidden operation: {event} {args[0]}")
sys.addaudithook(audit)
before_env = tuple(sorted((os.environb if os.supports_bytes_environ else os.environ).items()))
sys.path.insert(0, sys.argv[1])
from pytest import MonkeyPatch
from tests.gateway.test_agent_room_inprocess_profile_scope import _exercise_firsthop, _seed_profiles
assert "gateway.run" not in sys.modules
with MonkeyPatch.context() as patch:
    homes = _seed_profiles(Path(os.environ["HOME"]), patch)
    stage = None if sys.argv[2] == "success" else sys.argv[2]
    asyncio.run(_exercise_firsthop(homes, patch, stage))
assert "gateway.run" not in sys.modules
assert not forbidden, forbidden
assert tuple(sorted((os.environb if os.supports_bytes_environ else os.environ).items())) == before_env
print("cold first-hop verified")
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(Path(inprocess.__file__).resolve().parents[1]), failure_stage],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path), "HERMES_HOME": str(tmp_path / "launch"),
            "HERMES_DISABLE_LAZY_INSTALLS": "1", "PATH": os.defpath,
            "LANG": "C.UTF-8", "TZ": "UTC",
        },
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "cold first-hop verified" in result.stdout
