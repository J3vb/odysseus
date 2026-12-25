"""The effort of a model: which levels it knows, and how a level gets to its server."""

import json

import pytest

from src import llm_core, model_context, model_effort

LAPTOP = "http://192.168.1.20:8080/v1"
CLAUDE = "https://api.anthropic.com"
DEEPSEEK = "https://api.deepseek.com/v1"


@pytest.fixture(autouse=True)
def by_address(monkeypatch):
    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: None)


@pytest.mark.parametrize("url, model, levels, default", [
    (LAPTOP, "Qwen4-35B-A3B-UD-IQ4_XS", "off low high xhigh", "high"),
    (LAPTOP, "gemma-3-27b", "off on", "on"),
    (CLAUDE, "claude-opus-5-6", "low medium high xhigh max", "medium"),
    (CLAUDE, "claude-sonnet-5-5", "low medium high xhigh max", "high"),
    (CLAUDE, "claude-sonnet-4-6", "low medium high max", "high"),
    (CLAUDE, "claude-opus-4-5-20251101", "low medium high", "high"),
    (DEEPSEEK, "deepseek-v4-pro", "off low high max", "high"),
])
def test_only_the_levels_of_the_model(url, model, levels, default):
    assert model_effort.levels(url, model) == {"levels": levels.split(), "default": default}


@pytest.mark.parametrize("url, model", [
    (LAPTOP, "llama-3.3-70b"), ("http://localhost:11434/v1", "qwen4:35b"), ("https://openrouter.ai/api/v1", "qwen/qwen4-35b"),
    (CLAUDE, "claude-haiku-4-5-20251001"), (CLAUDE, "claude-opus-4-20250514"), (DEEPSEEK, "deepseek-chat"),
    ("https://api.openai.com/v1", "gpt-4o"), ("", "")])
def test_no_choice_where_it_would_do_nothing(url, model):
    assert model_effort.levels(url, model) is None
    payload = {"model": model}
    assert not model_effort.apply(payload, url, model, "high")
    assert payload == {"model": model}


def test_each_server_gets_the_level_in_its_own_place():
    local = {"chat_template_kwargs": {"enable_thinking": True, "preserve_thinking": True}}
    assert model_effort.apply(local, LAPTOP, "Qwen4-35B", "low")
    assert local == {"chat_template_kwargs": {"preserve_thinking": True, "reasoning_effort": "low"}}
    claude = {}
    assert model_effort.apply(claude, CLAUDE, "claude-opus-5-6", "max")
    assert claude == {"output_config": {"effort": "max"}}
    deepseek = {"thinking": {"type": "disabled"}, "reasoning_effort": "none"}
    assert model_effort.apply(deepseek, DEEPSEEK, "deepseek-v4-pro", "low")
    assert deepseek == {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}


async def sent(monkeypatch, url, model, **more):
    found = {}

    class Answer:
        status_code, headers = 200, {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *rest):
            return False

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"Hi"},"finish_reason":"stop"}]}'
            yield "data: [DONE]"

        async def aread(self):
            return b""

    class Client:
        def stream(self, method, target, json=None, **rest):
            found.update(json)
            return Answer()

    monkeypatch.setattr(llm_core, "_get_http_client", lambda *args, **kwargs: Client())
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda target: False)
    async for _ in llm_core.stream_llm(url, model, [{"role": "user", "content": "Hi"}], **more):
        pass
    return json.loads(json.dumps(found))


@pytest.mark.asyncio
async def test_the_stream_sends_the_level_and_nothing_new_without_one(monkeypatch):
    plain = await sent(monkeypatch, LAPTOP, "Qwen4-35B", thinking_mode="on")
    assert plain["chat_template_kwargs"] == {"enable_thinking": True}
    assert "reasoning_effort" not in plain
    deep = await sent(monkeypatch, LAPTOP, "Qwen4-35B", thinking_mode="on", reasoning_effort="xhigh",
                      local_fields={"chat_template_kwargs": {"preserve_thinking": True}})
    assert deep["chat_template_kwargs"] == {"preserve_thinking": True, "reasoning_effort": "xhigh"}
    assert "output_config" not in await sent(monkeypatch, CLAUDE, "claude-opus-5-6")
    assert (await sent(monkeypatch, CLAUDE, "claude-opus-5-6", reasoning_effort="low"))["output_config"] == {"effort": "low"}
    assert "output_config" not in await sent(monkeypatch, CLAUDE, "claude-haiku-4-5", reasoning_effort="low")


def test_a_normal_chat_with_qwen_answers_at_once_until_a_level_is_chosen():
    assert model_effort.for_chat(LAPTOP, "Qwen4-35B")["default"] == "off"
    assert model_effort.in_chat(LAPTOP, "Qwen4-35B", None, "off", None) == ("off", None)
    assert model_effort.in_chat(LAPTOP, "Qwen4-35B", "low", "off", None) == ("on", "low")
    assert model_effort.in_chat(LAPTOP, "Qwen4-35B", "max", "off", None) == ("off", None)
    assert model_effort.in_chat(CLAUDE, "claude-opus-5-6", "high", "off", None) == ("off", "high")
    assert model_effort.for_chat(LAPTOP, "gemma-3-27b") is None
