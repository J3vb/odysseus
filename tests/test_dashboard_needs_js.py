"""The words on the dashboard about what waits for the user."""

import json
from pathlib import Path

import pytest

from src.project_threads import dashboard
from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "dashboard.js"
# What the page takes from its other files.
AROUND = """
const MODULES = [], CLAUDE_SOURCE = {}, REFRESH_MS = 0;
const many = (count, one, more) => `${count} ${count === 1 ? one : more}`;
const whyReady = pull => `why ${pull}`;
"""


def words(*items):
    lines = [line for line in SOURCE.read_text(encoding="utf-8").splitlines() if not line.startswith("import ") and line != "init();"]
    source = "\n".join(lines)
    return run(f"{AROUND}\n{source}\nconsole.log(JSON.stringify(needText({json.dumps(items)})));")


def item(kind, **more):
    return {"kind": kind, "title": "Prices", "is_main": False, "pull": "", **more}


def test_a_thread_that_is_stuck_says_why():
    assert words(item("stuck", pull="conflict")) == "why conflict"
    assert words(item("ready", pull="green")) == "why green"
    assert words(item("stuck"), item("ready"), item("stuck")) == "1 thread is ready, 2 threads are stuck"


@pytest.mark.parametrize("kind", dashboard._WHY)
def test_the_screen_has_words_for_everything_the_server_finds(kind):
    assert words(item(kind)) and words(item(kind), item(kind)).startswith("2 ")
