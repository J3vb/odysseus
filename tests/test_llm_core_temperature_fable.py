"""Regression tests: the claude-fable family deprecates the temperature field.

Anthropic returns HTTP 400 "temperature is deprecated for this model" when a
`claude-fable*` model receives an explicit temperature — reported on
26-12-2026 via the dashboard main chat with `claude-fable-5-2`, which broke
every chat to that model. The family gate must catch every fable release,
leave normal Claude models alone, and not fire on model names that merely
contain "fable".
"""
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest

from src import llm_core


@pytest.mark.parametrize(
    "model",
    [
        "claude-fable-5-2",            # the reported id
        "claude-fable-5",              # another minor release
        "claude-fable-6",              # a later fable release
        "claude-fable-6-2",
        "claude-fable-6-20261201",     # dated snapshot
        "Claude-Fable-5-2",            # case-insensitive
        "anthropic/claude-fable-5-2",  # provider-prefixed id
        "claude-fable",                # bare family id
    ],
)
def test_fable_models_restrict_temperature(model):
    assert llm_core._restricts_temperature(model) is True


@pytest.mark.parametrize(
    "model",
    [
        "claude-sonnet-4-5",
        "claude-3-5-haiku",
        "claude-opus-4-6",
        "mythical-fable-1",   # "fable" only inside another word
        "claude-fableton-3",  # "fable" without an id boundary
        "fable-claude-5",     # family words in the wrong order
        "cohere-fable-2",
        "",
        None,
    ],
)
def test_other_models_keep_temperature(model):
    assert llm_core._restricts_temperature(model) is False


def test_omit_temperature_covers_fable():
    # `_omit_temperature` composes `_restricts_temperature`, so every
    # OpenAI-compatible caller drops the field for fable models too.
    assert llm_core._omit_temperature("anthropic", "claude-fable-5-2") is True
    assert llm_core._omit_temperature("anthropic", "claude-sonnet-4-5") is False


def _anthropic_payload(model, temperature):
    return llm_core._build_anthropic_payload(
        model, [{"role": "user", "content": "Hi"}], temperature, 100
    )


def test_anthropic_payload_omits_temperature_for_fable():
    # The reported case: a chat to claude-fable-5-2 must not send temperature,
    # or Anthropic answers HTTP 400 and the chat breaks.
    assert "temperature" not in _anthropic_payload("claude-fable-5-2", 0.3)


def test_anthropic_payload_omits_temperature_for_later_fable():
    payload = _anthropic_payload("claude-fable-6", 0.0)
    assert "temperature" not in payload


def test_anthropic_payload_keeps_temperature_for_normal_claude():
    # Normal models (including the Opus 4.6 clamp behaviour) are untouched.
    assert _anthropic_payload("claude-sonnet-4-5", 0.7)["temperature"] == 0.7
    assert _anthropic_payload("claude-3-5-haiku", 1.2)["temperature"] == 1.0