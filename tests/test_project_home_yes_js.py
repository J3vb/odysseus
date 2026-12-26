"""The screens around the home network and the keys: the question, its buttons, the labels of a thread and work that waits before GitHub."""

import json
import shutil
import subprocess

import pytest

from src.project_threads.pulls import AFTER_HOME, WAITS_AFTER_HOME
from tests.test_project_threads_js import AROUND, SHOWN, source

STUBS = ("const commandParts = () => ({ wants: chat => `Wants to run ${chat.asked.command}` });\n",
         "const connectionParts = () => ({ what: ({ tool }) => tool });\n")
# What the buttons send, and if the user agrees with the question behind a button.
CALLS = """
const sent = [];
let agrees = true;
const asks = [];
document.getElementById = () => ({ style: {} });
uiModule.styledConfirm = async text => { asks.push(text); return agrees; };
globalThis.fetch = async (url, options) => { sent.push([options.method, url.split('/project-threads')[1], JSON.parse(options.body)]); return { ok: true, json: async () => ({}), headers: new Map() }; };
globalThis.performance = { now: () => (globalThis.clock = (globalThis.clock || 0) + 1000) };
const buttons = node => node.all(item => item.tagName === 'button').map(item => item.textContent);
const press = (node, name) => node.all(item => item.tagName === 'button' && item.textContent === name)[0].events.click();
"""
CHAT = {"id": "c", "kind": "thread", "title": "Disks", "status": "waiting", "error": "", "summary": "", "model": "", "endpoint_id": "", "folder": "", "change_count": "",
        "updated_at": 1, "has_changes": False, "pull": None, "done_check": None, "after_home": False, "home_always": False}
ASKED = {"id": "q", "command": "python3 disks.py", "internet": False, "always": [], "since": 1, "home": ["192.168.1.10 (Unraid)"], "keys": ["UNRAID_API_KEY"],
         "access": True, "once": True}
ONCE, THREAD, PROJECT, NO = "Run once", "Always in this thread", "Always in this project", "Don't run"


def screen(work, *chats):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    around = AROUND
    for stub in STUBS:
        assert stub in around
        around = around.replace(stub, "")
    parts = [f"const {name} = (() => {{ {source(file)}\nreturn {name}; }})();" for name, file in (
        ("commandParts", "projectCommands.js"), ("connectionParts", "projectConnections.js"))]
    script = "\n".join([around, *parts, source("projectDone.js"), source("projects.js"), SHOWN, CALLS, f"_chats = {json.dumps(chats)};",
                        "_project.commands = { on: true, home: true, home_always: false, mode: 'ask' };",
                        f"const result = await (async () => {{ {work} }})();", "console.log(JSON.stringify(result));"])
    result = subprocess.run(["node", "--input-type=module", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def question(**asked):
    shown = {**CHAT, "after_home": asked.pop("after_home", False), "asked": {**ASKED, **asked}}
    return screen("const node = commands.question(_chats[0], () => {}); return [node.textContent, buttons(node)];", shown)


def test_the_question_says_what_the_command_gets():
    text, buttons = question()
    assert "Let this command use your home network and keys?" in text and "192.168.1.10 (Unraid)" in text and "UNRAID_API_KEY" in text
    assert "After this the thread has no internet any more" in text and buttons == [ONCE, THREAD, PROJECT, NO]
    text, _ = question(keys=[])
    assert "Let this command use your home network?" in text and "key" not in text
    assert "no internet any more" not in question(after_home=True)[0]


def test_a_proof_needs_more_than_once():
    text, buttons = question(once=False)
    assert "once is not enough" in text and buttons == [THREAD, PROJECT, NO]


def test_other_questions_have_no_always_for_the_home_network():
    text, buttons = question(access=False, always=["python3 disks.py"])
    assert "Run this command?" in text and "With your home network and keys: 192.168.1.10 (Unraid)" in text
    assert buttons == [ONCE, "Always allowpython3 disks.py", NO]
    text, buttons = question(access=False, home=[], keys=[])
    assert "No network." in text and buttons == [ONCE, NO]
    text, buttons = question(access=False, home=[], keys=[], internet=True)
    assert "with internet?" in text and buttons == ["Run once with internet", NO]


def test_always_for_the_project_asks_if_the_user_is_sure():
    work = """
      const node = commands.question(_chats[0], () => {});
      agrees = false;
      await press(node, 'Always in this project');
      const refused = sent.length;
      agrees = true;
      await press(node, 'Always in this project');
      await press(node, 'Always in this thread');
      return [refused, asks.length, asks[0], sent];"""
    refused, asks, text, sent = screen(work, {**CHAT, "asked": ASKED})
    assert refused == 0 and asks == 2 and "also new threads and scheduled tasks" in text
    assert [(method, body["answer"]) for method, _, body in sent] == [("POST", "project"), ("POST", "thread")]


def test_the_labels_of_a_thread():
    work = "return [[false, true], [true, true], [true, false]].map(([home, inProject]) => { Object.assign(_project.commands, { home, home_always: inProject }); " \
           "return h('div', {}, homeLabels(_chats[0])).textContent; });"
    shown = screen(work, {**CHAT, "after_home": True, "home_always": True})
    used = "Used your home network, no internet any more"
    assert shown == [used, f"{used}Home network always allowed in this project", f"{used}Home network always allowed in this threadAsk again"]
    assert screen(work, CHAT)[2] == ""


def test_the_question_of_a_connection_after_the_home_network():
    work = "return _chats.map(chat => { const node = connections.question(chat, () => {}); return [node.textContent, buttons(node)]; });"
    asked = {"id": "q", "tool": "send", "server": "Mail", "reads": False, "arguments": {}}
    before, after = screen(work, {**CHAT, "connection": asked}, {**CHAT, "after_home": True, "connection": asked})
    assert len(before[1]) == 3 and "Look at what it sends" not in before[0]
    assert after[1] == ["Allow once", "Do not allow"] and "Look at what it sends" in after[0]


def test_work_that_waits_before_github_is_not_a_failure():
    pull = {"number": 0, "state": "blocked", "note": WAITS_AFTER_HOME, "problem": AFTER_HOME, "failure": "", "url": "", "checks": [], "can_merge": False, "can_retry": True}
    chat = {**CHAT, "status": "done", "has_changes": True, "after_home": True, "pull": pull}
    kind, words, step, why, other = screen(
        "const [chat, broken] = _chats; return [markKind(chat)[1], stateText(chat), nextStep(chat)[0], whyReady('home'), [markKind(broken)[1], stateText(broken)]];",
        chat, {**chat, "id": "d", "pull": {**pull, "problem": ""}})
    assert (kind, words, step) == ("ready", "waits for you before GitHub", "Look") and why == "look before it goes to GitHub"
    assert other == ["bad", "not sent to GitHub"]


def test_sending_waits_until_the_changes_are_on_the_screen():
    pull = {"number": 0, "state": "blocked", "note": WAITS_AFTER_HOME, "problem": AFTER_HOME, "failure": "", "url": "", "checks": [], "can_merge": False, "can_retry": True}
    before, after, calls = screen("""
        _threadPane = { chatId: 'c', view: 'changes', next: document.createElement('div'), shownCommit: '' };
        refresh = async () => {};
        const send = () => { renderNext(_chats[0]); return _threadPane.next.all(node => node.tagName === 'button').map(node => [node.textContent, !node.disabled]); };
        const before = send();
        _threadPane.shownCommit = 'abc';
        const after = send();
        await press(_threadPane.next, 'Send to GitHub');
        return [before, after, sent.filter(item => item[0] === 'POST')];""",
                                  {**CHAT, "status": "done", "has_changes": True, "after_home": True, "pull": pull})
    assert before == [["Send to GitHub", False]] and after == [["Send to GitHub", True]]
    assert calls == [["POST", "/chats/c/pull-request", {"action": "retry", "head_commit": "abc"}]]


def test_a_page_runs_scripts_only_after_the_button():
    work = """
      const holder = new El('span');
      const frames = [pageFrame({ id: 'f', name: 'p.html' }, false), pageFrame({ id: 'f', name: 'p.html' }, true)].map(node => [node.attributes.sandbox, node.src]);
      return [frames, _chats.map(chat => buttons(scriptBar({ id: 'f', name: 'p.html', chat_id: chat.id }, holder))),
        ['<script>1</script>', '<p onclick="x()">', '<h1>Only text</h1>'].map(text => HAS_SCRIPTS.test(text))];"""
    frames, shown, found = screen(work, CHAT, {**CHAT, "id": "d", "after_home": True})
    assert frames[0][0] == "" and not frames[0][1].endswith("scripts=1")
    assert frames[1][0] == "allow-scripts" and frames[1][1].endswith("/render?scripts=1")
    assert shown == [["Run scripts"], []] and found == [True, True, False]
