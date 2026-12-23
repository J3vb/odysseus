"""More than one code folder in a project. A thread works in one of them, the main chat reads them all."""
from __future__ import annotations

import copy
import os
from typing import Any

from .tools import FileTools, ToolError, _cut


def named(folders: list[dict]) -> dict[str, dict]:
    """The folders by a name that a person knows: the last part of the path, with a number when it is taken."""
    result: dict[str, dict] = {}
    for folder in folders:
        name = start = os.path.basename(folder["repo_path"].rstrip("/")) or "code"
        number = 2
        while name.casefold() in [known.casefold() for known in result]:
            name = f"{start}-{number}"
            number += 1
        result[name] = folder
    return result


def pick(folders: list[dict], wanted: Any) -> dict:
    """The folder that the main chat means. It has to choose when there is more than one."""
    if len(folders) == 1:
        return folders[0]
    names = named(folders)
    text = str(wanted or "").strip().rstrip("/").casefold()
    found = next((folder for name, folder in names.items() if text == name.casefold()), None)
    if found is None:
        raise ToolError(f"Say which code folder you mean. folder must be one of: {', '.join(names)}")
    return found


def with_folder(schemas: list[dict], folders: list[dict]) -> list[dict]:
    """The tools that start threads also ask for a folder when there is a choice."""
    if len(folders) == 1:
        return schemas
    choice = {"type": "string", "enum": list(named(folders)), "description": "The code folder that the thread works in"}
    result = copy.deepcopy(schemas)
    for schema in result:
        function = schema["function"]
        spot = function["parameters"] if function["name"] == "start_thread" else \
            function["parameters"]["properties"]["threads"]["items"] if function["name"] == "suggest_threads" else None
        if function["name"] == "read_git":
            function["parameters"]["properties"]["folder"] = {**choice, "description": "The code folder to look in. Not needed with thread_id."}
        if spot:
            spot["properties"]["folder"] = choice
            spot["required"] = [*spot["required"], "folder"]
    return result


def prompt_main(folders: list[dict]) -> str:
    lines = []
    for name, folder in named(folders).items():
        way = "" if not folder["github_repo"] else ", threads send their work to GitHub as a pull request" + (
            " that merges by itself with green tests" if folder["auto_merge"] else "")
        lines.append(f"- {name}: branch {folder['base_branch']}{way or ', the user merges by hand'}")
    return ("This project has more than one code folder. In list_files, read_file and search_files every path starts with the "
            "name of a folder. A thread sees and changes only the folder that you give it, with paths that start inside that "
            "folder. Work in two folders needs two threads.\n" + "\n".join(lines))


def prompt_thread(folders: list[dict], own_id: str) -> str:
    names = named(folders)
    own = next((name for name, folder in names.items() if folder["folder"] == own_id), "")
    others = ", ".join(name for name in names if name != own)
    return (f"You work in the code folder {own}. " if own else "") + (
        f"The project has more code folders that you cannot see or change: {others}. Say so when the task needs one of them.")


class ManyFolders:
    """Read tools over all code folders. The first part of a path is the name of the folder."""

    def __init__(self, tools: dict[str, FileTools]) -> None:
        self._tools = tools
        self.names = next(iter(tools.values())).names

    def _split(self, path: Any) -> tuple[str, str]:
        if not isinstance(path, str):
            raise ToolError("path must be text")
        start, _, rest = path.strip().removeprefix("./").lstrip("/").partition("/")
        name = next((name for name in self._tools if name.casefold() == start.casefold()), "")
        if start not in ("", ".") and not name:
            raise ToolError(f"Start the path with the name of a code folder: {', '.join(self._tools)}")
        return name, rest

    def call(self, name: str, arguments: dict) -> str:
        folder, rest = self._split(arguments.get("path", ""))
        if folder:
            return f"[In {folder}]\n" + self._tools[folder].call(name, {**arguments, "path": rest})
        if name == "list_files" and not arguments.get("recursive"):
            return "\n".join(f"{item}/" for item in self._tools)
        if name == "read_file":
            raise ToolError(f"Start the path with the name of a code folder: {', '.join(self._tools)}")
        return _cut("\n\n".join(f"[In {item}]\n" + tools.call(name, {**arguments, "path": ""}) for item, tools in self._tools.items()))

    def load_shown(self, name: str, content: str = "", path: str = "") -> tuple[str, str, bytes]:
        folder, rest = self._split(path)
        return self._tools[folder or next(iter(self._tools))].load_shown(name, content, rest)
