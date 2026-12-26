"""Where the time of a thread goes: waiting, reading, thinking, writing, the tools and the checker.

llama.cpp says with each answer how much of the chat it read, how much of it was still in its memory, and how fast it read and
wrote. A "full re-read" is a step where it read most of the chat again although only a little was added. That takes minutes in a
long chat, so the screen counts them.
"""
from __future__ import annotations

import time
from typing import Optional

from src.model_context import estimate_text_tokens

MODEL, RECAP, TOOL, CHECK, WAIT = "model", "recap", "tool", "check", "wait"
_LONG_CHAT = 4_000  # reading less than this takes no time worth a word
_MOST, _LITTLE = 0.5, 0.2
TRIMMED, LOST = "trimmed", "lost"


class Meter:
    """The time of one answer of the model."""

    def __init__(self) -> None:
        self._began = time.monotonic()
        self._read_at = self._first = self._last_thought = self._thoughts_from = 0.0
        self._thoughts = ""

    def reading(self) -> None:
        self._read_at = self._read_at or time.monotonic()

    def said(self, text: str, is_thought: bool) -> None:
        now = time.monotonic()
        self._first = self._first or now
        if is_thought:
            self._thoughts_from = self._thoughts_from or now
            self._last_thought = now
            self._thoughts += text

    def result(self, usage: dict) -> dict:
        """The seconds of each part. What the server measured itself wins over the clock here."""
        now = time.monotonic()
        total, first = now - self._began, self._first or now
        if "read_ms" in usage and "write_ms" in usage:
            read = min(total, usage["read_ms"] / 1000)
            made = min(total - read, usage["write_ms"] / 1000)
        else:
            read, made = first - self._read_at if self._read_at else 0.0, now - first
        share = min(1.0, (self._last_thought - self._thoughts_from) / (now - first)) if self._thoughts and now > first else 0.0
        out = usage.get("output_tokens") or 0
        found = {"wait": max(0.0, total - read - made), "read": read, "think": made * share, "write": made * (1 - share)}
        return {**{key: round(value, 2) for key, value in found.items()}, "out": out,
                # llama.cpp does not count the thoughts apart, so this comes from their length.
                "thoughts": min(out, estimate_text_tokens(self._thoughts)) if out else estimate_text_tokens(self._thoughts),
                "tokens_read": usage.get("read_tokens"), "reused": usage.get("reused_tokens"),
                "read_speed": usage.get("prefill_tps"), "write_speed": usage.get("gen_tps")}


def again(before: Optional[dict], now: dict) -> str:
    """Why this step was a full re-read, or '' when it was none. `before` is the step before it with the same model."""
    if not before or now["tokens_read"] is None or before.get("tokens_read") is None:
        return ""
    total, earlier = (step["tokens_read"] + (step["reused"] or 0) for step in (now, before))
    if total < _LONG_CHAT or now["tokens_read"] < total * _MOST or total - earlier - before["out"] > total * _LITTLE:
        return ""
    return TRIMMED if total < earlier else LOST


def summary(rows: list[dict]) -> dict:
    """The seconds of each part and the full re-reads of one chat."""
    parts = dict.fromkeys(("wait", "read", "think", "write", "recap", "tools", "check"), 0.0)
    tokens = dict.fromkeys(("tokens_read", "reused", "out", "thoughts"), 0)
    speeds: dict[str, list[tuple[float, float]]] = {"read": [], "write": []}
    tools: dict[str, dict] = {}
    rereads = []
    for row in rows:
        kind, data = row["kind"], row["data"]
        if kind == MODEL:
            for key in ("wait", "read", "think", "write"):
                parts[key] += data[key]
            for key in tokens:
                tokens[key] += data[key] or 0
            for key, count in (("read", data["tokens_read"]), ("write", data["out"])):
                if data[f"{key}_speed"] and count:
                    speeds[key].append((count, count / data[f"{key}_speed"]))
            if data.get("again"):
                rereads.append({"step": row["step"], "at": row["created_at"], "why": data["again"], "tokens": data["tokens_read"],
                                "seconds": data["read"]})
        else:
            parts[{TOOL: "tools", CHECK: "check", RECAP: "recap"}.get(kind, "wait")] += row["seconds"]
        if kind == TOOL:
            tool = tools.setdefault(data["name"], {"name": data["name"], "count": 0, "seconds": 0.0})
            tool["count"] += 1
            tool["seconds"] += row["seconds"]
    return {"parts": {key: round(value, 1) for key, value in parts.items()}, "steps": sum(row["kind"] == MODEL for row in rows),
            "tokens": tokens, "rereads": rereads,
            "speeds": {key: round(sum(count for count, _ in found) / sum(seconds for _, seconds in found), 1) if found else None
                       for key, found in speeds.items()},
            "tools": sorted(({**tool, "seconds": round(tool["seconds"], 1)} for tool in tools.values()), key=lambda tool: -tool["seconds"])}
