"""Qwen4 on a key-protected llama.cpp router: tools, window and search query."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import src.model_context as mc
from src.agent_loop import _agent_route_tool_mode
from src.chat_processor import ChatProcessor
from src.llm_core import _supports_thinking

URL = "http://host.docker.internal:18434/v1/chat/completions"
MODEL = "Qwen4-35B-A3B-UD-IQ4_XS"


def test_qwen4_uses_native_tools_and_thinking_controls():
    assert _agent_route_tool_mode(URL, MODEL)[0] is True
    assert _supports_thinking(MODEL) is True


def test_context_probe_sends_key_and_prefers_serving_window(monkeypatch):
    auth = {"Authorization": "Bearer test"}
    monkeypatch.setattr(mc, "_endpoint_auth_headers", lambda url: auth)
    monkeypatch.setattr(mc, "_configured_endpoint_kind", lambda url: "local")

    def fake_get(url, timeout=None, headers=None):
        if headers != auth:
            return SimpleNamespace(is_success=False)
        if url.endswith("/slots"):
            return SimpleNamespace(is_success=False)
        if url.endswith("/props"):
            return SimpleNamespace(
                is_success=True,
                json=lambda: {"default_generation_settings": {"n_ctx": 0}},
            )
        entry = {"id": MODEL, "context_length": 1048576, "meta": {"n_ctx": 65536}}
        return SimpleNamespace(is_success=True, json=lambda: {"data": [entry]})

    monkeypatch.setattr(mc.httpx, "get", fake_get)
    assert mc._query_context_length(URL, MODEL) == (65536, True)


def test_unloaded_router_model_uses_configured_ctx_size():
    entry = {"context_length": 1048576, "status": {"args": ["--ctx-size", "65536"]}}
    assert mc._llamacpp_serving_ctx(entry) == 65536
    assert mc._llamacpp_serving_ctx({"status": {"args": ["--ctx-size"]}}) is None


def test_search_query_generation_disables_thinking(monkeypatch):
    llm = MagicMock(return_value="odysseus pewdiepie")
    monkeypatch.setattr("src.llm_core.llm_call", llm)
    monkeypatch.setattr(
        "src.chat_processor.comprehensive_web_search", MagicMock(return_value=("r", []))
    )
    ChatProcessor(memory_manager=MagicMock(), personal_docs_manager=MagicMock()).build_context_preface(
        message="wat is Odysseus?",
        session=SimpleNamespace(endpoint_url=URL, model=MODEL, headers={}),
        use_web=True, use_rag=False, use_memory=False, use_skills=False,
    )
    assert llm.call_args.kwargs["thinking_mode"] == "off"


def test_web_toggle_grants_search_for_non_english_requests():
    from src.agent_runtime.authority import create_request_authority
    from src.tool_policy import web_search_enabled_for_turn

    def tools(caps=(), policy=None):
        authority = create_request_authority("wat is Odysseus?", capabilities=caps, policy=policy)
        return {g.tool for g in authority.grants}

    assert "web_search" not in tools()
    granted = tools({"search_browser"})
    assert "web_search" in granted
    assert not granted & {"bash", "python", "host_shell", "write_file", "send_email"}
    assert web_search_enabled_for_turn("true") is True
    assert web_search_enabled_for_turn("false", "true") is False


def test_chat_route_passes_web_toggle_to_request_authority():
    from pathlib import Path

    source = Path("routes/chat_routes.py").read_text(encoding="utf-8")
    grant = source[source.index("_web_toggle_granted = ("):][:500]
    assert "web_search_enabled_for_turn(allow_web_search, use_web)" in grant
    assert "not _explicitly_denies_web_lookup(message)" in grant
    assert '<= {"unknown"}' in grant
    assert "_external_discovery_intent or _web_toggle_granted\n            ) else ())" in source
