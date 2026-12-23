"""The main chat reads a summary and the last messages, the user keeps seeing everything."""
import asyncio

import pytest

from src.project_threads import context, recap
from src.project_threads.tools import ToolError
from tests.test_project_threads import call, repo, settle, setup  # noqa: F401


async def quiet(runner):
    await settle(runner)
    while runner._tidying:
        await asyncio.wait(list(runner._tidying.values()))
        await asyncio.sleep(0)


def fill(store, chat_id, turns=6, chars=8_000):
    """Finished turns of about chars * 0.3 tokens each, mostly tool output."""
    for turn in range(turns):
        calls = [{"id": f"t{turn}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]
        store.add_message(chat_id, "user", f"question {turn} " + "q" * 3_000)
        store.add_message(chat_id, "assistant", "", {"tool_calls": calls})
        store.add_message(chat_id, "tool", f"output {turn} " + "o" * chars, {"call_id": f"t{turn}", "name": "read_file"})
        store.add_message(chat_id, "assistant", f"answer {turn} " + "a" * 2_000)


def asked_for_summary(messages):
    return messages[0]["content"] == recap.PROMPT


@pytest.fixture
def chatting(setup):  # noqa: F811
    """A runner whose model answers questions and makes summaries."""
    runner, project, _ = setup
    runner._context_window = lambda target: 200_000
    seen = {"turns": [], "summaries": [], "failing": False}

    async def model(url, name, messages, **kwargs):
        if asked_for_summary(messages):
            seen["summaries"].append(messages[1]["content"])
            if seen["failing"]:
                yield 'event: error\ndata: {"error": "Read timeout"}\n\n'
                return
            yield 'data: {"delta": "Facts: the summary %d"}\n\n' % len(seen["summaries"])
        else:
            seen["turns"].append(messages)
            yield 'data: {"delta": "fine"}\n\n'

    runner._stream = model
    return runner, project, runner.store.main_chat(project["id"])["id"], seen


async def test_a_short_chat_stays_as_it_is(chatting):
    runner, _, main, seen = chatting
    fill(runner.store, main, turns=1)
    runner.send(main, "hello")
    await quiet(runner)
    assert not seen["summaries"] and not runner.store.get_chat(main)["short_until"]


async def test_a_long_chat_is_summarized_after_the_answer(chatting):
    runner, _, main, seen = chatting
    fill(runner.store, main, turns=4)
    runner.send(main, "hello")
    await quiet(runner)
    assert len(seen["turns"][0]) == 1 + 4 * 4 + 1 and len(seen["summaries"]) == 1
    assert "User: question 0" in seen["summaries"][0] and "Result of read_file: output 0" in seen["summaries"][0]
    runner.send(main, "and now?")
    await quiet(runner)
    system, summary, *rest = seen["turns"][1]
    assert summary["role"] == "user" and "Facts: the summary 1" in summary["content"]
    assert rest[0]["role"] == "user" and rest[-1]["content"] == "and now?"
    assert context.estimate_tokens([summary, *rest]) < recap.KEEP_TOKENS + 1_000
    assert len(runner.store.list_messages(main)) == 4 * 4 + 4


async def test_the_start_stays_the_same_between_summaries(chatting):
    runner, _, main, seen = chatting
    fill(runner.store, main, turns=4)
    for text in ("one", "two", "three"):
        runner.send(main, text)
        await quiet(runner)
    second, third = seen["turns"][1:]
    assert third[:len(second)] == second and len(seen["summaries"]) == 1


async def test_a_very_long_chat_is_summarized_before_the_answer_in_parts(chatting):
    runner, _, main, seen = chatting
    fill(runner.store, main, turns=12)
    runner.send(main, "hello")
    await quiet(runner)
    assert len(seen["summaries"]) == 2 and "Facts: the summary 1" in seen["summaries"][1]
    assert context.estimate_tokens(seen["turns"][0][1:]) < recap.KEEP_TOKENS + 1_000
    assert seen["turns"][0][-1]["content"] == "hello"


async def test_long_tool_output_alone_needs_no_summary(chatting):
    runner, _, main, seen = chatting
    fill(runner.store, main, turns=1, chars=60_000)
    runner.send(main, "hello")
    await quiet(runner)
    runner.send(main, "again")
    await quiet(runner)
    assert not seen["summaries"]
    assert seen["turns"][1][3]["content"].endswith("[older output removed]")


async def test_without_a_summary_the_chat_goes_on(chatting):
    runner, _, main, seen = chatting
    seen["failing"] = True
    fill(runner.store, main, turns=12)
    runner.send(main, "hello")
    await quiet(runner)
    chat = runner.store.get_chat(main)
    assert (chat["status"], chat["recap"], chat["recap_until"], chat["short_until"]) == ("idle", "", 0, 0)
    assert len(seen["turns"]) == 1


async def test_a_new_message_goes_before_the_summary(chatting):
    runner, _, main, seen = chatting
    model, gate = runner._stream, asyncio.Event()

    async def slow(url, name, messages, **kwargs):
        if asked_for_summary(messages):
            gate.set()
            await asyncio.sleep(30)
        async for event in model(url, name, messages, **kwargs):
            yield event

    runner._stream = slow
    fill(runner.store, main, turns=4)
    runner.send(main, "hello")
    await asyncio.wait_for(gate.wait(), 5)
    runner._stream = model
    runner.send(main, "wait, this first")
    await quiet(runner)
    assert seen["turns"][1][-1]["content"] == "wait, this first"
    assert len(seen["summaries"]) == 1 and runner.store.get_chat(main)["recap"]


async def test_threads_keep_their_whole_history(chatting):
    runner, project, _, seen = chatting
    thread = runner.start_thread(project, "T", "do it")
    await quiet(runner)
    fill(runner.store, thread["id"], turns=4)
    runner.send(thread["id"], "go on")
    await quiet(runner)
    assert not seen["summaries"] and len(seen["turns"][-1]) > 16


def test_a_cut_never_splits_a_step(setup):  # noqa: F811
    runner, project, _ = setup
    store, main = runner.store, runner.store.main_chat(project["id"])["id"]
    store.add_message(main, "user", "u" * 60_000)
    store.add_message(main, "assistant", "", {"tool_calls": [{"id": "x", "type": "function", "function": {"name": "f", "arguments": "{}"}}]})
    store.add_message(main, "report", "r", {"title": "T", "status": "done"})
    store.add_message(main, "tool", "result", {"call_id": "x", "name": "f"})
    store.add_message(main, "report", "later", {"title": "T", "status": "done"})
    plan = recap.plan(store.get_chat(main), store.list_messages(main), recap.QUIET_TOKENS)
    assert [message["role"] for message in plan.older] == ["user", "assistant", "report", "tool"]


def test_the_model_finds_old_messages(setup):  # noqa: F811
    runner, project, _ = setup
    store, main = runner.store, runner.store.main_chat(project["id"])["id"]
    fill(store, main, turns=10, chars=20_000)
    found = recap.search(store, main, {"text": "Question 3"})
    number = int(found[1:found.index("]")])
    assert "User: question 3" in found and "\n" not in found
    assert recap.search(store, main, {"number": number}).count("q") > 2_900
    assert len(recap.search(store, main, {"text": "question"}).splitlines()) == 8
    assert "nothing found" in recap.search(store, main, {"text": "output 3"})
    for wrong in ({}, {"text": " "}, {"number": 10**9}):
        with pytest.raises(ToolError):
            recap.search(store, main, wrong)


async def test_the_main_chat_has_the_search_tool_and_a_thread_not(setup):  # noqa: F811
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[call("search_chat", text="hello")], [{"delta": "found"}]]
    fake.script["thread"] = [[{"delta": "done"}]]
    runner.send(main, "hello there")
    await quiet(runner)
    runner.start_thread(project, "T", "x")
    await quiet(runner)
    tools = {kind: names for kind, _, names in fake.requests}
    assert "search_chat" in tools["main"] and "search_chat" not in tools["thread"]
    assert "User: hello there" in fake.requests[1][1][-1]["content"]


async def test_own_notes_do_not_change_the_start_and_notes_of_others_do(setup):  # noqa: F811
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[call("remember", note="We use tabs")], [{"delta": "saved"}], [{"delta": "yes"}], [{"delta": "ok"}]]
    runner.send(main, "remember that we use tabs")
    await quiet(runner)
    runner.send(main, "sure?")
    await quiet(runner)
    runner.store.add_note(project["id"], "Ship on Friday", "you")
    runner.send(main, "and now?")
    await quiet(runner)
    first, second, third, fourth = [messages[0]["content"] for _, messages, _ in fake.requests]
    assert first == second == third and "We use tabs" not in first
    assert "We use tabs" in fourth and "Ship on Friday" in fourth


async def test_the_start_is_new_after_a_summary(chatting):
    runner, project, main, seen = chatting
    fill(runner.store, main, turns=4)
    runner._prompts[main] = ("old text", "old text")
    runner.send(main, "hello")
    await quiet(runner)
    assert main not in runner._prompts and seen["summaries"]
