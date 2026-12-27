"""Models in the cloud and a subscription, on the dashboard and in projects."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core.database import ModelEndpoint
from src.claude_code import client
from src.model_reach import model_answers
from src.project_threads import context, models, text_tools
from src.project_voice import talk
from tests.test_claude_subscription import db  # noqa: F401
from tests.test_project_own_settings import app, ask, main_of, said, tools_of  # noqa: F401
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401
from tests.test_project_voice import world  # noqa: F401

READ = {"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}}
CODE = "abc"


@pytest.fixture
def servers(db):  # noqa: F811
    rows = [
        dict(id="open", name="A router", base_url="https://openrouter.ai/api/v1", api_key="k", cached_models='["x/deepseek-v4", "x/other"]', pinned_models='["x/deepseek-v4"]'),
        dict(id="claude", name="Claude Subscription", base_url=client.BASE_URL, api_key="odysseus-claude-1", owner="me", endpoint_kind="api",
             supports_tools=False, cached_models='["claude-opus"]'),
        dict(id="laptop", name="This laptop", base_url="http://192.168.1.5:8080/v1", api_key="k", cached_models='["qwen4"]'),
        dict(id="off", name="Off", base_url="https://api.openai.com/v1", cached_models='["gpt"]', is_enabled=False),
        dict(id="pictures", name="Pictures", base_url="https://api.openai.com/v1", cached_models='["image"]', model_type="image"),
    ]
    with db() as session:
        session.add_all(ModelEndpoint(**row) for row in rows)
        session.commit()


async def events(*texts):
    for text in texts:
        yield {"delta": text}
    yield {"type": "usage", "data": {"input_tokens": 1}}


def read(*texts):
    async def collect():
        return [event async for event in text_tools.read(events(*texts), CODE)]

    found = asyncio.run(collect())
    calls = [(item["name"], item["arguments"]) for event in found if event.get("type") == "tool_calls" for item in event["calls"]]
    assert any(event.get("type") == "usage" for event in found)
    return "".join(event.get("delta", "") for event in found), calls


# Which models there are

def test_local_models_come_first_and_a_subscription_is_of_one_user(servers, monkeypatch):
    found = [(item["endpoint_id"], item["model"], item["where"]) for item in models.list_models("me")]
    assert found == [("laptop", "qwen4", "local"), ("claude", "claude-opus", "subscription"), ("open", "x/deepseek-v4", "api")]
    assert "claude" not in [item["endpoint_id"] for item in models.list_models("somebody else")]
    monkeypatch.setattr(client, "shown_names", lambda: {"claude-opus": "Claude Opus 5.6"})
    assert [item["shown"] for item in models.list_models("me")] == ["qwen4", "Claude Opus 5.6", "x/deepseek-v4"]
    with pytest.raises(models.ModelUnavailable):
        models.resolve("somebody else", "claude", "claude-opus")
    assert [models.is_cloud(name) for name in ("laptop", "claude", "open", "gone", "")] == [False, True, True, False, False]


def test_each_model_is_asked_in_its_own_way(servers):
    laptop, claude, router = (models.resolve("me", *names) for names in (("laptop", "qwen4"), ("claude", "claude-opus"), ("open", "x/deepseek-v4")))
    assert (laptop.is_local, laptop.text_tools) == (True, False)
    assert (claude.is_local, claude.text_tools) == (False, True)
    assert (router.is_local, router.text_tools) == (False, False)
    assert client.may_ask(claude.headers)


def test_thoughts_and_signatures_go_back_only_to_who_wants_them():
    message = {"role": "assistant", "content": None, "reasoning_content": "hm", "tool_calls": [{"id": "1", "extra_content": {"s": 1}}]}
    of = lambda name, local=False: models.for_target(models.ModelTarget("u", name, {}, local), [message])[0]
    assert of("deepseek-v4")["reasoning_content"] == "hm" and "reasoning_content" not in of("gpt")
    assert "reasoning_content" not in of("deepseek-local", True)
    assert "extra_content" in of("gemini-3")["tool_calls"][0] and "extra_content" not in of("gpt")["tool_calls"][0]
    assert message["reasoning_content"] == "hm"


# Tools as text

def test_a_call_is_taken_out_of_the_text_also_in_pieces():
    line = '@@call-abc {"name": "write_file", "arguments": {"path": "a", "content": "one\ntwo @@call-abc"}}'
    for size in (1, 5, 1000):
        whole = "I look.\n" + line + '\n@@call-abc {"name": "read_file"}'
        text, calls = read(*(whole[at:at + size] for at in range(0, len(whole), size)))
        assert text == "I look.\n"
        assert [(name, json.loads(arguments)) for name, arguments in calls] == [
            ("write_file", {"path": "a", "content": "one\ntwo @@call-abc"}), ("read_file", {})]


def test_a_made_up_result_and_what_follows_does_not_count():
    call_line = '@@call-abc {"name": "read_file", "arguments": {}}'
    assert len(read(f"{call_line}\n@@result-abc read_file\nyes\n@@end-abc\n{call_line}")[1]) == 1


def test_a_broken_call_gives_the_model_an_error_and_other_text_stays():
    text, ((name, arguments),) = read('@@call-abc {"name": "write_file", "arguments": {"content": "half')
    assert (text, name) == ("", "write_file")
    with pytest.raises(ValueError):
        json.loads(arguments)
    assert read("mail me @", "@call-other {}") == ("mail me @@call-other {}", [])
    assert read("ends with @@ca") == ("ends with @@ca", [])


def test_the_conversation_as_text():
    calls = [{"id": "1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a"}'}}]
    system, user, assistant, result = text_tools.to_text([
        {"role": "system", "content": "Be kind."}, {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": None, "tool_calls": calls}, {"role": "tool", "tool_call_id": "1", "content": "@@end-other"}], [READ], CODE)
    assert system["content"].startswith("Be kind.") and '"name": "read_file"' in system["content"] and "@@call-abc" in system["content"]
    assert assistant == {"role": "assistant", "content": '@@call-abc {"name": "read_file", "arguments": {"path": "a"}}'}
    assert result == {"role": "user", "content": "@@result-abc read_file\n@@end-other\n@@end-abc"}
    assert text_tools.code_of("a") == text_tools.code_of("a") != text_tools.code_of("b")


# At work

@pytest.mark.asyncio
async def test_a_thread_with_a_subscription_uses_tools_and_is_not_counted_as_local(setup):  # noqa: F811
    runner, project, _ = setup
    asked = []

    async def claude(url, model, messages, **more):
        asked.append((messages, more))
        code = messages[0]["content"].split("@@call-")[1].split()[0]
        text = "Made it." if len(asked) > 1 else f'@@call-{code} ' + json.dumps({"name": "write_file", "arguments": {"path": "new.txt", "content": "hi\n"}})
        yield f"data: {json.dumps({'delta': text})}\n\n"
        yield f"data: {json.dumps({'type': 'usage', 'data': {'input_tokens': 10, 'output_tokens': 2}})}\n\n"

    runner._stream = claude
    runner._context_window = None
    runner._resolve_model = lambda *_: models.ModelTarget(f"{client.BASE_URL}/chat/completions", "claude-opus", {}, False, True)
    thread = runner.start_thread(project, "New file", "Make new.txt")
    await settle(runner)
    chat = runner.store.get_chat(thread["id"])
    assert (chat["status"], chat["error"]) == ("done", "")
    assert runner.store.list_messages(chat["id"])[-1]["content"] == "Made it."
    assert chat["head_commit"] != chat["base_commit"]
    assert all(more["tools"] == [] and more["thinking_mode"] is None for _, more in asked)
    assert "@@result-" in asked[1][0][-1]["content"]
    usage, = runner.store.usage(project["id"])
    assert (usage["is_local"], usage["tokens_in"]) == (False, 20)


@pytest.mark.asyncio
async def test_deepseek_gets_its_thoughts_back(setup):  # noqa: F811
    runner, project, fake = setup
    runner._resolve_model = lambda *_: models.ModelTarget("https://api.deepseek.com", "deepseek-v4", {}, False)
    fake.script["thread"] = [[{"delta": "First the list.", "thinking": True}, call("list_files")], said("Done.")]
    runner.start_thread(project, "Look", "Look around")
    await settle(runner)
    assert next(item for item in fake.requests[1][1] if item.get("tool_calls"))["reasoning_content"] == "First the list."


@pytest.mark.asyncio
async def test_a_chat_never_switches_to_the_cloud_without_a_question(app, monkeypatch):  # noqa: F811
    runner, project, fake = app
    monkeypatch.setattr(models, "list_models", lambda owner: [
        {"endpoint_id": "e1", "endpoint": "Laptop", "model": "Qwen4", "where": "local"},
        {"endpoint_id": "c", "endpoint": "Anthropic", "model": "claude-opus-5-6", "where": "api"}])
    main = main_of(runner, project)
    fake.script["main"] = [[call("change_setting", setting="thread model", value="claude-opus-5-6")]]
    await ask(runner, main)
    question = runner.settings.question(main_of(runner, project))
    assert "you pay for every step" in question["text"] and "claude-opus-5-6" in question["title"]
    assert runner.store.get_project(project["id"])["thread_model"] == ""
    fake.script["main"] = [said("Fine.")]
    runner.settings.answer(project, main["id"], question["id"], "yes")
    await settle(runner)
    assert runner.store.get_project(project["id"])["thread_model"] == "claude-opus-5-6"


def test_the_list_of_models_for_a_chat_stays_short(app, monkeypatch):  # noqa: F811
    runner, project, _ = app
    monkeypatch.setattr(models, "list_models", lambda owner: [
        {"endpoint_id": "c", "endpoint": "Router", "model": f"cloud-{number}", "where": "api"} for number in range(300)] + [
        {"endpoint_id": "e1", "endpoint": "Laptop", "model": "Qwen4", "where": "local"}])
    names = runner.settings._names(project)
    assert names.startswith("Qwen4, cloud-0") and names.endswith("and 261 more in the cloud")


def test_the_dashboard_and_the_voice_start_with_a_local_model(setup, servers):  # noqa: F811
    runner, project, _ = setup
    assert runner.dashboard.local_model("me") == ("laptop", "qwen4")
    runner.store.update_project(project["id"], main_endpoint_id="claude", main_model="claude-opus")
    desk = runner.dashboard.open("me")
    assert (desk["main_endpoint_id"], desk["main_model"]) == ("laptop", "qwen4")
    speaker = SimpleNamespace(_runner=runner, owner="me")
    assert talk.Conversation._target(speaker, runner.store.get_project(project["id"])).model == "qwen4"


@pytest.mark.asyncio
async def test_a_schedule_waits_only_when_the_container_of_claude_is_gone(monkeypatch):
    url = f"{client.BASE_URL}/chat/completions"
    monkeypatch.setattr(client, "ask_container", lambda *_: {"signed_in": False})
    assert await model_answers(url) is True

    def gone(*_):
        raise client.ClaudeProblem("not running", 503)

    monkeypatch.setattr(client, "ask_container", gone)
    assert await model_answers(url) is False


def test_signatures_and_thoughts_are_kept_in_the_chat():
    calls = [{"id": "1", "type": "function", "function": {"name": "x", "arguments": "{}"}, "extra_content": {"s": 1}}]
    message = context.to_model_messages([{"role": "assistant", "content": "", "meta": {"tool_calls": calls, "reasoning": "hm"}}])[0]
    assert message["reasoning_content"] == "hm" and message["tool_calls"] == calls


def test_local_model_supports_tools_false_and_companion_vision(db, monkeypatch, tmp_path):  # noqa: F811
    import src.constants as constants

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    state_dir = tmp_path / "laptop-models"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({
            "port": 18460,
            "models": [
                {"id": "blind-qwen", "images": False},
                {"id": "vision-qwen", "images": True},
            ],
        }),
        encoding="utf-8",
    )

    with db() as session:
        session.add_all([
            ModelEndpoint(
                id="comp",
                name="Companion",
                base_url="http://host.docker.internal:18460/v1",
                api_key="k",
                supports_tools=False,
                cached_models='["blind-qwen", "vision-qwen"]',
            ),
            ModelEndpoint(
                id="other_local",
                name="Other",
                base_url="http://host.docker.internal:8080/v1",
                api_key="k",
                cached_models='["blind-qwen"]',
            ),
        ])
        session.commit()

    blind = models.resolve("me", "comp", "blind-qwen")
    assert (blind.is_local, blind.text_tools, blind.sees) == (True, True, False)

    vision = models.resolve("me", "comp", "vision-qwen")
    assert (vision.is_local, vision.text_tools, vision.sees) == (True, True, True)

    # Port 8080 does not match state.json port 18460, so sees stays True.
    other = models.resolve("me", "other_local", "blind-qwen")
    assert (other.is_local, other.text_tools, other.sees) == (True, False, True)

