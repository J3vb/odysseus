"""Tests for gating legacy built-in stdio MCP servers at startup."""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _load_builtin_mcp(monkeypatch):
    core = types.ModuleType("core")
    core.__path__ = []
    platform_compat = types.ModuleType("core.platform_compat")
    platform_compat.IS_WINDOWS = False
    platform_compat.which_tool = lambda name: None
    monkeypatch.setitem(sys.modules, "core", core)
    monkeypatch.setitem(sys.modules, "core.platform_compat", platform_compat)

    spec = importlib.util.spec_from_file_location(
        "builtin_mcp_gate_under_test",
        ROOT / "src" / "builtin_mcp.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_register_builtin_servers_skips_legacy_by_default(monkeypatch):
    monkeypatch.delenv("ODYSSEUS_LEGACY_BUILTIN_MCP", raising=False)
    monkeypatch.delenv("ODYSSEUS_DISABLE_MCP", raising=False)
    builtin_mcp = _load_builtin_mcp(monkeypatch)
    assert set(builtin_mcp._BUILTIN_SERVERS) == {"image_gen", "memory", "rag", "email"}

    spawned = []
    monkeypatch.setattr(builtin_mcp, "_spawn_bg", lambda coro: (spawned.append(coro), coro.close()))
    monkeypatch.setattr(builtin_mcp.os.path, "exists", lambda _p: True)

    asyncio.run(builtin_mcp.register_builtin_servers(object()))
    # Only image_gen + _start_npx_servers (2 tasks), not email/rag/memory.
    assert len(spawned) == 2


def test_register_builtin_servers_includes_legacy_when_opted_in(monkeypatch):
    monkeypatch.setenv("ODYSSEUS_LEGACY_BUILTIN_MCP", "1")
    monkeypatch.delenv("ODYSSEUS_DISABLE_MCP", raising=False)
    builtin_mcp = _load_builtin_mcp(monkeypatch)

    spawned = []
    monkeypatch.setattr(builtin_mcp, "_spawn_bg", lambda coro: (spawned.append(coro), coro.close()))
    monkeypatch.setattr(builtin_mcp.os.path, "exists", lambda _p: True)

    asyncio.run(builtin_mcp.register_builtin_servers(object()))
    # All 4 Python servers + _start_npx_servers (5 tasks).
    assert len(spawned) == 5
