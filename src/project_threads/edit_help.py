"""Tell a model what is wrong with its change: a text that is not there, or a file that cannot be read any more."""
from __future__ import annotations

import difflib
import os
import shlex
from collections import Counter

from .commands import OFFLINE, Boxes, Output
from .tools import ToolError

_MAX_LINES = 20_000
_MAX_SHOWN = 60
_MAX_PLACES = 10
_AROUND = 2
_CHECK_SECONDS = 60
_WRONG = 3
_MAX_PROBLEM = 600

_KINDS = {".py": "py", ".json": "json", ".sh": "sh", ".js": "js", ".mjs": "mjs", ".cjs": "cjs"}
# These may hold comments, which plain JSON may not.
_LOOSE_JSON = ("tsconfig", "jsconfig", "devcontainer", ".eslintrc")

# Runs in the container for commands, like everything else that a model wrote.
_CHECK = f"""
import ast, json, os, re, subprocess, sys, tempfile, warnings
name, kind = sys.argv[1:]
warnings.simplefilter("ignore")

def wrong(line, text):
    print(f"line {{line}}: {{text}}" if line else text)
    sys.exit({_WRONG})

with open(name, "rb") as file:
    data = file.read()
if kind == "py":
    try:
        ast.parse(data)
    except SyntaxError as error:
        wrong(error.lineno, error.msg + (f"\\n{{error.text.rstrip()}}" if error.text else ""))
elif kind == "json":
    try:
        json.loads(data)
    except ValueError as error:
        wrong(0, str(error))
elif kind == "sh":
    result = subprocess.run(["bash", "-n", name], capture_output=True, text=True)
    if result.returncode:
        wrong(0, result.stderr)
else:
    problems = []
    for ending in ("cjs", "mjs") if kind == "js" else (kind,):
        with tempfile.TemporaryDirectory() as folder:
            copy = os.path.join(folder, "copy." + ending)
            with open(copy, "wb") as file:
                file.write(data)
            result = subprocess.run(["node", "--check", copy], capture_output=True, text=True)
        if result.returncode == 0:
            sys.exit(0)
        problems.append(result.stderr)
    text = problems[-1] if re.search(rb"^\\s*(import|export)\\b", data, re.M) else problems[0]
    place = re.search(r"copy\\.[cm]js:(\\d+)\\n(.*)", text)
    problem = re.search(r"^\\w*Error: .*", text, re.M)
    if place and problem:
        wrong(place[1], problem[0] + "\\n" + place[2])
"""


def explain(content: str, wanted: str, found: int) -> str:
    """Why old_text of edit_file did not work, and what does."""
    return _places_of(content, wanted) if found else _closest(content, wanted)


def _places_of(content: str, wanted: str) -> str:
    lines, start = [], content.find(wanted)
    while start >= 0 and len(lines) <= _MAX_PLACES:
        lines.append(str(content.count("\n", 0, start) + 1))
        start = content.find(wanted, start + len(wanted))
    more = " and more" if len(lines) > _MAX_PLACES else ""
    return (f"It starts at lines {', '.join(lines[:_MAX_PLACES])}{more}. Take the lines around the one you mean along, so that the text "
            "is there exactly once.")


def _start_of(lines: list[str], wanted: list[str]) -> int | None:
    """The line where the wanted text probably begins. Lines that are the same decide, otherwise the one that looks most like it."""
    where: dict[str, list[int]] = {}
    for index, line in enumerate(lines):
        where.setdefault(line, []).append(index)
    votes = Counter(index - offset for offset, line in enumerate(wanted) if line for index in where.get(line, [])[:200])
    if votes:
        most = max(votes.values())
        return min(start for start, count in votes.items() if count == most)
    longest = max(wanted, key=len)
    close = difflib.get_close_matches(longest, [line for line in where if line], n=1, cutoff=0.6)
    return where[close[0]][0] - wanted.index(longest) if close else None


def _closest(content: str, wanted: str) -> str:
    """Show the model what is really there, when the text that it wants to replace does not exist."""
    lines, asked = content.splitlines(), wanted.strip("\r\n").splitlines()
    if not asked or not wanted.strip() or len(lines) > _MAX_LINES:
        return ""
    bare, asked = [line.strip() for line in lines], [line.strip() for line in asked]
    start = _start_of(bare, asked)
    if start is None:
        return "Nothing in the file looks like it. Read the file again first."
    if bare[max(0, start):start + len(asked)] == asked:
        first, last = start, start + len(asked)
        why = "Only the white space is different"
    else:
        first, last = max(0, start - _AROUND), min(len(lines), start + len(asked) + _AROUND)
        why = "This is what looks most like it"
    last = min(last, first + _MAX_SHOWN)
    text = "\n".join(lines[first:last])
    return f"{why}. Lines {first + 1}-{last} are now:\n{text}"


def _kind(path: str) -> str:
    name = os.path.basename(path).lower()
    kind = _KINDS.get(os.path.splitext(name)[1], "")
    return "" if kind == "json" and name.startswith(_LOOSE_JSON) else kind


async def problem_in(boxes: Boxes, folder: str, path: str) -> str:
    """Why a program cannot read this file, or '' when it can or when that cannot be checked here."""
    kind = _kind(path)
    if not kind:
        return ""
    output = Output()
    command = shlex.join(["python3", "-I", "-c", _CHECK, path, kind])
    try:
        code, _ = await boxes.run(folder, command, OFFLINE, _CHECK_SECONDS, output.add)
    except ToolError:
        return ""
    if code != _WRONG:
        return ""
    return (f" But it cannot be read any more, repair this first. {output.text().strip()[:_MAX_PROBLEM]}")
