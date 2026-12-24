"""The code of the exam on own tasks: where a run starts from, and the tests that decide if its work is right.

Every task is a pull request of the user that is merged already. A run starts from the code of just before it, with the
tests of that pull request. The solution itself never comes near the model: it stays in a folder that no command of a
thread can read.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import uuid

from .commands import OFFLINE, Boxes, Output
from .git_ops import Git, remove_folder

GRADE_MINUTES = 20
_KEPT_CHARS = 6_000
# What decides how the tests run. The versions of the pull request go over what the model made of them.
_FOR_TESTS = ("tests", "conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "setup.cfg", "tox.ini")
_COUNT = re.compile(r"^=*\s*((?:\d+ \w+(?:, )?)+) in [\d.]+s", re.M)
_WARNINGS = re.compile(r"(, )?\d+ warnings?(, )?")


class ExamCode:
    def __init__(self, git: Git, boxes: Boxes, folder: str, threads: str, repository: str) -> None:
        self._git = git
        self._boxes = boxes
        self._source = os.path.join(folder, "source.git")
        self._starts = os.path.join(folder, "start")
        self._threads = threads
        self._repository = repository

    def fetch(self, tasks: list[dict]) -> None:
        """Get the commits of the tasks from GitHub, each without its history."""
        if not os.path.isdir(self._source):
            os.makedirs(self._source)
            self._git.run(self._source, "init", "-q", "--bare")
        missing = [commit for task in tasks for commit in (task["base"], task["head"]) if not self._git.has_commit(self._source, commit)]
        if missing:
            self._git.fetch_commits(self._source, self._repository, missing)

    def clean_up(self, everything: bool = False) -> None:
        """Remove what a restart left behind, or at the end also the code of the tasks."""
        for folder in (self._starts, os.path.join(self._threads, "exam"), *([self._source] if everything else [])):
            if os.path.lexists(folder):
                remove_folder(folder)

    def _lay_out(self, folder: str, git_folder: str, commit: str, *names: str) -> None:
        """Put files of a commit in a folder, without a trace of where they come from."""
        index = f"{folder}.index"
        try:
            self._git.run(folder, "checkout", "-q", "-f", commit, "--", *(names or (".",)),
                          extra_env={"GIT_DIR": git_folder, "GIT_WORK_TREE": folder, "GIT_INDEX_FILE": index})
        finally:
            for left in (index, f"{index}.lock"):
                if os.path.exists(left):
                    os.remove(left)

    def make_start(self, task: dict) -> str:
        """A code folder with one commit: the code of before the pull request, and its new tests."""
        folder = os.path.join(self._starts, uuid.uuid4().hex)
        os.makedirs(folder)
        self._lay_out(folder, self._source, task["base"])
        self._lay_out(folder, self._source, task["head"], *task["tests"])
        self._git.run(folder, "init", "-q", "-b", "main")
        self._git.run(folder, "add", "-A", "-f")
        self._git.run(folder, "commit", "-q", "-m", "Start")
        return folder

    def _make_graded(self, folder: str, task: dict, git_folder: str, commit: str) -> None:
        os.makedirs(folder)
        self._lay_out(folder, git_folder, commit)
        for name in _FOR_TESTS:
            if os.path.lexists(os.path.join(folder, name)):
                remove_folder(os.path.join(folder, name))
        real = self._git.out(self._source, "ls-tree", "--name-only", task["head"], "--", *_FOR_TESTS).splitlines()
        self._lay_out(folder, self._source, task["head"], *real)

    async def grade(self, task: dict, git_folder: str = "", commit: str = "", tries: int = 2) -> dict:
        """Run the tests of the pull request on this work, or on the solution of the task itself."""
        place = f"exam/{uuid.uuid4().hex}"
        folder = os.path.join(self._threads, place, "repo")
        try:
            await asyncio.to_thread(self._make_graded, folder, task, git_folder or self._source, commit or task["head"])
            command = shlex.join(["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *task["tests"]])
            result: dict = {}
            for _ in range(tries):  # a test that depends on the clock can fail once on a busy computer
                output = Output()
                code, why = await self._boxes.run(place, command, OFFLINE, GRADE_MINUTES * 60, output.add)
                text = output.text()
                count = _COUNT.findall(text)
                result = {"passed": code == 0 and not why, "code": code, "why": why, "count": _WARNINGS.sub("", count[-1]).strip() if count else "",
                          "text": text[-_KEPT_CHARS:]}
                if result["passed"]:
                    break
            return result
        finally:
            await asyncio.to_thread(remove_folder, os.path.dirname(folder))

    async def problem_with(self, task: dict) -> str:
        """Why a task says nothing on this computer, or ''. Its tests have to fail at the start and pass on the solution."""
        solution = await self.grade(task)
        if not solution["passed"]:
            return f"the tests do not pass on the solution here ({solution['count'] or solution['why'] or solution['code']})"
        start = await self.grade(task, self._source, task["base"], tries=1)
        if start["passed"] or start["why"]:
            return "the tests already pass at the start" if start["passed"] else f"the tests did not end at the start ({start['why']})"
        return ""
