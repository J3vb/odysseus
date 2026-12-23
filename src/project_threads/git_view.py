"""The main chat looks in git by itself: what happened, what changed, and the work of one thread. It can only read.

The output stays short, because everything the main chat reads stays in its conversation."""
from __future__ import annotations

import os
import re
from typing import Any, Iterable, Optional

from .git_ops import Git, GitError
from .store import hide_keys
from .tools import ToolError, _is_blocked_name, _schema, _text

TOOL = "read_git"
KINDS = ("log", "status", "diff", "commit")
_COMMITS = 10
_MOST_COMMITS = 30
_FILES = 30
_PATCH_FILES = 40
_PATCH_CHARS = 6_000
_LINE_CHARS = 240
# No colon: `commit:file` would read a file around the rules for paths. No minus in front: that is an option.
_NAME = r"[\w@][\w./@^~+-]*"
_COMMIT = re.compile(_NAME)
_RANGE = re.compile(rf"({_NAME}?)(\.\.\.?)({_NAME})")
_SAFE = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
_READ_ONLY = {"GIT_OPTIONAL_LOCKS": "0"}

READ_GIT = _schema(TOOL, "Look in git without starting a thread. You can only read. log: the latest commits. status: the branch and "
                   "files that are not committed. diff: what changed. commit: one commit with its changes. The output is short. Give a "
                   "path to see more of one file.", {
    "what": {"type": "string", "enum": list(KINDS)},
    "commit": _text("A commit or branch. For diff and log also a range such as main..custom"),
    "path": _text("Only this file or folder"),
    "thread_id": _text("Look at the work of this thread, which is not in the code folder before it is merged"),
    "count": {"type": "integer", "description": f"Number of commits in the log, {_COMMITS} when empty, at most {_MOST_COMMITS}"}},
    ("what",))


def _count(value: Any) -> int:
    try:
        return max(1, min(int(value or _COMMITS), _MOST_COMMITS))
    except (TypeError, ValueError) as exc:
        raise ToolError("count must be a number") from exc


def _words(arguments: dict, key: str) -> str:
    value = arguments.get(key) or ""
    if not isinstance(value, str) or "\0" in value:
        raise ToolError(f"{key} must be text")
    return value.strip()


class GitView:
    """One look in one folder. `base` is where the thread began, when this is the copy of a thread."""

    def __init__(self, git: Git, folder: str, base: str = "", known: Iterable[str] = ()) -> None:
        self._git, self._folder, self._base, self._known = git, folder, base, tuple(known)

    def read(self, arguments: dict) -> str:
        what = _words(arguments, "what").lower()
        what = {"show": "commit"}.get(what, what)
        if what not in KINDS:
            raise ToolError(f"what must be one of: {', '.join(KINDS)}")
        path = self._path(_words(arguments, "path"))
        commit = _words(arguments, "commit")
        if what == "log":
            result = self._log(commit, path, _count(arguments.get("count")))
        elif what == "status":
            result = self._status()
        elif what == "diff":
            result = self._changes(["diff"], self._spec(commit), path)
        else:
            result = self._commit(commit, path)
        return hide_keys(result, self._known)

    def _run(self, *args: str) -> str:
        return self._git.run(self._folder, "-c", "core.quotepath=false", *args, extra_env=_READ_ONLY).stdout

    @staticmethod
    def _path(path: str) -> str:
        path = os.path.normpath(path).replace(os.sep, "/") if path else ""
        if path in ("", "."):
            return ""
        if path.startswith(("/", "../")) or path == "..":
            raise ToolError("path must be inside the code folder")
        if _is_blocked_name(path):
            raise ToolError(f"{path} is protected")
        return path

    def _find(self, name: str) -> str:
        """The full number of a commit. From here on no text of the model goes to git."""
        if _COMMIT.fullmatch(name):
            try:
                return self._git.out(self._folder, "rev-parse", "--verify", "-q", f"{name}^{{commit}}")
            except GitError:
                pass
        raise ToolError(f"{name[:80]} is not a commit or branch here. Look in the log first.")

    def _range(self, text: str) -> Optional[str]:
        found = _RANGE.fullmatch(text)
        return f"{self._find(found[1] or 'HEAD')}{found[2]}{self._find(found[3] or 'HEAD')}" if found else None

    def _spec(self, commit: str) -> str:
        """What a diff compares. Without a choice: the whole work of a thread, or what is not committed yet."""
        if not commit:
            return f"{self._base}..HEAD" if self._base else "HEAD"
        return self._range(commit) or self._find(commit)

    def _log(self, commit: str, path: str, count: int) -> str:
        spec = (self._range(commit) or self._find(commit)) if commit else f"{self._base}..HEAD" if self._base else "HEAD"
        lines = self._run("log", "--no-color", f"--max-count={count + 1}", "--date=format:%Y-%m-%d %H:%M",
                          "--format=%h %ad %an: %s", spec, "--", *([path] if path else [])).splitlines()
        more = ["[there are older commits]"] if len(lines) > count else []
        return "\n".join([line[:_LINE_CHARS] for line in lines[:count]] + more) or "[no commits]"

    def _status(self) -> str:
        head, *files = self._run("status", "--short", "--branch", "--no-renames").splitlines()
        files = [line for line in files if not _is_blocked_name(line[3:].strip('"'))]
        shown = files[:_FILES] + ([f"[{len(files) - _FILES} more files]"] if len(files) > _FILES else [])
        return "\n".join([f"Branch: {head.removeprefix('## ')}", f"Last commit: {self._log('HEAD', '', 1).splitlines()[0]}",
                          "Not committed:" if files else "Everything is committed.", *shown])

    def _commit(self, commit: str, path: str) -> str:
        number = self._find(commit or "HEAD")
        head = self._run("log", "--no-color", "--max-count=1", "--date=format:%Y-%m-%d %H:%M", "--format=%h %ad %an%n%B", number).strip()
        # A merge shows what it brought into the branch.
        return f"{head[:1500]}\n\n{self._changes(['show', '--format=', '-m', '--first-parent'], number, path)}"

    def _changes(self, command: list[str], spec: str, path: str) -> str:
        """Which files changed, and then the start of the changes themselves."""
        files = []
        for line in self._run(*command, *_SAFE, "--numstat", "-z", spec, "--", *([path] if path else [])).split("\0"):
            if line.count("\t") >= 2:
                added, removed, name = line.lstrip("\n").split("\t", 2)
                files.append((name, f"{name} (not text)" if added == "-" else f"{name} +{added} -{removed}"))
        hidden = len(files)
        files = [item for item in files if not _is_blocked_name(item[0])]
        hidden -= len(files)
        notes = [f"[{hidden} protected files left out]"] if hidden else []
        if not files:
            return "\n".join(["[no changes]", *notes])
        listed = [text for _, text in files[:_FILES]] + ([f"[{len(files) - _FILES} more files]"] if len(files) > _FILES else [])
        patch = self._run(*command, *_SAFE, spec, "--", *(name for name, _ in files[:_PATCH_FILES])).strip()
        patch = "\n".join(line if len(line) <= _LINE_CHARS else line[:_LINE_CHARS] + " [...]" for line in patch.split("\n"))
        if len(patch) > _PATCH_CHARS or len(files) > _PATCH_FILES:
            patch = patch[:_PATCH_CHARS] + "\n[cut off. Give the path of one file to see more of it.]"
        return "\n".join([f"Changed files: {len(files)}", *listed, *notes, "", patch])
