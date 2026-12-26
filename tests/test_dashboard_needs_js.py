"""The words on the dashboard about what waits for the user."""

import json
from pathlib import Path

import pytest

from src.project_threads import dashboard
from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "dashboard.js"
# What the page takes from its other files.
AROUND = """
const MODULES = [], CLAUDE_SOURCE = {}, CREDIT_SOURCE = {}, REFRESH_MS = 0;
const many = (count, one, more) => `${count} ${count === 1 ? one : more}`;
const whyReady = pull => `why ${pull}`;
const capital = text => text[0].toUpperCase() + text.slice(1), withCode = text => text;
const h = (tag, props, ...children) => ({ tag, ...props, children: children.flat().filter(Boolean) });
const emblem = (name, state) => ({ state }), needMark = kind => ({ kind });
"""


def page(expression):
    lines = [line for line in SOURCE.read_text(encoding="utf-8").splitlines() if not line.startswith("import ") and line != "init();"]
    source = "\n".join(lines)
    return run(f"{AROUND}\n{source}\nconsole.log(JSON.stringify({expression}));")


def words(*items):
    return page(f"needText({json.dumps(items)})")


def item(kind, **more):
    return {"kind": kind, "title": "Prices", "is_main": False, "pull": "", **more}


def test_a_thread_that_is_stuck_says_why():
    assert words(item("stuck", pull="conflict")) == "why conflict"
    assert words(item("ready", pull="green")) == "why green"
    assert words(item("stuck"), item("ready"), item("stuck")) == "1 thread is ready, 2 threads are stuck"


@pytest.mark.parametrize("kind", dashboard._WHY)
def test_the_screen_has_words_for_everything_the_server_finds(kind):
    assert words(item(kind)) and words(item(kind), item(kind)).startswith("2 ")


def test_the_threads_that_wait_stand_under_their_project():
    question = {"question": "Which one?", "options": [], "message_id": 1}
    needs = [item("question", project="Lamp", project_id="lamp", chat_id="1", is_main=True, title="", question=question),
             item("ready", project="Lamp", project_id="lamp", chat_id="2", pull="green"),
             item("stuck", project="Coins", project_id="coins", chat_id="3", pull="conflict", why="In conflict in menu.js"),
             item("error", project="Coins", project_id="coins", chat_id="4", title="Graph")]
    assert page(f"""(() => {{
        _data = {{ projects: {{ needs: {json.dumps(needs)} }} }};
        return columnRows()[0][1].map(values => row(...values)).map(({{ children: [project, list] }}) => [project.children[0].state,
          list.children.map(({{ children: [line] }}) => [line.children[0].kind, ...line.children[1].children.map(text => text.children[0])])]);
    }})()""") == [
        ["ask", [["question", "Main chat", "Which one?"], ["ready", "Prices", "Why green"]]],
        ["wrong", [["stuck", "Prices", "In conflict in menu.js"], ["error", "Graph", "Stopped with an error"]]]]
