"""Projects: a full chat is cut once and a lot, a thread gets a recap, and where its time goes."""
import json
import re
from pathlib import Path

import pytest

from src.project_threads import basis, context, recap, timing
from tests.test_project_basis import QWEN, steps, thought
from tests.test_project_done_check import run_js
from tests.test_project_threads import call, client, repo, settle, setup  # noqa: F401


# One big cut

@pytest.mark.parametrize("thoughts", [True, False])
def test_a_full_chat_is_cut_far_back_and_then_only_grows(thoughts):
    budget = 20_000
    size = context._size_with_thoughts if thoughts else context.estimate_tokens
    sent = [context.fit(steps(count), budget, thoughts=thoughts) for count in range(1, 160)]
    sizes = [size(messages) for messages in sent]
    cuts = [index for index in range(1, len(sent)) if sent[index][:len(sent[index - 1])] != sent[index - 1]]
    assert max(sizes) <= budget and sent[-1][0]["content"] == "The task" and context.is_cut(sent[-1])
    assert 3 <= len(cuts) <= 40
    assert all(sizes[index] <= budget * context.CUT_TO for index in cuts)
    # Until the next cut there is room for a good part of the budget again.
    assert all(sizes[index - 1] > budget * 0.9 for index in cuts)


# The recap of a thread

def fill(store, chat_id, count, chars=6_000, words=2_400):
    for index in range(count):
        calls = [{"id": f"t{index}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]
        store.add_message(chat_id, "assistant", f"I look at part {index} " + "w" * words, {"tool_calls": calls, "reasoning": f"hm {index}"})
        store.add_message(chat_id, "tool", f"output {index} " + "o" * chars, {"call_id": f"t{index}", "name": "read_file"})
        if index == 3:
            store.add_message(chat_id, "user", "Use blue, not red")


@pytest.fixture
def working(setup, monkeypatch):  # noqa: F811
    """A thread with much work behind it, and a model that writes recaps."""
    monkeypatch.setattr(basis, "NOW", basis.NEW)
    runner, project, _ = setup
    runner._resolve_model = lambda owner, endpoint, model: QWEN
    runner._context_window = lambda target: 40_000
    seen = {"steps": [], "recaps": [], "failing": False, "script": []}

    async def model(url, name, messages, **kwargs):
        if messages[0]["content"] == recap.THREAD_PROMPT:
            seen["recaps"].append(messages[1]["content"])
            if seen["failing"]:
                yield 'event: error\ndata: {"error": "Read timeout"}\n\n'
                return
            yield 'data: {"delta": "Done: the recap %d"}\n\n' % len(seen["recaps"])
            return
        seen["steps"].append(messages)
        for event in seen["script"].pop(0) if seen["script"] else [{"delta": "Done"}]:
            yield f"data: {json.dumps(event)}\n\n"

    runner._stream = model
    return runner, project, seen


async def started(runner, project, seen):
    seen["script"] = [[call("write_file", path="new.txt", content="one\ntwo\n"),],
                      [call("update_steps", steps=[{"text": "Look", "status": "done"}, {"text": "Build", "status": "todo"}])], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "T", "Make the page")
    await settle(runner)
    seen["steps"].clear()
    return chat["id"]


async def test_a_recap_comes_in_the_place_of_the_old_steps(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    fill(runner.store, chat, 24)
    before = runner.store.list_messages(chat)
    seen["script"] = [[call("list_files")], [call("read_file", path="app.py")], [{"delta": "Done"}]]
    runner.send(chat, "Go on")
    await settle(runner)
    # Too long for one question, so the second part goes on from the first.
    assert len(seen["recaps"]) == 2 and "Assistant: I look at part 0" in seen["recaps"][0] and "Done: the recap 1" in seen["recaps"][1]
    first, second, third = seen["steps"]
    task = first[1]["content"]
    assert task.startswith("Make the page\n\n[Recap of the older steps") and "Done: the recap 2" in task
    for part in ("- new.txt (+2 -0)", "- done: Look", "- to do: Build", "- Use blue, not red"):
        assert part in task
    assert not context.is_cut(first) and first[-1]["content"].startswith("Go on")
    # The same start each time, so the model server goes on where it was.
    assert second[:len(first) - 1] == first[:-1] and third[:len(second) - 1] == second[:-1]
    # The user keeps everything.
    assert runner.store.list_messages(chat)[:len(before)] == before


async def test_every_call_that_is_left_has_its_answer(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    fill(runner.store, chat, 24)
    runner.send(chat, "Go on")
    await settle(runner)
    calls = [item["id"] for message in seen["steps"][0] for item in message.get("tool_calls") or []]
    assert calls and calls == [message["tool_call_id"] for message in seen["steps"][0] if message["role"] == "tool"]


async def test_the_next_recap_goes_on_from_the_last_one(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    for _ in range(2):
        fill(runner.store, chat, 24)
        runner.send(chat, "Go on")
        await settle(runner)
    task = seen["steps"][-1][1]["content"]
    assert len(seen["recaps"]) == 4 and "Done: the recap 2" in seen["recaps"][2]
    assert "Done: the recap 4" in task and "the recap 2" not in task and task.count("[Recap of") == 1


async def test_without_an_answer_the_recap_has_what_odysseus_knows(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    seen["failing"] = True
    fill(runner.store, chat, 24)
    runner.send(chat, "Go on")
    await settle(runner)
    task = seen["steps"][0][1]["content"]
    assert "- new.txt (+2 -0)" in task and "- I look at part 0" in task
    assert runner.store.get_chat(chat)["status"] == "done"


async def test_a_model_that_is_almost_full_gets_no_question(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    fill(runner.store, chat, 24, words=10_000)  # after each step it would be full again
    runner.send(chat, "Go on")
    await settle(runner)
    assert not seen["recaps"] and "[Recap of the older steps" in seen["steps"][0][1]["content"]


async def test_a_short_thread_gets_no_recap(working):
    runner, project, seen = working
    chat = await started(runner, project, seen)
    fill(runner.store, chat, 3)
    runner.send(chat, "Go on")
    await settle(runner)
    assert not seen["recaps"] and seen["steps"][0][1]["content"] == "Make the page"


# Where the time goes

def usage(read, reused, out=100, **more):
    return {"type": "usage", "data": {"input_tokens": read + reused, "output_tokens": out, "read_tokens": read, "reused_tokens": reused, "read_ms": 0,
                                      "write_ms": 0, "prefill_tps": 1000, "gen_tps": 50, **more}}


async def test_each_step_is_measured_and_a_full_reread_is_counted(working):
    runner, project, seen = working
    seen["script"] = [[thought("Hm"), call("list_files"), usage(6_000, 0)], [call("read_file", path="app.py"), usage(300, 6_000)],
                      [{"delta": "Done"}, usage(6_500, 100)]]
    chat = runner.start_thread(project, "T", "x")["id"]
    await settle(runner)
    found = timing.summary(runner.store.timing(chat))
    assert found["steps"] == 3 and found["tokens"]["tokens_read"] == 12_800 and found["tokens"]["reused"] == 6_100
    assert [(item["step"], item["why"], item["tokens"]) for item in found["rereads"]] == [(3, timing.LOST, 6_500)]
    assert [(tool["name"], tool["count"]) for tool in sorted(found["tools"], key=lambda tool: tool["name"])] == [("list_files", 1), ("read_file", 1)]
    assert found["speeds"] == {"read": 1000.0, "write": 50.0}
    runner.store.delete_thread(chat)
    assert not runner.store.timing(chat)


async def test_the_screen_gets_the_time_of_its_own_threads(client, setup):  # noqa: F811
    api, who, _ = client
    runner, project, _ = setup
    main = runner.store.main_chat(project["id"])["id"]
    runner.store.add_timing(project["id"], main, timing.TOOL, 1, 2.5, name="read_file")
    path = f"/api/project-threads/chats/{main}/timing"
    assert api.get(path).json()["parts"]["tools"] == 2.5
    who["name"] = "other"
    assert api.get(path).status_code == 404


@pytest.mark.parametrize("before, now, why", [
    (None, (9_000, 0), ""),  # the first step has to read everything
    ((9_000, 0), (500, 9_000), ""),
    ((9_000, 0), (9_500, 0), timing.LOST),
    ((9_000, 0), (6_000, 0), timing.TRIMMED),
    ((9_000, 0), (20_000, 0), ""),  # much was added
    ((900, 0), (1_000, 0), ""),  # short, so it costs nothing
    ((9_000, 0), (None, None), ""),  # a server that does not say it
])
def test_what_a_full_reread_is(before, now, why):
    def step(numbers):
        return numbers and {"tokens_read": numbers[0], "reused": numbers[1], "out": 100}
    assert timing.again(step(before), step(now)) == why


def test_the_time_of_an_answer_is_divided(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(timing.time, "monotonic", lambda: now[0])

    def answer(data):
        now[0] = 0.0
        meter = timing.Meter()
        for at, what in ((5, meter.reading), (15, lambda: meter.said("think " * 100, True)), (45, lambda: meter.said("more", True)),
                         (50, lambda: meter.said("text", False)), (55, lambda: None)):
            now[0] = float(at)
            what()
        return meter.result(data)

    by_clock = answer({"output_tokens": 1_000})
    assert [by_clock[key] for key in ("wait", "read", "think", "write")] == [5, 10, 30, 10] and 150 < by_clock["thoughts"] < 250
    by_server = answer({"output_tokens": 100, "read_ms": 8_000, "write_ms": 40_000})
    assert [by_server[key] for key in ("wait", "read", "think", "write")] == [7, 8, 30, 10] and by_server["thoughts"] == 100


# The words on the screen

def words(expression):
    source = Path(__file__).resolve().parents[1].joinpath("static", "js", "projectTime.js").read_text(encoding="utf-8")
    return run_js(re.sub(r"^export ", "", source, flags=re.MULTILINE) + f"\nconsole.log(JSON.stringify({expression}));")


def test_the_words_of_the_time_view():
    assert words("[0.4, 42, 90, 660, 3600, 7500].map(timeText)") == ["under 1 s", "42 s", "1 min 30 s", "11 min", "1 h", "2 h 5 min"]
    shares = words("sharesOf({wait: 0, read: 10, think: 30, write: 60})")
    assert shares["total"] == 100 and [(share["name"], share["percent"]) for share in shares["shares"]] == [("Reading", 10), ("Thinking", 30), ("Writing", 60)]
    assert words("sharesOf({}).total") == 0
    facts = words("factsOf({steps: 2, tokens: {tokens_read: 2000, reused: 6000, out: 900, thoughts: 500}, speeds: {read: 800.4, write: null}})")
    assert facts == ["2 answers of the model", "Read 2k tokens at 800 per second. Another 6k were still in memory (75%).",
                     "Wrote 900 tokens, about 500 of them thoughts."]
    assert words("[1, 3].map(rereadText)") == ["1 full re-read", "3 full re-reads"]
