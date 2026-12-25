"""Start and follow the exam on own tasks, see exam_runner.py. In the folder of Odysseus:

    docker compose exec odysseus python -m src.project_threads.exam start
    docker compose exec odysseus python -m src.project_threads.exam status
    docker compose exec odysseus python -m src.project_threads.exam stop

Odysseus itself does the work, so this window can close. The exam goes on after a restart of Odysseus. Start it again to
go on after a stop, or with more rounds to measure more precisely. The screen for this is Progress in Second brain, see
exam_view.py.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from typing import Iterator, Optional

RUNNING, STOPPED, FINISHED = "running", "stopped", "finished"
ROUNDS, MAX_ROUNDS = 1, 20
_PICK_UP_SECONDS = 20


def load_tasks() -> dict:
    with open(os.path.join(os.path.dirname(__file__), "exam_tasks.json"), encoding="utf-8") as handle:
        return json.load(handle)


def _write(path: str, content: dict) -> None:
    """Whoever reads it never sees half a file. Without core.atomic_io, because the command starts as root and that one
    loads all of Odysseus."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.new", "w", encoding="utf-8") as handle:
        json.dump(content, handle)
    os.replace(handle.name, path)


class Files:
    """What the command and Odysseus tell each other."""

    def __init__(self, folder: str) -> None:
        self.folder = folder
        self._order, self._state = os.path.join(folder, "order.json"), os.path.join(folder, "state.json")

    @staticmethod
    def _load(path: str) -> dict:
        try:
            with open(path, encoding="utf-8") as handle:
                content = json.load(handle)
        except (OSError, ValueError):
            return {}
        return content if isinstance(content, dict) else {}

    def give_order(self, order: dict) -> None:
        _write(self._order, order)

    def take_order(self) -> dict:
        order = self._load(self._order)
        try:
            os.remove(self._order)
        except FileNotFoundError:
            pass
        return order

    def has_order(self) -> bool:
        return os.path.exists(self._order)

    def read(self) -> dict:
        return self._load(self._state)

    def write(self, state: dict) -> None:
        _write(self._state, state)

    def put_away(self, state: dict) -> None:
        if state.get("runs"):
            _write(os.path.join(self.folder, "earlier", f"{state['id']}.json"), state)


def usable(state: dict) -> list[str]:
    return [task for task, about in state.get("tasks", {}).items() if not about["problem"]]


def plan(state: dict) -> Iterator[dict]:
    """The runs that are still to do. Every round does all tasks, and both bases go first equally often."""
    done = {(run["task"], run["basis"], run["round"]) for run in state["runs"]}
    names = list(state["about"]["bases"])
    for number in range(1, state["rounds"] + 1):
        for index, task in enumerate(usable(state)):
            for name in names if (number + index) % 2 else reversed(names):
                if (task, name, number) not in done:
                    yield {"task": task, "basis": name, "round": number}


# The result

def _pairs(state: dict) -> dict[str, list[tuple[bool, bool]]]:
    """Per task: if the old and the new basis got it right, only for rounds that both did."""
    found = {(run["task"], run["round"], run["basis"]): run["passed"] for run in state["runs"]}
    result: dict[str, list[tuple[bool, bool]]] = {}
    for task, number, name in found:
        if name == "old" and (task, number, "new") in found:
            result.setdefault(task, []).append((found[task, number, "old"], found[task, number, "new"]))
    return result


def chance(differences: list[int]) -> float:
    """How often a difference this big comes up when both bases are equally good. Per task the names old and new can then
    be swapped without changing anything, so every way to swap them is counted."""
    counts = {0: 1}
    for size in map(abs, filter(None, differences)):
        after: dict[int, int] = {}
        for total, ways in counts.items():
            for new in (total + size, total - size):
                after[new] = after.get(new, 0) + ways
        counts = after
    seen = abs(sum(differences))
    return sum(ways for total, ways in counts.items() if abs(total) >= seen) / sum(counts.values())


def compare(state: dict) -> dict:
    """How often both bases were right in the rounds that both did, and which one is better. That stays empty as long as
    the difference can be luck."""
    pairs = _pairs(state)
    old, new = (sum(pair[side] for items in pairs.values() for pair in items) for side in (0, 1))
    luck = chance([sum(pair[1] - pair[0] for pair in items) for items in pairs.values()])
    is_done = not any(plan(state))
    is_clear = luck <= (0.05 if is_done else 0.01)  # who looks often sees a lucky difference sooner or later
    return {"old": old, "new": new, "count": sum(map(len, pairs.values())), "is_done": is_done,
            "better": ("new" if new > old else "old") if is_clear else "",
            "often": f"{round(luck * 100)}" if luck >= 0.01 else "less than 1"}


def verdict(state: dict) -> str:
    found = compare(state)
    count = found["count"]
    if not count:
        return "Too early to say something."
    numbers = f"Right the first time: old {found['old']} of {count}, new {found['new']} of {count}."
    if found["better"]:
        return (f"{numbers} The {found['better']} basis is better. If both were equally good, a difference like this would come up in "
                f"{found['often']} of 100 exams.")
    if not found["is_done"]:
        return f"{numbers} Too early to say which one is better."
    return f"{numbers} That can be luck, so there is no clear difference. More rounds measure more precisely."


def _time(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60:02} min" if minutes >= 60 else f"{minutes} min" if minutes else "less than a minute"


def _average(runs: list[dict], key: str) -> float:
    return sum(run[key] for run in runs) / len(runs)


def seconds_left(state: dict, left: list[dict]) -> Optional[float]:
    """The work that is still to do, or nothing when there is no run yet to go by."""
    runs = state["runs"]
    by = {name: [run for run in runs if run["basis"] == name] for name in state["about"]["bases"]}
    return sum(_average(by[run["basis"]] or runs, "seconds") for run in left) if runs else None


def standing_still(state: dict, now: float) -> float:
    """For how long nothing changed, when that is strange."""
    here = state.get("now") or {}
    if state["status"] != RUNNING or not here or here["activity"].startswith(("checking", "running", "getting", "copying")):
        return 0
    return now - here["at"] if now - here["at"] > 120 else 0


def report(state: dict, now: Optional[float] = None) -> str:
    if not state:
        return "There is no exam yet."
    if "about" not in state:
        return f"The exam did not start: {state['why'].rstrip('.')}."
    now = time.time() if now is None else now
    names, runs = list(state["about"]["bases"]), state["runs"]
    by = {name: [run for run in runs if run["basis"] == name] for name in names}
    lines = [f"Exam on own tasks with {state['about']['model']}: {state['status']}"]
    if state.get("why"):
        lines.append(state["why"])
    here = state.get("now") or {}
    if state["status"] == RUNNING and here:
        where = f"Task {here['task']}, {here['basis']} basis, round {here['round']}: " if "task" in here else ""
        steps = f", step {here['steps']}, {_time(here['seconds'])}" if "steps" in here else ""
        lines.append(f"Now: {where}{here['activity']}{steps}")
        if still := standing_still(state, now):
            lines.append(f"Nothing changed here for {_time(still)}. Is Odysseus running?")
    left = list(plan(state)) if state["tasks"] else []
    if state["tasks"] and (runs or "task" in here):
        lines.append(f"Runs: {len(runs)} of {len(runs) + len(left)}" + (
            f", about {_time(seconds_left(state, left))} of work left" if runs and left else ""))
    if runs:
        width = max(len(about["title"]) for about in state["tasks"].values())
        lines += ["", f"{'Task':<4} {'':<{width}}  " + "  ".join(f"{name:>7}" for name in names)]
        for task in usable(state):
            cells = []
            for name in names:
                own = [run["passed"] for run in by[name] if run["task"] == task]
                cells.append(f"{f'{sum(own)} of {len(own)}' if own else '-':>7}")
            lines.append(f"{task:<4} {state['tasks'][task]['title']:<{width}}  " + "  ".join(cells))
        lines.append("")
        for name in names:
            own = by[name]
            if own:
                wrong = sum(run["ended"] and not run["tests"] for run in own)
                lines.append(
                    f"{name.capitalize()}: {sum(run['passed'] for run in own)} of {len(own)} right, on average {_time(_average(own, 'seconds'))} and "
                    f"{_average(own, 'steps'):.0f} steps. Said it was done while the tests fail: {wrong}. Did not finish: "
                    f"{sum(not run['ended'] for run in own)}. Questions: {sum(run['questions'] for run in own)}.")
        lines += ["", verdict(state)]
    skipped = [f"{task}, because {about['problem']}" for task, about in state["tasks"].items() if about["problem"]]
    if skipped:
        lines += ["", "Left out: " + "; ".join(skipped)]
    return "\n".join(lines)


# The command

def _become_owner(folder: str) -> None:
    """A command in the container starts as root. Odysseus has another user, and has to be able to change these files."""
    owner = os.stat(folder)
    if hasattr(os, "geteuid") and os.geteuid() == 0 and owner.st_uid:
        os.setgroups([])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)


def main(arguments: list[str], folder: str = "") -> int:
    parser = argparse.ArgumentParser(prog="exam", description="Let the local model do earlier pull requests again and count what is right.")
    parser.add_argument("do", choices=("start", "status", "stop"))
    parser.add_argument("--rounds", type=int, default=ROUNDS, help=f"how often every task is done with each basis, normally {ROUNDS}")
    parser.add_argument("--model", default="", help="a part of the name of a local model, else the one of your last project")
    parser.add_argument("--again", action="store_true", help="forget the runs of before and begin again")
    chosen = parser.parse_args(arguments)
    if not 1 <= chosen.rounds <= MAX_ROUNDS:
        parser.error(f"--rounds must be 1 to {MAX_ROUNDS}")
    if not folder:
        from src.constants import PROJECT_THREADS_DIR as folder
    if not os.path.isdir(folder):
        print("Make a project in Projects first.")
        return 1
    _become_owner(folder)
    files = Files(os.path.join(folder, "exam"))
    if chosen.do != "status":
        files.give_order({"do": chosen.do, "rounds": chosen.rounds, "model": chosen.model, "again": chosen.again})
        for _ in itertools.takewhile(lambda _: files.has_order(), range(_PICK_UP_SECONDS)):
            time.sleep(1)
        if files.has_order():
            files.take_order()
            print("Odysseus did not react. Is it running, with the newest version?")
            return 1
        time.sleep(2)
    print(report(files.read()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
