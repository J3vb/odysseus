"""The effort in projects: of the main chat, of threads and of the checker."""

import pytest

from src.project_threads import basis, models
from src.project_threads.runner import _DEEP_ANSWER_TOKENS, CLOUD_ANSWER_TOKENS, ask_model, thinking_of
from tests.test_project_own_settings import app, ask, call, main_of, said, tools_of  # noqa: F401
from tests.test_project_threads import repo, setup  # noqa: F401

LAPTOP = models.ModelTarget("http://192.168.1.20:8080/v1", "Qwen4-35B", {}, is_local=True)
CLAUDE = models.ModelTarget("https://api.anthropic.com", "claude-opus-5-6", {}, is_local=False)


@pytest.fixture(autouse=True)
def by_address(monkeypatch):
    from src import model_context
    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: None)


async def asked(target, thinking):
    found = {}

    async def stream(url, model, messages, **more):
        found.update(more)
        yield 'data: {"delta": "Hi"}\n\n'
        yield "data: [DONE]\n\n"

    async for _ in ask_model(stream, target, [{"role": "user", "content": "Hi"}], [], "x", thinking):
        pass
    return found["thinking_mode"], found.get("reasoning_effort")


@pytest.mark.asyncio
async def test_a_level_goes_to_the_model_and_an_unknown_one_does_not():
    assert await asked(LAPTOP, "on") == ("on", None)
    assert await asked(LAPTOP, "off") == ("off", None)
    assert await asked(LAPTOP, "xhigh") == ("on", "xhigh")
    assert await asked(LAPTOP, "max") == ("on", None)
    assert await asked(CLAUDE, "on") == (None, None)
    assert await asked(CLAUDE, "off") == (None, None)
    assert await asked(CLAUDE, "max") == (None, "max")


@pytest.mark.asyncio
async def test_a_thread_follows_the_project_until_it_has_its_own(setup):  # noqa: F811
    runner, project, _ = setup
    thread = runner.store.create_thread(project["id"], "Fix it")
    runner.store.update_project(project["id"], main_thinking="low", thread_thinking="xhigh")
    project = runner.store.get_project(project["id"])
    assert thinking_of(project, runner.store.main_chat(project["id"])) == "low"
    assert thinking_of(project, thread) == "xhigh"
    runner.store.mark_chat(thread["id"], thinking="off")
    assert thinking_of(project, runner.store.get_chat(thread["id"])) == "off"


@pytest.mark.asyncio
async def test_more_room_for_deep_thoughts_and_the_same_room_as_before_without(setup):  # noqa: F811
    runner, _, _ = setup
    runner._context_window = lambda target: 262_144
    for thinking in ("on", "off", "high"):
        assert (await runner._sizes(LAPTOP, basis.OLD, thinking))[1] == 8192
        assert (await runner._sizes(CLAUDE, basis.OLD, thinking))[1] == CLOUD_ANSWER_TOKENS
    assert (await runner._sizes(LAPTOP, basis.NEW, "xhigh"))[1] == _DEEP_ANSWER_TOKENS
    runner._context_window = lambda target: 32_768
    assert (await runner._sizes(LAPTOP, basis.OLD, "xhigh"))[1] == 8192


@pytest.mark.asyncio
async def test_the_checker_thinks_only_when_asked(setup):  # noqa: F811
    runner, project, _ = setup
    seen = []

    async def stream(url, model, messages, **more):
        seen.append((more["thinking_mode"], more.get("reasoning_effort"), more["max_tokens"]))
        yield 'data: {"delta": "Hi"}\n\n'

    runner._stream = stream
    chat = runner.store.main_chat(project["id"])
    for target, effort in ((LAPTOP, ""), (LAPTOP, "low"), (CLAUDE, ""), (CLAUDE, "high"), (CLAUDE, "max")):
        await runner.ask_once(project, chat, target, [{"role": "user", "content": "Check"}], "check", 4_000, effort)
    assert seen == [("off", None, 4_000), ("on", "low", CLOUD_ANSWER_TOKENS), (None, None, CLOUD_ANSWER_TOKENS),
                    (None, "high", CLOUD_ANSWER_TOKENS), (None, "max", _DEEP_ANSWER_TOKENS)]


@pytest.mark.asyncio
async def test_a_chat_can_choose_a_level_that_the_model_knows(app):  # noqa: F811
    runner, project, fake = app
    runner.store.update_project(project["id"], thread_endpoint_id="e1", thread_model="Qwen4-35B")
    main = main_of(runner, project)
    fake.script["main"] = [
        [call("change_setting", setting="thread thinking", value="Low")],
        [call("change_setting", setting="thread thinking", value="ultra")],
        [call("read_settings")], said("Done.")]
    await ask(runner, main)
    good, wrong, shown = tools_of(runner, main)
    assert runner.store.get_project(project["id"])["thread_thinking"] == "low"
    assert good["meta"]["changed"]["text"] == "Was on, now low."
    assert "on, off, low, high, xhigh" in wrong["content"]
    assert "thread thinking: low (on is the default of the model, or choose off, low, high, xhigh)" in shown["content"]
