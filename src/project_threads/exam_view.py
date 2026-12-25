"""The exam on own tasks as the screen shows it: static/js/brainProgress.js. See exam.py for the exam itself."""
from __future__ import annotations

import json
from typing import Optional

from .exam import MAX_ROUNDS, RUNNING, compare, plan, seconds_left, standing_still, usable

MAX_TEXT = 60_000
_MAX_ABOUT = 300
_FOR_THE_COMMAND = " Start it again to go on."


def _average(runs: list[dict], key: str) -> float:
    return sum(run[key] for run in runs) / len(runs)


def _numbers(runs: list[dict]) -> Optional[dict]:
    if not runs:
        return None
    return {"seconds": _average(runs, "seconds"), "total_seconds": sum(run["seconds"] for run in runs),
            "steps": round(_average(runs, "steps")),
            "said_done": sum(run["ended"] and not run["tests"] for run in runs), "unfinished": sum(not run["ended"] for run in runs),
            "questions": sum(run["questions"] for run in runs)}


def shown(state: dict, now: float) -> Optional[dict]:
    """Nothing when there was no exam yet."""
    if not state:
        return None
    if "about" not in state:
        return {"status": "failed", "why": state["why"]}
    names, runs, here = list(state["about"]["bases"]), state["runs"], state.get("now") or {}
    left = list(plan(state))
    found = {(run["task"], run["basis"], run["round"]): run["passed"] for run in runs}
    is_running = state["status"] == RUNNING
    return {
        "status": state["status"], "why": state.get("why", "").removesuffix(_FOR_THE_COMMAND), "model": state["about"]["model"],
        "rounds": state["rounds"], "can_add_rounds": state["rounds"] + 2 <= MAX_ROUNDS,
        "done": len(runs), "total": len(runs) + len(left), "seconds_left": seconds_left(state, left) if left else None,
        "now": {**here, "still": standing_still(state, now)} if is_running and here else None,
        "tasks": [{"id": task, "title": state["tasks"][task]["title"],
                   "runs": {name: [found.get((task, name, number)) for number in range(1, state["rounds"] + 1)] for name in names}}
                  for task in usable(state)],
        "left_out": [{"title": about["title"], "why": about["problem"]} for about in state["tasks"].values() if about["problem"]],
        "numbers": {name: _numbers([run for run in runs if run["basis"] == name]) for name in names},
        "result": compare(state)}


def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]}\n[The rest is left out here]"


def _about(call: dict) -> str:
    """What a tool was used on, in one line."""
    try:
        given = json.loads(call["function"]["arguments"])
    except ValueError:
        return ""
    if not isinstance(given, dict):
        return ""
    value = next((given[key] for key in ("command", "path", "text", "query", "question", "name") if isinstance(given.get(key), str)), "")
    return " ".join(value.split())[:_MAX_ABOUT]


def run_shown(kept: dict) -> dict:
    """One run to read: what the model said and did, what the tests say and what it changed."""
    steps = []
    for message in kept["messages"]:
        if message["role"] != "assistant":
            continue
        calls = message["meta"].get("tool_calls") or []
        steps.append({"text": _cut(message["content"]), "did": [{"tool": call["function"]["name"], "on": _about(call)} for call in calls]})
    result = kept["result"]
    return {"result": {key: result[key] for key in ("passed", "ended", "tests", "count", "seconds", "steps", "questions", "why")},
            "task": _cut(next((message["content"] for message in kept["messages"] if message["role"] == "user"), "")),
            "steps": steps, "tests": _cut(kept["tests"]), "changes": _cut(kept["changes"])}
