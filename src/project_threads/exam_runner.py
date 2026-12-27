"""The exam on own tasks: threads that do earlier pull requests of the user again, to measure what helps a model.

The same task is done several times with every basis (see basis.py), one run at a time. The tests of the real pull request
decide, not the model. exam.py starts it and shows the result.

An exam has projects of its own in a store of its own, so the user sees none of it, it learns nothing from the user's
notes and it leaves nothing behind there. The user goes first: an answer of the model stops as soon as the user needs it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import gzip
import json
import logging
import os
import time
from typing import AsyncIterator, Callable, Iterable, Optional

from src import llm_core

from . import basis, git_view, models, web
from .brain import PROMPT as BRAIN_PROMPT, ProjectBrain
from .commands import APPROVE, MODE_NUMBERS, READ_COMMAND_OUTPUT, RUN_COMMAND
from .exam import FINISHED, RUNNING, STOPPED, Files, load_tasks, plan
from .exam_code import ExamCode
from .git_ops import GitError, remove_folder
from .memory import MEMORY_TOOLS, SKILL_TOOLS
from .own_settings import prompt as settings_prompt
from .runner import ModelAway, RunFailed, Runner
from .store import ACTIVE_STATUSES, ASKING, WAITING, Store
from .tools import ASK_TOOLS, READ_TOOLS, SHOW_TOOLS, STEP_TOOLS, WRITE_TOOLS, ToolError, parse_arguments

logger = logging.getLogger(__name__)

BASES = basis.BASES
MAX_SECONDS = 3 * 3600
MAX_QUESTIONS = 5
MAX_PROBLEMS = 5
LOOK_SECONDS = 3
_AWAY_SECONDS = 60
_POLL_SECONDS = 0.5
_SERVER_AWAY = "the model server does not answer"
_ANSWER = "Nobody can answer now. Decide it yourself and go on."
_TESTS = ("\n\nThe tests for this are already in {files}. Some of them fail now. Make them pass, without changing these tests and "
          "without breaking anything else.")
_NO_INTERNET = "There is no internet here, also not for commands. Everything that you need is in the code folder."
_TOOLS = frozenset(tool["function"]["name"] for tool in (
    *READ_TOOLS, *SHOW_TOOLS, *ASK_TOOLS, *MEMORY_TOOLS, *SKILL_TOOLS, *WRITE_TOOLS, *STEP_TOOLS,
    RUN_COMMAND, READ_COMMAND_OUTPUT, git_view.READ_GIT))


class ExamStore(Store):
    def __init__(self, real: Store) -> None:
        self._real = real
        super().__init__(real.folder, "exam-")

    def home_addresses(self) -> list[dict]:
        """There is one list for all commands on this computer, and it belongs to the user."""
        return self._real.home_addresses()


class NoBrain(ProjectBrain):
    """An exam does not look in the second brain of the user, and never writes in it."""

    def hint(self, project: dict, chat: dict, text: str, meta: dict) -> str:
        return ""

    def done(self, chat: dict) -> None:
        pass


class UserFirst(RunFailed):
    """The user needs the model now. The exam asks for this answer again later."""


class ExamRunner(Runner):
    def __init__(self, real: Runner) -> None:
        super().__init__(ExamStore(real.store), real.git, real._resolve_model, context_window=real._context_window,
                         free_space=real._free_space)
        self._real = real
        self._stream = self._politely
        self.dashboard.first = real.dashboard.first
        self.brain = NoBrain(self)
        self.done_check.works_alone = False  # the exam compares two ways of working, without the lock
        self.bases: dict[str, basis.Basis] = {}
        self.waited: dict[str, float] = {}
        self.away: set[str] = set()

    def basis_of(self, chat: dict) -> basis.Basis:
        return self.bases[chat["project_id"]]

    def offered(self, tools: list[dict]) -> list[dict]:
        result = []
        for tool in tools:
            function = tool["function"]
            if function["name"] == "run_command":
                parameters = function["parameters"]
                known = {name: about for name, about in parameters["properties"].items() if name not in ("internet", "home")}
                tool = {**tool, "function": {**function, "parameters": {**parameters, "properties": known}}}
            if function["name"] in _TOOLS:
                result.append(tool)
        return result

    def prompt(self, project: dict, kind: str, can_run: bool, extra: Iterable[str]) -> str:
        left_out = (BRAIN_PROMPT, settings_prompt(kind))
        kept = [part for part in extra if part not in left_out and "save_skill" not in part]
        return super().prompt(project, kind, can_run, kept).replace(web.prompt(), _NO_INTERNET)

    async def _call_tool(self, project, chat, files, web_tools, added, call, made, about) -> tuple[str, bool]:
        name = call["function"]["name"]
        if name not in _TOOLS:
            return f"Error: Tool {name} does not exist here", False
        if name == "run_command":
            try:
                if parse_arguments(call["function"]["arguments"]).get("internet"):
                    return "Error: There is no internet here. Go on without it.", False
            except ToolError:
                pass
        return await super()._call_tool(project, chat, files, web_tools, added, call, made, about)

    def _is_needed(self, url: str) -> bool:
        return self._real.has_work() or url in self.dashboard.first.values() or llm_core.is_local_model_wanted(url)

    async def _give_way(self, chat: dict, target: models.ModelTarget) -> None:
        since = time.monotonic()
        while self._is_needed(target.url) or llm_core.is_local_model_in_use(target.url):
            self.live[chat["id"]].update(activity="waiting, because your own chats go first", text="")
            await asyncio.sleep(_POLL_SECONDS)
        self._has_waited(chat, since)

    async def _politely(self, url: str, model: str, messages: list[dict], **more) -> AsyncIterator[str]:
        """The answer of the model. One answer can take minutes, and the user does not have to wait for that."""
        stream, events = self._real._stream or llm_core.stream_llm, asyncio.Queue()

        async def read() -> None:
            try:
                async for event in stream(url, model, messages, **more):
                    events.put_nowait(event)
                events.put_nowait(None)
            except Exception as exc:
                events.put_nowait(exc)

        reader = asyncio.create_task(read())
        try:
            while True:
                if self._is_needed(url):
                    raise UserFirst("The user needs the model")
                try:
                    event = await asyncio.wait_for(events.get(), _POLL_SECONDS)
                except asyncio.TimeoutError:
                    continue
                if event is None:
                    return
                if isinstance(event, Exception):
                    raise event
                yield event
        finally:
            reader.cancel()
            await asyncio.wait({reader})

    async def _ask(self, project: dict, chat: dict, *request, again: bool = False) -> tuple[str, str, list[dict]]:
        while True:
            since, before = time.monotonic(), self.waited.get(chat["id"], 0)
            try:
                return await super()._ask(project, chat, *request, again=again)
            except UserFirst:
                self.waited[chat["id"]] = before + time.monotonic() - since

    async def _wait_for_model(self, chat: dict, tries: int) -> None:
        since = time.monotonic()
        await super()._wait_for_model(chat, tries)
        self._has_waited(chat, since)

    def _has_waited(self, chat: dict, since: float) -> None:
        self.waited[chat["id"]] = self.waited.get(chat["id"], 0) + time.monotonic() - since

    async def _work(self, project: dict, chat: dict, again: bool = False) -> str:
        try:
            return await super()._work(project, chat, again)
        except (ModelAway, models.ModelUnavailable):
            self.away.add(chat["id"])
            raise

    async def forget(self, project: dict) -> None:
        """Remove everything of one run."""
        for chat in self.store.list_chats(project["id"]):
            await self.stop(chat["id"])
            await self.remove_clone(chat)
            self.waited.pop(chat["id"], None)
            self.away.discard(chat["id"])
        self.store.delete_project(project["id"])
        self.bases.pop(project["id"], None)
        self._slots.pop(project["id"], None)
        for folder in (os.path.join(self.store.folder, "threads", project["id"]), project["repo_path"]):
            await asyncio.to_thread(remove_folder, folder)


class Exam:
    """Runs next to the projects of the user. What it does stands in a file, so it goes on after a restart."""

    def __init__(self, real: Callable[[], Optional[Runner]], folder: str, model_answers: Callable = None) -> None:
        self._real = real
        self._files = Files(folder)
        self._answers = model_answers
        self._task: Optional[asyncio.Task] = None
        self._runner: Optional[ExamRunner] = None
        self._state: dict = {}
        self._looking = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def watch(self) -> None:
        while True:
            try:
                await self.look()
            except Exception:
                logger.warning("Could not look at the exam", exc_info=True)
            await asyncio.sleep(LOOK_SECONDS)

    def state(self) -> dict:
        return self._files.read()

    async def do(self, what: str, rounds: int = 1, model: str = "", again: bool = False) -> None:
        """The same as the command, for the screen."""
        self._files.give_order({"do": what, "rounds": rounds, "model": model, "again": again})
        await self.look()

    def kept(self, task: str, name: str, number: int) -> Optional[dict]:
        """Everything of one run, or nothing when there is no such run."""
        state = self._files.read()
        if not any((run["task"], run["basis"], run["round"]) == (task, name, number) for run in state.get("runs", [])):
            return None
        try:
            with gzip.open(self._kept_file(state, task, name, number), "rt", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, EOFError, ValueError):
            return None

    def _kept_file(self, state: dict, task: str, name: str, number: int) -> str:
        return os.path.join(self._files.folder, "runs", state["id"], f"{task}-{name}-{number}.json.gz")

    async def look(self) -> None:
        async with self._looking:  # the screen and watch() do this too
            await self._look()

    async def _look(self) -> None:
        order = self._files.take_order() if self._files.has_order() else {}
        real = self._real() if order or not self._state else None
        if not self._state:
            self._state = self._files.read()
            if self._state.get("status") == RUNNING and real:
                self._begin(self._state["chosen"])
                self._go(real)
        if order.get("do") == "stop":
            await self.stop()
            if self._state.get("status") == RUNNING:
                self._end(STOPPED, "You stopped it. Start it again to go on.")
        elif order and self.is_running and not order.get("again") and not order.get("model"):
            self._state["rounds"] = max(self._state["rounds"], order["rounds"])
            self._save()
        elif order:
            await self.stop()
            await self._start(real, order)

    async def _start(self, real: Optional[Runner], order: dict) -> None:
        try:
            if real is None:
                raise ToolError("Make a project in Projects first, with a local model for its threads")
            wanted, again = order.get("model", ""), bool(order.get("again"))
            chosen = self._state.get("chosen") if not wanted and not again else None
            self._begin(chosen or await asyncio.to_thread(self._choose_model, real, wanted), order["rounds"], again)
            if self._state.get("status") == FINISHED and not any(plan(self._state)):
                self._end(FINISHED, f"All rounds are done. Start it with --rounds {self._state['rounds'] + 2} to measure more precisely.")
                return
        except (ToolError, models.ModelUnavailable) as exc:
            self._state = {**self._state, "status": STOPPED, "why": str(exc)}
            self._save()
            return
        self._go(real)

    def _begin(self, chosen: dict, rounds: int = 0, again: bool = False) -> None:
        """Go on with the runs of before. Those of another model, basis or task are not comparable, so then it begins again."""
        about = {"model": chosen["model"], "bases": {name: dataclasses.asdict(value) for name, value in BASES.items()},
                 "tasks": [[task["id"], task["base"], task["head"], task["task"]] for task in load_tasks()["tasks"]]}
        rounds = max(rounds, self._state.get("rounds", 0) if not again else 0)
        if again or self._state.get("about") != about:
            self._files.put_away(self._state)
            self._state = {"id": time.strftime("%Y%m%d-%H%M%S"), "started_at": time.time(), "about": about, "tasks": {}, "runs": []}
        self._state.update(chosen=chosen, rounds=rounds)

    def _go(self, real: Runner) -> None:
        self._state.update(status=RUNNING, why="", now={})
        self._save()
        self._task = asyncio.create_task(self._work(real))

    @staticmethod
    def _choose_model(real: Runner, wanted: str) -> dict:
        """The local model that the user works with now, or the one with this name."""
        projects = real.store.all_projects()
        if wanted:
            found = [(owner, item) for owner in dict.fromkeys(project["owner"] for project in projects)
                     for item in models.list_models(owner) if item["where"] == models.LOCAL and wanted.lower() in item["model"].lower()]
            if found:
                owner, item = next((pair for pair in found if pair[1]["model"] == wanted), found[0])
                return {"owner": owner, "endpoint_id": item["endpoint_id"], "model": item["model"]}
            raise ToolError(f"There is no local model with {wanted} in its name")
        for project in projects:
            chosen = {"owner": project["owner"], "endpoint_id": project["thread_endpoint_id"], "model": project["thread_model"]}
            try:
                if real._resolve_model(*chosen.values()).is_local:
                    return chosen
            except models.ModelUnavailable:
                continue
        raise ToolError("Choose a local model for the threads of a project first")

    async def stop(self, seconds: float = 60) -> None:
        """The run that is busy is done again later. Everything before it stays."""
        if self.is_running:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=seconds)

    def _save(self) -> None:
        self._files.write(self._state)

    def _show(self, **now) -> None:
        self._state["now"] = {**now, "at": time.time()}
        self._save()

    def _end(self, status: str, why: str = "") -> None:
        self._state.update(status=status, why=why, now={})
        self._save()

    # The exam itself

    async def _work(self, real: Runner) -> None:
        try:
            if self._runner is None:
                self._runner = ExamRunner(real)
            for project in self._runner.store.all_projects():
                await self._runner.forget(project)  # left behind by a restart
            tasks = load_tasks()
            code = ExamCode(real.git, self._runner.commands.boxes, self._files.folder, os.path.join(real.store.folder, "threads"),
                            tasks["repository"])
            await asyncio.to_thread(code.clean_up)
            self._show(activity="getting the code of the tasks")
            await asyncio.to_thread(code.fetch, tasks["tasks"])
            if not await self._runner.commands.boxes.ready():
                raise ToolError("Commands of threads do not work on this computer now, so no test can run")
            await self._check_tasks(code, tasks["tasks"])
            problems = 0
            while run := next(iter(plan(self._state)), None):
                task = next(item for item in tasks["tasks"] if item["id"] == run["task"])
                await self._wait_until_ready()
                try:
                    result = await self._do(code, task, run)
                except (ToolError, GitError) as exc:  # for example when the container for commands starts again
                    problems += 1
                    if problems >= MAX_PROBLEMS:
                        raise
                    await self._pause(str(exc))
                    continue
                problems = 0
                if result:
                    self._state["runs"].append({**run, **result})
                    self._save()
                else:
                    await self._pause(_SERVER_AWAY)
            await asyncio.to_thread(code.clean_up, everything=True)
            self._end(FINISHED)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not isinstance(exc, (ToolError, GitError)):
                logger.exception("The exam failed")
            self._end(STOPPED, f"{str(exc).rstrip('.') or exc.__class__.__name__}. Start it again to go on.")

    async def _check_tasks(self, code: ExamCode, tasks: list[dict]) -> None:
        for number, task in enumerate(tasks, 1):
            if task["id"] not in self._state["tasks"]:
                self._show(activity=f"checking task {number} of {len(tasks)}")
                self._state["tasks"][task["id"]] = {"title": task["title"], "problem": await code.problem_with(task)}
                self._save()
        if all(item["problem"] for item in self._state["tasks"].values()):
            why = next(iter(self._state["tasks"].values()))["problem"]
            self._state["tasks"] = {}
            raise ToolError(f"None of the tasks works on this computer: {why}")

    async def _pause(self, why: str) -> None:
        self._show(activity=f"waiting, {why}")
        await asyncio.sleep(_AWAY_SECONDS)

    async def _wait_until_ready(self) -> None:
        answers = self._answers
        if answers is None:
            from src.model_reach import model_answers as answers
        while True:
            try:
                target = await asyncio.to_thread(self._runner._resolve_model, *self._state["chosen"].values())
                if not await answers(target.url):
                    why = _SERVER_AWAY
                elif not await self._runner.commands.boxes.ready():
                    why = "commands of threads do not work now"
                else:
                    return
            except models.ModelUnavailable as exc:
                why = str(exc)
            await self._pause(why)

    async def _do(self, code: ExamCode, task: dict, run: dict) -> Optional[dict]:
        """One run. The result is nothing when the model server went away, because that says nothing about the model."""
        runner, chosen = self._runner, self._state["chosen"]
        self._show(**run, activity="copying the code")
        start = await asyncio.to_thread(code.make_start, task)
        project = runner.store.create_project(chosen["owner"], "Odysseus", start, "main", thread_endpoint_id=chosen["endpoint_id"],
                                              thread_model=chosen["model"])
        try:
            runner.store.update_project(project["id"], commands_on=1, commands_ask=MODE_NUMBERS[APPROVE])
            runner.bases[project["id"]] = BASES[run["basis"]]
            since = time.monotonic()
            chat = runner.start_thread(runner.store.get_project(project["id"]), task["title"],
                                       task["task"] + _TESTS.format(files=" and ".join(task["tests"])))
            questions, too_long = await self._follow(chat["id"], run, since)
            seconds = round(time.monotonic() - since - runner.waited.get(chat["id"], 0))
            if chat["id"] in runner.away:
                return None
            chat = runner.store.get_chat(chat["id"])
            self._show(**run, activity="running the tests on its work")
            changed = bool(chat["base_commit"]) and chat["head_commit"] != chat["base_commit"]
            grade = await code.grade(task, runner.git.git_folder(runner.clone_path(chat)), chat["head_commit"]) if changed else {
                "passed": False, "code": None, "why": "", "count": "", "text": "Nothing was changed."}
            ended = chat["status"] == "done"
            result = {
                "passed": grade["passed"] and ended, "ended": ended, "tests": grade["passed"], "count": grade["count"], "seconds": seconds,
                "questions": questions, "why": "it took too long" if too_long else "" if ended else chat["error"] or "it kept asking",
                "at": time.time(), **self._numbers(chat)}
            await asyncio.to_thread(self._keep, chat, run, result, grade)
            return result
        finally:
            await asyncio.shield(runner.forget(project))

    async def _follow(self, chat_id: str, run: dict, since: float) -> tuple[int, bool]:
        """Until the thread stops. Returns how many questions it had, and if it was stopped because it took too long."""
        runner, questions, shown = self._runner, 0, 0.0
        while True:
            chat = runner.store.get_chat(chat_id)
            if chat["status"] in (ASKING, WAITING) and not runner.is_working(chat_id):
                questions += 1
                if questions > MAX_QUESTIONS:
                    return questions, False
                runner.send(chat_id, _ANSWER)
            elif chat["status"] not in ACTIVE_STATUSES and not runner.is_working(chat_id):
                return questions, False
            busy = time.monotonic() - since - runner.waited.get(chat_id, 0)
            if busy > MAX_SECONDS:
                await runner.stop(chat_id)
                return questions, True
            if time.monotonic() - shown > 10:
                shown = time.monotonic()
                live = runner.live.get(chat_id) or {}
                self._show(**run, activity=live.get("activity", ""), seconds=round(busy), steps=self._numbers(chat)["steps"])
            await asyncio.sleep(_POLL_SECONDS)

    def _numbers(self, chat: dict) -> dict:
        asked = [item for item in self._runner.store.list_log(chat["project_id"], chat["id"], limit=5_000) if item["kind"] == "model" and item["ok"]]
        return {"steps": len(asked), **{name: sum(item["data"].get(name) or 0 for item in asked) for name in ("tokens_in", "tokens_out")}}

    def _keep(self, chat: dict, run: dict, result: dict, grade: dict) -> None:
        """The whole conversation with its result, to learn from what went wrong."""
        store = self._runner.store
        try:
            changes = self._runner.git.changes(self._runner.clone_path(chat), chat["base_commit"])["diff"] if chat["base_commit"] else ""
        except GitError as exc:
            changes = f"[{exc}]"
        path = self._kept_file(self._state, run["task"], run["basis"], run["round"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump({
                **run, "result": result, "tests": grade["text"], "changes": changes, "messages": store.list_messages(chat["id"]),
                "log": list(reversed(store.list_log(chat["project_id"], chat["id"], limit=5_000)))}, handle, ensure_ascii=False, indent=1)
