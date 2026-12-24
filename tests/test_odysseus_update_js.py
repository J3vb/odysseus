"""What static/js/odysseusUpdate.js says about an update, with the real module in node.

Without a document the module does nothing by itself, so only its import has to go. See
test_esc_menu_stack_js.py for why the source goes along instead of its path.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "static" / "js" / "odysseusUpdate.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

OLD = {"action": "install", "status": "done", "started_at": 1, "finished_at": 2, "count": 1}
UPDATE = {"commit": "new", "count": 2, "changes": []}


def ask(expression):
    source = re.sub(r"^import .*$", "", MODULE.read_text(encoding="utf-8"), flags=re.MULTILINE)
    script = f"{source}\nconsole.log(JSON.stringify({expression}));"
    result = subprocess.run(
        ["node", "--input-type=module"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def outcome(before, **state):
    return ask(f"describeOutcome({json.dumps(state)}, runKey({json.dumps(before)}))")


def test_an_older_success_is_not_the_answer_to_this_click():
    now = outcome(OLD, run=OLD, unanswered="install")
    assert now["view"] == "ready" and "did not start the update" in now["problem"]
    now = outcome(None, run=None, unanswered="install")
    assert now["view"] == "ready"


def test_why_an_update_did_not_start():
    assert outcome(OLD, run=OLD, companion_problem="Another update is running.")["problem"] == "Another update is running."
    assert outcome(OLD, run=OLD, error="GitHub could not be reached.")["problem"] == "GitHub could not be reached."


@pytest.mark.parametrize("status, view", [("done", "done"), ("failed", "failed"), ("recovery_needed", "failed")])
def test_the_end_of_this_update(status, view):
    new = {**OLD, "status": status, "started_at": 5, "finished_at": 6}
    assert outcome(OLD, run=new) == {"view": view, "problem": ""}
    assert outcome(None, run=new) == {"view": view, "problem": ""}
    # Opened while it was already running.
    assert outcome({**new, "status": "running", "finished_at": None}, run=new)["view"] == view


@pytest.mark.parametrize(
    "state, memory, expected",
    [
        ({"waiting": "install"}, {}, ("progress", "Updating…", "")),
        ({"waiting": "rollback_data"}, {}, ("progress", "Updating…", "")),
        ({"waiting": "check"}, {}, None),
        ({"run": {"status": "running"}}, {}, ("progress", "Updating…", "")),
        ({"run": {**OLD, "status": "failed"}}, {}, ("failed", "Update failed", "")),
        ({"run": {**OLD, "status": "recovery_needed"}}, {}, ("failed", "Update failed", "")),
        ({"run": {**OLD, "status": "failed"}}, {"seen": "1"}, None),
        ({"current": {"commit": "new"}}, {"loaded": "old"}, ("reload", "Odysseus updated", "Reload")),
        ({"current": {"commit": "old"}}, {"loaded": "old"}, None),
        ({"update": UPDATE}, {}, ("ready", "Update ready", "2 changes")),
        ({"update": UPDATE, "when_idle": True}, {}, ("ready", "Update waiting", "2 changes")),
        ({"update": UPDATE, "skipped": True}, {}, None),
    ],
)
def test_the_notice_in_the_sidebar(state, memory, expected):
    notice = ask(f"describeNotice({json.dumps(state)}, {json.dumps(memory)})")
    assert notice == (expected and dict(zip(("kind", "title", "note"), expected)))


@pytest.mark.parametrize(
    "working, text",
    [
        (None, ""),
        ({"chats": 0, "threads": 0}, ""),
        ({"chats": 1, "threads": 0}, "1 chat is still working"),
        ({"chats": 0, "threads": 2}, "2 threads are still working"),
        ({"chats": 1, "threads": 1}, "1 chat and 1 thread are still working"),
    ],
)
def test_what_a_restart_would_stop(working, text):
    assert ask(f"describeWorking({json.dumps(working)})") == text


def test_a_failed_update_shows_what_went_wrong_and_no_html_of_others():
    run = {**OLD, "status": "recovery_needed", "message": "Not yet: <img onerror=x>"}
    html = ask(f"(state = {json.dumps({'run': run})}, failedView())")
    assert "keeps trying" in html and "<img" not in html and "&#60;img" in html
    run = {**OLD, "status": "failed", "message": "restored"}
    html = ask(f"(state = {json.dumps({'run': run})}, failedView())")
    assert "Your data is as it was before" in html and "interrupted" not in html
    run["kept"] = "/backups/kept-1.tar"
    assert "a copy is in <code>/backups/kept-1.tar</code>" in ask(f"(state = {json.dumps({'run': run})}, failedView())")
    run["kept"] = "failed"
    assert "could not be kept" in ask(f"(state = {json.dumps({'run': run})}, failedView())")


def test_the_steps_are_in_the_order_of_the_updater():
    pytest.importorskip("fcntl")
    from scripts import odysseus_update

    run = {**OLD, "status": "running", "step": odysseus_update.BACKUP}
    html = ask(f"(state = {json.dumps({'run': run, 'companion': True})}, progressView())")
    assert 'aria-current="step"' in html.split("Back up your data")[0].rsplit("<li", 1)[1]


def test_going_back_asks_what_to_do_with_the_data():
    state = {"can_go_back": True, "can_go_back_data": True, "previous_at": 1766560440, "working": None}
    html = ask(f"(state = {json.dumps(state)}, goBackView())")
    assert re.findall(r'<input type="radio"[^>]*value="(\w+)"( checked)?', html) == [
        ("rollback", " checked"),
        ("rollback_data", ""),
    ]
    assert "from after that are gone" in html


def test_without_a_backup_there_is_nothing_to_choose():
    state = {"can_go_back": True, "can_go_back_data": False, "previous_at": None, "working": None}
    html = ask(f"(state = {json.dumps(state)}, goBackView())")
    assert "radio" not in html and "Your data stays as it is now" in html


@pytest.mark.parametrize("restore, text", [("", "Your data stayed as it was"), ("update-1.tar", "just before the update")])
def test_what_happened_to_the_data_after_going_back(restore, text):
    run = {**OLD, "action": "rollback", "restore": restore}
    assert text in ask(f"(state = {json.dumps({'run': run})}, doneView())")


@pytest.mark.parametrize("action", ["rollback", "rollback_data"])
def test_the_progress_of_going_back_starts_before_the_updater_answers(action):
    state = {"waiting": action, "companion": True}
    assert "Get the previous version" in ask(f"(state = {json.dumps(state)}, progressView())")
