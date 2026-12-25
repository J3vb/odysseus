"""How hard a model can think: the levels it knows, and the one it takes by itself.

"off" and "on" switch the thinking of a local model. The other levels go to the model, see apply().
"""

import re
from typing import Optional

LEVELS = ("on", "off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
DEEP = ("xhigh", "max", "ultra")  # these need more room for an answer
_ALL = ["low", "medium", "high", "xhigh", "max"]
_CLAUDE = re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d{1,2})(?:-(\d{1,2}))?(?!\d)")
_DEEPSEEK_V4 = re.compile(r"(?:^|[/_-])deepseek-v4(?:[-_/]|$)")


def _claude(model: str) -> Optional[dict]:
    found = _CLAUDE.search(model)
    if not found:
        return None
    family, version = found[1], (int(found[2]), int(found[3] or 0))
    if version >= (5, 0):
        medium = version >= {"opus": (5, 5), "sonnet": (5, 6), "haiku": (5, 5)}.get(family, (99, 0))
        return {"levels": list(_ALL), "default": "medium" if medium else "high"}
    if family == "opus" and version >= (4, 7):
        return {"levels": list(_ALL), "default": "high"}
    if family in ("opus", "sonnet") and version == (4, 6):
        return {"levels": ["low", "medium", "high", "max"], "default": "high"}
    if family == "opus" and version == (4, 5):
        return {"levels": ["low", "medium", "high"], "default": "high"}
    return None


def levels(url: str, model: str) -> Optional[dict]:
    """The levels to choose from and the default of the model. None when there is nothing to choose."""
    from src.chatgpt_subscription import get_chatgpt_model_metadata
    from src.claude_code.client import PROVIDER
    from src.llm_core import _detect_provider, _host_match, _is_ollama_openai_compat_url, _supports_thinking
    from src.model_context import is_local_endpoint

    name, provider = str(model or "").lower(), _detect_provider(url or "")
    if provider in ("chatgpt-subscription", PROVIDER):
        known = get_chatgpt_model_metadata(model)
        if known and known.get("supported_reasoning_levels"):
            found = [level.lower() for level in known["supported_reasoning_levels"] if level.lower() in LEVELS]
            return {"levels": found, "default": str(known.get("default_reasoning_level") or "medium").lower()} if found else None
        return _claude(name) if provider == PROVIDER else None
    if provider == "anthropic":
        return _claude(name)
    if _host_match(url, "deepseek.com"):
        return {"levels": ["off", "low", "high", "max"], "default": "high"} if _DEEPSEEK_V4.search(name) else None
    if provider != "openai" or not is_local_endpoint(url) or _is_ollama_openai_compat_url(url) or not _supports_thinking(name):
        return None
    if "qwen4" in name:
        return {"levels": ["off", "low", "high", "xhigh"], "default": "high"}
    return {"levels": ["off", "on"], "default": "on"}


def pick(url: str, model: str, value: Optional[str]) -> Optional[str]:
    """The level when this model knows it, else None."""
    value = str(value or "").strip().lower()
    known = levels(url, model) if value in LEVELS else None
    return value if known and value in known["levels"] else None


def for_chat(url: str, model: str) -> Optional[dict]:
    """The levels for the menu of a normal chat, where a model that can answer at once does so by default."""
    from src.model_profiles import supports_user_thinking_toggle

    known = levels(url, model)
    if not known or known["levels"] == ["off", "on"] or "off" in known["levels"] and supports_user_thinking_toggle(model):
        return None
    return {**known, "default": "off"} if "off" in known["levels"] else known


def in_chat(url: str, model: str, asked: Optional[str], mode: Optional[str], effort: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """The thinking mode and the effort for one answer of a normal chat."""
    known, picked = for_chat(url, model), pick(url, model, asked)
    if not known or not picked:
        return mode, effort
    if picked == "off":
        return "off", None
    return "on" if "off" in known["levels"] else mode, picked


def apply(payload: dict, url: str, model: str, effort: Optional[str]) -> bool:
    """Write the level in a request, where this kind of server looks for it. False when it is not for this server."""
    effort = pick(url, model, effort)
    if effort in (None, "on", "off"):
        return False
    from src.llm_core import _detect_provider, _host_match

    if _detect_provider(url) == "anthropic":
        payload["output_config"] = {**(payload.get("output_config") or {}), "effort": effort}
    elif _host_match(url, "deepseek.com"):
        payload.update(thinking={"type": "enabled"}, reasoning_effort=effort)
    else:
        # The template of Qwen gives an error on a level next to enable_thinking.
        extra = {key: value for key, value in (payload.get("chat_template_kwargs") or {}).items() if key != "enable_thinking"}
        payload["chat_template_kwargs"] = {**extra, "reasoning_effort": effort}
    return True
