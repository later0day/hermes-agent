"""skill_view delivery through the real executor: whole skills, and the repeat-view stub.

A skill_view result is exempt from the per-result and per-turn spill budgets, so even a skill over
both reaches the model whole (as ``hermes -s`` preloads it). The repeat-view stub ("unchanged, refer to
the earlier skill_view result") is only correct because the model really holds that earlier result.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tools.skills_tool_dedup import dedup_skill_view, reset_skill_view_dedup
from tools.results import PERSISTED_OUTPUT_TAG

TASK = "skill-spill-task"
STUB_MARKER = '"content_returned": false'


def _write_skill(home, name: str, chars: int) -> None:
    skill_dir = home / "skills" / name
    skill_dir.mkdir(parents=True)
    head = f"---\nname: {name}\ndescription: Spill probe.\n---\n# {name}\n\n"
    line = f"Step for {name}: follow the procedure exactly.\n"
    (skill_dir / "SKILL.md").write_text(head + line * ((chars - len(head)) // len(line)), encoding="utf-8")


def _views(prefix: str, *names: str) -> list:
    return [SimpleNamespace(id=f"{prefix}_{name}", type="function",
                            function=SimpleNamespace(name="skill_view", arguments=json.dumps({"name": name})))
            for name in names]


def _response(tool_calls=None, reasoning_content=None):
    message = SimpleNamespace(content=None if tool_calls else "done", reasoning_content=reasoning_content, reasoning=None,
                              tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message,
                                                    finish_reason="tool_calls" if tool_calls else "stop")],
                           model="test/model", usage=None)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    reset_skill_view_dedup()
    yield home
    reset_skill_view_dedup()


def _run(home, monkeypatch, *batches, dedup_reset_before: tuple[int, ...] = (), reasoning_batches: tuple[int, ...] = ()) -> dict:
    """Run one turn whose model calls each batch of skill_view calls in turn; tool rows by call id.
    ``dedup_reset_before`` lists model calls (0-based) before which the dedup bucket is reset, as a
    mid-turn compaction does (the guardrail's per-turn counts survive it)."""
    tool_defs = [{"type": "function", "function": {
        "name": "skill_view", "description": "skill_view",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}]
    monkeypatch.setattr("tools.schemas.get_tool_definitions", lambda *a, **kw: tool_defs)
    monkeypatch.setattr("tools.schemas.check_toolset_requirements", lambda *a, **kw: {})
    with patch("agent.process_bootstrap.OpenAI"):
        from run_agent import AIAgent
        agent = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1", quiet_mode=True,
                        skip_context_files=True, skip_memory=True, max_iterations=len(batches) + 2)
    agent.client = MagicMock()
    responses = iter([*(_response(b, reasoning_content="process the existing result" if i in reasoning_batches else None)
                        for i, b in enumerate(batches)), _response()])
    model_calls = iter(range(len(batches) + 1))

    def respond(*_args, **_kwargs):
        if next(model_calls) in dedup_reset_before:
            reset_skill_view_dedup(TASK)
        return next(responses)

    agent.client.chat.completions.create.side_effect = respond
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent._disable_streaming = True
    agent.tool_delay = 0
    agent.save_trajectories = False
    agent.compression_enabled = False  # no compaction or prune: either would release the dedup on its own
    agent.context_compressor.context_length = 1_000_000  # the 200K+ budget: 100K per result, 200K per turn
    with (
        patch.object(agent, "_persist_session"),
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
    ):
        result = agent.run_conversation("load the skills", task_id=TASK)
    assert result["completed"] is True, result.get("error") or result
    return {m["tool_call_id"]: m["content"] for m in result["messages"] if m.get("role") == "tool"}


def _step_lines(name: str, chars: int) -> int:
    head = f"---\nname: {name}\ndescription: Spill probe.\n---\n# {name}\n\n"
    return (chars - len(head)) // len(f"Step for {name}: follow the procedure exactly.\n")


def _whole(row: str, name: str, chars: int) -> bool:
    return PERSISTED_OUTPUT_TAG not in row and row.count(f"Step for {name}:") == _step_lines(name, chars)


def test_a_skill_over_the_result_budget_loads_whole_and_repeat_views_dedup(home, monkeypatch):
    # A skill is the rulebook the model acts on: it loads whole like `hermes -s`, never as a
    # 1,500-char spill preview that reads as "I have the skill" with the rules missing.
    _write_skill(home, "big-skill", 150_000)
    _write_skill(home, "separator", 300)

    rows = _run(home, monkeypatch, _views("first", "big-skill", "separator"),
                _views("again", "big-skill", "separator"), _views("third", "big-skill"))

    assert _whole(rows["first_big-skill"], "big-skill", 150_000)
    for view in ("again_big-skill", "third_big-skill"):
        assert STUB_MARKER in rows[view]


def test_a_batch_of_skills_over_the_turn_budget_loads_every_skill_whole(home, monkeypatch):
    sizes = (("skill-a", 70_000), ("skill-b", 70_000), ("skill-c", 80_000))
    for name, chars in sizes:
        _write_skill(home, name, chars)

    rows = _run(home, monkeypatch, _views("first", "skill-a", "skill-b", "skill-c"),
                _views("again", "skill-a", "skill-c"))

    for name, chars in sizes:
        assert _whole(rows[f"first_{name}"], name, chars)
    assert STUB_MARKER in rows["again_skill-a"] and STUB_MARKER in rows["again_skill-c"]


def test_view_delivered_whole_with_a_guardrail_warning_keeps_its_entry(home, monkeypatch):
    # The reset before the second model call stands in for a mid-turn compaction: the dedup bucket is
    # cleared, the guardrail still counts skill-a's earlier identical result, so the next full view of
    # skill-a reaches the model whole with a "[Tool loop warning ...]" suffix appended.
    for name in ("skill-a", "skill-b"):
        _write_skill(home, name, 2_000)

    rows = _run(home, monkeypatch, _views("first", "skill-a", "skill-b"), _views("again", "skill-a", "skill-b"),
                _views("third", "skill-a"), dedup_reset_before=(1,))

    assert "Step for skill-a" in rows["again_skill-a"] and "Tool loop warning" in rows["again_skill-a"]
    assert STUB_MARKER in rows["third_skill-a"]


def test_dedup_stub_row_does_not_release_the_entry_it_points_at(home, monkeypatch):
    # The stub is never the recorded result, so a release keyed on the stub's own call would drop the
    # entry and the third view would serve the whole skill again.
    _write_skill(home, "small-skill", 900)
    _write_skill(home, "separator", 300)

    rows = _run(home, monkeypatch, _views("first", "small-skill", "separator"),
                _views("again", "small-skill", "separator"), _views("third", "small-skill"))

    assert "Step for small-skill" in rows["first_small-skill"]
    for view in ("again_small-skill", "third_small-skill"):
        assert STUB_MARKER in rows[view] and "Step for small-skill" not in rows[view]


def test_adjacent_repeat_references_the_retained_skill_and_finalizes(home, monkeypatch):
    _write_skill(home, "small-skill", 900)
    _write_skill(home, "separator", 300)

    rows = _run(home, monkeypatch, _views("first", "small-skill"),
                _views("again", "small-skill"), _views("third", "separator"))

    assert "Step for small-skill" in rows["first_small-skill"]
    assert "first_small-skill" in rows["again_small-skill"]
    assert "identical_read_replay" in rows["again_small-skill"]
    assert "Step for small-skill" not in rows["again_small-skill"]
    assert "third_separator" not in rows


def test_reasoning_only_identical_read_after_replay_is_processed_without_empty_retry(home, monkeypatch, caplog):
    _write_skill(home, "small-skill", 900)

    with caplog.at_level(logging.WARNING):
        rows = _run(home, monkeypatch, _views("first", "small-skill"),
                    _views("again", "small-skill"), _views("third", "small-skill"),
                    reasoning_batches=(2,))

    assert "first_small-skill" in rows
    assert "identical_read_replay" in rows["again_small-skill"]
    assert "third_small-skill" in rows
    assert "identical_read_replay" in rows["third_small-skill"]
    assert "Empty response (reasoning but no visible content)" not in caplog.text


def test_reasoning_only_new_tool_after_replay_is_not_discarded(home, monkeypatch):
    _write_skill(home, "small-skill", 900)
    _write_skill(home, "separator", 300)

    rows = _run(home, monkeypatch, _views("first", "small-skill"),
                _views("again", "small-skill"), _views("third", "separator"),
                reasoning_batches=(2,))

    assert "identical_read_replay" in rows["again_small-skill"]
    assert "third_separator" in rows
    assert "Step for separator" in rows["third_separator"]


@contextlib.contextmanager
def _without_tool_executor():
    import agent

    saved_mod = sys.modules.pop("agent.tool_executor", None)
    had_attr = hasattr(agent, "tool_executor")
    saved_attr = getattr(agent, "tool_executor", None)
    if had_attr:
        del agent.tool_executor
    try:
        yield
    finally:
        if saved_mod is not None:
            sys.modules["agent.tool_executor"] = saved_mod
        else:
            sys.modules.pop("agent.tool_executor", None)
        if had_attr:
            agent.tool_executor = saved_attr
        elif hasattr(agent, "tool_executor"):
            del agent.tool_executor


def test_tool_executor_loads_and_runs_against_n1_skills_tool_dedup(home, monkeypatch):
    import tools

    legacy_dedup = ModuleType("tools.skills_tool_dedup")
    legacy_dedup.dedup_skill_view = dedup_skill_view
    legacy_dedup.reset_skill_view_dedup = reset_skill_view_dedup
    monkeypatch.setitem(sys.modules, "tools.skills_tool_dedup", legacy_dedup)
    monkeypatch.setattr(tools, "skills_tool_dedup", legacy_dedup, raising=False)

    _write_skill(home, "big-skill", 150_000)
    for name, chars in (("skill-a", 70_000), ("skill-b", 70_000), ("skill-c", 80_000)):
        _write_skill(home, name, chars)

    with _without_tool_executor():
        rows = _run(
            home,
            monkeypatch,
            _views("seq", "big-skill"),
            _views("par", "skill-a", "skill-b", "skill-c"),
        )

    assert _whole(rows["seq_big-skill"], "big-skill", 150_000)
    assert _whole(rows["par_skill-c"], "skill-c", 80_000)
    assert _whole(rows["par_skill-a"], "skill-a", 70_000)


def test_tool_executor_does_not_swallow_missing_skills_tool_dedup_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "tools.skills_tool_dedup", None)
    with _without_tool_executor(), pytest.raises(ModuleNotFoundError):
        importlib.import_module("agent.tool_executor")
