"""Projects: how a thread works with its model, the old and the new way."""

import pytest

from src import llm_core
from src.project_threads import basis, context, edit_help, models, recap
from src.project_threads.git_ops import Git
from src.project_threads.tools import FileTools, ToolError
from tests.test_llm_core_streaming import _SequenceClient, _FakeResp, _sse
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401

box_tests = pytest.importorskip("tests.test_project_commands", reason="Commands of threads run on Linux only")
from tests.test_project_commands import box, needs_box, places, thread  # noqa: E402,F401

QWEN = models.ModelTarget("http://local", "Qwen4-35B-A3B", {})


def thought(text):
    return {"delta": text, "thinking": True}


@pytest.fixture
def asked(setup, monkeypatch):  # noqa: F811
    """The runner with Qwen as its model, and the arguments of every request."""
    runner, project, fake = setup
    runner._resolve_model = lambda owner, endpoint, model: QWEN
    requests, stream = [], runner._stream

    async def watched(url, model, messages, **more):
        requests.append({"messages": messages, **more})
        async for event in stream(url, model, messages, **more):
            yield event

    runner._stream = watched
    return runner, project, fake, requests


def use(monkeypatch, which):
    monkeypatch.setattr(basis, "NOW", which)


def test_the_new_basis_is_the_default():
    assert basis.NOW is basis.NEW


async def test_the_old_basis_still_works_as_before(asked, monkeypatch):
    use(monkeypatch, basis.OLD)
    runner, project, fake, requests = asked
    fake.script["thread"] = [[thought("Hm."), call("read_file", path="app.py")], [{"delta": "Done"}]]
    runner.start_thread(project, "T", "x")
    await settle(runner)
    assert requests[0]["temperature"] == 0.2 and requests[0]["max_tokens"] == 8000 and "local_fields" not in requests[0]
    assert not any("reasoning_content" in message for message in requests[1]["messages"])


async def test_new_basis_asks_qwen_as_its_makers_advise_and_gives_its_thoughts_back(asked, monkeypatch):
    use(monkeypatch, basis.NEW)
    runner, project, fake, requests = asked
    runner._context_window = lambda target: 128_000
    fake.script["thread"] = [[thought("First "), thought("look."), call("read_file", path="app.py")], [{"delta": "Done"}]]
    runner.start_thread(project, "T", "x")
    await settle(runner)
    assert (requests[0]["temperature"], requests[0]["max_tokens"]) == (1.0, 24_000)
    assert requests[0]["local_fields"] == {"top_p": 0.95, "top_k": 20, "min_p": 0.0, "chat_template_kwargs": {"preserve_thinking": True}}
    assert [message["reasoning_content"] for message in requests[1]["messages"] if message["role"] == "assistant"] == ["First look."]


def test_only_a_local_model_of_known_makers_gets_other_settings():
    plain = {"temperature": 0.2}
    assert basis.OLD.sampling(QWEN, "off") == basis.OLD.sampling(QWEN, "on") == plain
    assert basis.NEW.sampling(QWEN, "off") == {"temperature": 0.7, "local_fields": {
        "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5, "chat_template_kwargs": {"preserve_thinking": True}}}
    assert basis.NEW.sampling(models.ModelTarget("http://local", "gemma", {}), "on") == plain
    assert basis.NEW.sampling(models.ModelTarget("https://cloud", "qwen", {}, is_local=False), "on") == plain


async def test_the_main_chat_works_in_the_same_way(asked):
    runner, project, fake, requests = asked
    runner._context_window = lambda target: 128_000
    runner.store.update_project(project["id"], main_thinking="low")
    fake.script["main"] = [[thought("Look."), call("read_file", path="app.py")], [{"delta": "Hello"}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "Hi")
    await settle(runner)
    assert (requests[0]["temperature"], requests[0]["max_tokens"]) == (1.0, 24_000)
    assert [message["reasoning_content"] for message in requests[1]["messages"] if message["role"] == "assistant"] == ["Look."]


async def test_a_small_question_follows_the_makers_too(asked):
    runner, project, fake, requests = asked
    fake.script["thread"] = [[{"delta": "Short"}]]
    main = runner.store.main_chat(project["id"])
    assert await runner.ask_once(project, main, QWEN, [{"role": "user", "content": "Summarise"}], "x", 1_500) == "Short"
    assert (requests[0]["thinking_mode"], requests[0]["temperature"], requests[0]["local_fields"]["presence_penalty"]) == ("off", 0.7, 1.5)


def test_thoughts_count_for_the_length_of_the_main_chat():
    message = {"role": "assistant", "content": "", "meta": {"tool_calls": [], "reasoning": "think " * 4_000}}
    assert recap.size([message]) > recap.size([{**message, "meta": {}}]) + 3_000


async def test_an_answer_with_only_thoughts_does_not_stop_the_thread(asked, monkeypatch):
    use(monkeypatch, basis.NEW)
    runner, project, fake, requests = asked
    fake.script["thread"] = [[thought("Hm")], [thought("Hm")], [call("list_files")], [thought("Hm")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "done"
    told = ["only thoughts" in str(request["messages"][-1]["content"]) for request in requests]
    assert told == [False, True, True, False, True]

    fake.script["thread"] = [[thought("Hm")]] * 3
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    assert "empty answer" in runner.store.get_chat(chat["id"])["error"]


def test_llm_core_sends_the_extra_fields_also_next_to_the_thinking_switch(monkeypatch):
    client = _SequenceClient([_FakeResp([_sse({"content": "hi"}), "data: [DONE]"])])
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: client)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    fields = {"top_k": 20, "chat_template_kwargs": {"preserve_thinking": True}}

    async def run():
        return [chunk async for chunk in llm_core.stream_llm("http://127.0.0.1:18460/v1", "Qwen4-35B-A3B", [{"role": "user", "content": "hi"}],
                                                            thinking_mode="on", local_fields=fields)]

    import asyncio
    asyncio.run(run())
    sent = client.payloads[0]
    assert sent["top_k"] == 20 and sent["chat_template_kwargs"] == {"preserve_thinking": True, "enable_thinking": True}
    assert fields == {"top_k": 20, "chat_template_kwargs": {"preserve_thinking": True}}


# What fits in the model

def steps(count, thoughts=400, output=400):
    messages = [{"role": "user", "content": "The task"}]
    for index in range(count):
        messages += [{"role": "assistant", "content": None, "reasoning_content": f"{index} " + "think " * thoughts, "tool_calls": [
            {"id": str(index), "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": str(index), "content": f"{index} " + "line " * output}]
    return messages


def test_old_thoughts_go_first_and_the_start_stays_the_same_for_a_while():
    budget = 20_000
    cut = [context.fit(steps(count), budget, thoughts=True) for count in range(1, 60)]
    for count, messages in enumerate(cut, 1):
        assert context._size_with_thoughts(messages) <= budget
        assert messages[0]["content"] == "The task" and messages[-1]["content"].startswith(f"{count - 1} ")
    first_without = next(messages for messages in cut if messages != steps(len(messages) // 2))
    assert "older output removed" not in str(first_without) and "reasoning_content" in str(first_without[-2])
    same = sum(after[:len(before)] == before for before, after in zip(cut, cut[1:]))
    assert same / len(cut) > 0.75


def test_without_thoughts_nothing_changed():
    messages = [{key: value for key, value in message.items() if key != "reasoning_content"} for message in steps(30)]
    assert context.fit(messages, 10_000) == context.fit(messages, 10_000, thoughts=False)


# Help with an edit

CODE = "def one():\n    return 1\n\n\ndef two():\n    x = 2\n    return x\n\n\ndef three():\n    return 1\n"


@pytest.mark.parametrize("wanted, says", [
    ("def two():\n  x = 2\n  return x", ["Only the white space is different", "Lines 5-7", "def two():\n    x = 2\n    return x"]),
    ("def two():\n    x = 3\n    return x", ["looks most like it", "    x = 2"]),
    ("def thre():\n    pass", ["looks most like it", "def three():"]),
    ("something else entirely", ["Nothing in the file looks like it"]),
    ("    return 1", ["2 times", "lines 2, 11"]),
])
def test_an_edit_that_fails_shows_what_is_there(tmp_path, repo, wanted, says):  # noqa: F811
    (repo / "a.py").write_text(CODE)
    old, new = (FileTools(str(repo), Git(str(tmp_path / "g")), writable=True, explain=explain) for explain in (None, edit_help.explain))
    for tools in (old, new):
        with pytest.raises(ToolError, match="must be exactly once") as caught:
            tools.call("edit_file", {"path": "a.py", "old_text": wanted, "new_text": "x"})
    for text in says:
        assert text in str(caught.value)


def test_a_large_file_is_still_quick(tmp_path):
    import time
    content = "\n".join(f"value_{index} = compute({index}, 'some text here')" for index in range(15_000))
    started = time.monotonic()
    assert "value_777 =" in edit_help.explain(content, "value_777 = compute(777, 'some text ther')", 0)
    assert time.monotonic() - started < 5


@needs_box
@pytest.mark.parametrize("name, good, bad, says", [
    ("a.py", "x = 1\n", "x = 1\ndef f(:\n    pass\n", "line 2: "),
    ("a.json", '{"a": 1}', '{"a": 1,}', "line 1"),
    ("a.sh", "echo hi\n", "if true; then echo hi\n", "syntax error"),
    ("a.js", "import x from './x.js';\nexport const y = await x();\n", "import x from './x.js';\nconst y = ;\n", "line 2: SyntaxError"),
    ("b.js", "const x = require('x');\nmodule.exports = x;\n", "function f() {\n", "SyntaxError: Unexpected end of input"),
    ("tsconfig.json", "{} // comment", "", ""), ("a.txt", "x", "", "")])
async def test_a_file_that_cannot_be_read_any_more_is_told(thread, monkeypatch, name, good, bad, says):  # noqa: F811
    use(monkeypatch, basis.NEW)
    runner, project, fake = thread
    fake.script["thread"] = [[call("write_file", path=f"./{name}", content=content)] for content in (good, bad)] + [[{"delta": "Done"}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    first, second = box_tests.results(runner, chat)
    assert "repair" not in first
    assert not says if "repair" not in second else says in second


async def test_code_about_an_error_event_is_not_an_error_of_the_server(asked):
    runner, project, fake, _ = asked
    fake.script["thread"] = [[call("write_file", path="sse.py", content='yield "event: error\\n\\n"\n')], [{"delta": "I send event: error now."}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert (chat["status"], chat["error"]) == ("done", "") and chat["change_count"] == "1 1 0"
