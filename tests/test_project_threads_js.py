"""The threads of a project on the screen: where each one stands, its sign, its words and its button, and an open thread."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.project_threads.pulls import MERGEABLE, RETRY

FOLDER = Path(__file__).resolve().parents[1] / "static" / "js"

# A small stand-in for the browser, and for what the screen takes from its other files.
AROUND = """
const window = { location: { origin: '' }, innerWidth: 1600 };
const kept = {};
const localStorage = { getItem: key => kept[key] ?? null, setItem: (key, value) => { kept[key] = value; } };
class El {
  constructor(tag) { Object.assign(this, { tagName: tag, children: [], dataset: {}, events: {}, attributes: {}, className: '', hidden: false, disabled: false }); }
  get classList() {
    const names = this.className.split(' ').filter(Boolean);
    return {
      contains: name => names.includes(name), add: name => { this.className = [...names, name].join(' '); },
      toggle: (name, on) => { this.className = [...names.filter(item => item !== name), ...(on ? [name] : [])].join(' '); },
    };
  }
  get childElementCount() { return this.children.length; }
  get content() { return { firstElementChild: new El('svg') }; }
  get textContent() { return this.children.map(child => child.textContent ?? child).join(''); }
  set textContent(text) { this.children = [text]; }
  addEventListener(type, work) { this.events[type] = work; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  contains() { return false; }
  focus() {}
  all(fits) { return this.children.filter(child => child instanceof El).flatMap(child => [...(fits(child) ? [child] : []), ...child.all(fits)]); }
  querySelector(selector) {
    const [, key, value] = /\\[(.+)="(.*)"\\]/.exec(selector) || [];
    return this.all(node => (key ? node.attributes[key] === value : node.classList.contains(selector.slice(1))))[0] || null;
  }
}
const document = { createElement: tag => new El(tag), activeElement: null };
const uiModule = { showError: text => { throw new Error(text); } };
const markdownModule = {}, settingsModule = {}, CHANGES = [];
const bindMenuDismiss = () => {}, initProjectMove = () => {}, levelOf = () => '';
const commandParts = () => ({ wants: chat => `Wants to run ${chat.asked.command}` });
const connectionParts = () => ({ what: ({ tool }) => tool });
const effortParts = () => ({ known: () => null });
const timeParts = () => ({ refresh() {}, panel: () => new El('div') });
const [messageParts, ownSettingParts, dashboardParts, brainParts, fileParts, scheduleParts] = Array(6).fill(() => ({}));
"""

# The first code folder is only on this computer, the second one is on GitHub.
SHOWN = """
_project = { id: 'p', archived_at: 0, commands: { on: true }, folders: [
  { id: '', name: 'tools', base_branch: 'main', repo_path: '/tools', github_repo: '' },
  { id: 'hub', name: 'game', base_branch: 'custom', repo_path: '/game', github_repo: 'me/game' }] };
const parts = {};
_view = { querySelector: selector => { const [, name] = /"(.+)"/.exec(selector); return parts[name] ??= new El('div'); } };
const texts = (node, name) => node.all(item => item.classList.contains(name)).map(item => item.textContent);
"""


def source(name):
    lines = (FOLDER / name).read_text(encoding="utf-8").splitlines()
    return "\n".join(line.removeprefix("export ") for line in lines if not line.startswith(("import ", "export default ")))


def screen(work, *chats):
    """What `work` gives back, with these threads in the project. The files are too large for the command line of node."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = "\n".join([AROUND, source("projectDone.js"), source("projects.js"), SHOWN, f"_chats = {json.dumps(chats)};",
                        f"const result = (() => {{ {work} }})();", "console.log(JSON.stringify(result));"])
    result = subprocess.run(["node", "--input-type=module", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def thread(title, status="done", **more):
    return {"id": title, "kind": "thread", "title": title, "status": status, "error": "", "summary": "", "change_count": "", "has_changes": False,
            "head_commit": "b", "resolved": False, "pull": None, "done_check": None, "asked": None, "memory": None, "connection": None,
            "outgoing": None, "setting": None, "question": None, "live": None, "folder": "", "endpoint_id": "", "model": "", "thinking": "",
            "updated_at": 1000, **more}


def with_work(title, status="done", **more):
    return thread(title, status, has_changes=True, change_count="2 5 1", **more)


def on_github(title, state, status="done", **about):
    pull = {"number": 7, "state": state, "note": "", "problem": "", "failure": "", "url": "https://github.com/me/game/pull/7", "checks": [],
            "can_merge": state in MERGEABLE, "can_retry": state in RETRY, **about}
    return with_work(title, status, folder="hub", pull=pull)


ASKED = {"message_id": 3, "question": "Which `name` is right?", "options": [{"label": "The `old` one", "detail": "", "recommended": True}]}

# The thread, the group where it stands, its sign, its button in the list, and the line behind its title.
STATES = [
    (thread("asks", "asking", question=ASKED), "Needs you", "ask", "Answer", "Which name is right?"),
    (thread("command", "waiting", asked={"command": "npm test"}), "Needs you", "ask", "Decide", "Wants to run npm test"),
    (thread("connection", "waiting", connection={"tool": "Send", "server": "mail"}), "Needs you", "ask", "Decide", "Wants to use a connection: Send"),
    (thread("memory", "waiting", memory={"free": 1, "need": 2}), "Needs you", "ask", "Decide", "Waits for free memory to make pictures"),
    (thread("error", "error", error="Read timeout"), "Needs you", "alert", "Try again", "Read timeout"),
    (with_work("ready"), "Needs you", "check", "Review", "Ready to merge. 2 files, +5 -1"),
    (with_work("proven", done_check={"proven": 2, "points": [1, 2], "finishing": False}), "Needs you", "check", "Review",
     "Ready to merge. 2 files, +5 -1, 2 of 2 proven"),
    (with_work("not sent", folder="hub"), "Needs you", "check", "Send", "Ready, but not on GitHub yet. 2 files, +5 -1"),
    (on_github("green", "green"), "Needs you", "check", "Review", "Tests are green. 2 files, +5 -1"),
    (on_github("held", "held", note="The list of commands changed"), "Needs you", "check", "Review", "The list of commands changed"),
    (on_github("failed", "failed"), "Needs you", "alert", "Try again", "The tests stay red"),
    (on_github("conflict", "conflict"), "Needs you", "alert", "Solve", "In conflict with newer code"),
    (on_github("blocked", "blocked", number=0), "Needs you", "alert", "Send again", "Could not be sent to GitHub"),
    (on_github("login", "blocked", note="Sign in to GitHub again", problem="login"), "Needs you", "alert", "Solve", "Sign in to GitHub again"),
    (thread("busy", "running", live={"activity": "reading the code", "since": 1}), "Working", "turn", None, "Reading the code"),
    (thread("in line", "queued"), "Working", "dots", None, "Waiting for a free place"),
    (on_github("testing", "testing"), "Working", "turn", None, "Tests are running on GitHub"),
    (on_github("landing", "landing"), "Working", "turn", None, "Tests are green. Merges by itself."),
    (on_github("red", "red"), "Working", "turn", None, "The thread is repairing the tests"),
    (thread("answer", summary="It is 42"), "Idle", "dots", None, "It is 42"),
    (thread("new", "idle"), "Idle", "dots", None, "Ready for your message"),
    (with_work("stopped", "stopped"), "Idle", "dots", None, "Stopped"),
    (on_github("closed", "closed"), "Idle", "dots", None, "Pull request closed. The work is kept."),
    (with_work("merged", "merged"), "Finished", "tick", None, "Merged. 2 files, +5 -1"),
    (with_work("put aside", resolved=True), "Finished", "tick", None, "Ready to merge. 2 files, +5 -1"),
]


def test_every_state_has_its_group_sign_button_and_words():
    chats = [row[0] for row in STATES]
    groups, about = screen("""
        const words = chat => [lineText(chat)].flat().map(piece => piece.textContent ?? piece).join('');
        return [Object.fromEntries(groupsOf(_chats).flatMap(([name, chats]) => chats.map(chat => [chat.title, name]))),
          Object.fromEntries(_chats.map(chat => [chat.title, [markKind(chat)[0], nextStep(chat)?.[0] ?? null, words(chat)]]))];""", *chats)
    assert groups == {chat["title"]: group for chat, group, *_ in STATES}
    assert about == {chat["title"]: rest for chat, _, *rest in STATES}


def test_what_waits_longest_for_an_answer_does_not_drown():
    order = screen("return groupsOf(_chats).map(([name, chats]) => [name, chats.map(chat => chat.title)]);",
                   with_work("ready", updated_at=9), thread("asks", "asking", updated_at=1), with_work("ready now", updated_at=10),
                   thread("waits", "waiting", updated_at=2), on_github("testing", "testing"), thread("first", "running", updated_at=3),
                   thread("second", "queued", updated_at=8), thread("old", updated_at=4), thread("new", updated_at=5))
    assert order == [["Needs you", ["waits", "asks", "ready now", "ready"]], ["Working", ["first", "second", "testing"]],
                     ["Idle", ["new", "old"]], ["Finished", []]]


def test_an_archived_project_has_no_buttons():
    assert screen("_project.archived_at = 5; return _chats.map(nextStep);", *[row[0] for row in STATES]) == [None] * len(STATES)


def test_searching_keeps_the_field_and_finished_work_stays_folded():
    chats = [thread("Prices of coins"), thread("Lamp", summary="It reads the price"), on_github("Menu", "green"), thread("Logo", "merged")]
    steps = screen("""
        const list = () => [texts(part('body'), 'projects-group-fold'), texts(part('body'), 'projects-row-title')];
        const look = text => { _search = text; renderThreads(); return list()[1]; };
        renderThreads();
        const field = part('body').querySelector('.projects-search');
        const seen = [list(), look('price'), look('#7'), look('logo'), look('xyz'), texts(part('body'), 'projects-empty')];
        _search = '';
        toggleGroup('Finished');
        toggleGroup('Idle');
        return [...seen, list(), part('body').querySelector('.projects-search') === field];""", *chats)
    assert steps == [
        [["Needs you, 1", "Idle, 2", "Finished, 1"], ["Menu", "Prices of coins", "Lamp"]],
        ["Prices of coins", "Lamp"], ["Menu"], ["Logo"], [], ['No thread with "xyz"'],
        [["Needs you, 1", "Idle, 2", "Finished, 1"], ["Menu", "Logo"]], True]


def test_an_open_thread_only_has_tabs_with_something_to_show():
    checks = [{"name": "tests", "state": "ok", "counts": True}, {"name": "lint", "state": "wait", "counts": True}]
    done = {"proven": 1, "points": [1, 2, 3], "finishing": False}
    plain, full, kept = screen("return [viewsOf(_chats[0], 'chat'), viewsOf(_chats[1], 'chat'), viewsOf(_chats[0], 'changes').map(([name]) => name)];",
                               thread("plain"), {**on_github("full", "testing", checks=checks), "done_check": done})
    assert plain == [["chat", ""], ["time", ""]]
    assert full == [["chat", ""], ["done", "1 of 3"], ["changes", "+5 -1"], ["tests", "1 of 2"], ["time", ""]]
    assert kept == ["chat", "changes", "time"], "the open tab does not disappear while someone looks at it"


@pytest.mark.parametrize("chat,words", [
    (on_github("a", "testing", note="1 of 3 ready"), "Tests are running on GitHub. 1 of 3 ready"),
    (on_github("a", "conflict", note="In `menu.js`"), "Conflict"),
    (with_work("a", "merged", resolved=True), "Finished, merged"),
    (with_work("a", folder="hub"), "Not on GitHub yet"),
    (with_work("a"), "Ready to merge"),
    (on_github("a", "green", "running"), "Working"),
])
def test_the_head_of_a_thread_says_how_it_is_going(chat, words):
    assert screen("return headText(_chats[0]);", chat) == words


OPENED = """
_threadPane = { chatId: _chats[0].id, view: 'chat', scroller: new El('div'), other: new El('div'), next: new El('div'), modeLine: new El('div'), shownCommit: '' };
_threadPane.modeLine.dataset.state = 'as it was';
renderThreadLine = () => {};
"""


def test_work_that_never_reached_github_shows_no_link_and_no_zeros():
    head, links = screen(OPENED + "renderThreadHead(); return [part('thread-head').textContent, part('thread-head').all(node => node.tagName === 'a').length];",
                         on_github("Menu", "blocked", number=0))
    assert head == "MenuNot sent to GitHubin gameChatChanges+5 -1Time" and links == 0


@pytest.mark.parametrize("chat,in_chat,in_changes", [
    (with_work("a"), ["Look and merge"], ["Merge"]),
    (on_github("a", "green"), ["Look and merge"], ["Merge"]),
    (with_work("a", folder="hub"), ["Open a pull request"], ["Open a pull request"]),
    (on_github("a", "conflict"), ["Let the thread solve it"], ["Let the thread solve it"]),
    (thread("a", "error", error="Read timeout"), ["Try again"], ["Try again"]),
    (with_work("a", "stopped"), ["Go on", "Look and merge"], ["Go on", "Merge"]),
    (thread("a", "asking", question=ASKED), [], ["Answer"]),
    (on_github("a", "testing"), [], []),
    (thread("a", "running"), [], []),
])
def test_the_block_above_the_field_has_the_next_step(chat, in_chat, in_changes):
    chat_view, changes_view, is_ready = screen(OPENED + """
        const buttons = () => _threadPane.next.all(node => node.tagName === 'button');
        const see = view => { _threadPane.view = view; renderNext(_chats[0]); return buttons().map(node => node.textContent); };
        const [before, after] = [see('chat'), see('changes')];
        const merge = () => buttons().filter(node => node.textContent === 'Merge').map(node => !node.disabled);
        const locked = merge();
        _threadPane.shownCommit = 'b';
        renderNext(_chats[0]);
        return [before, after, [locked, merge()]];""", chat)
    assert (chat_view, changes_view) == (in_chat, in_changes)
    assert is_ready == ([[False], [True]] if "Merge" in in_changes else [[], []]), "merging waits until the changes are on the screen"


def test_words_between_backticks_get_the_letters_of_code():
    assert screen("""return ['no code', 'the `old` one', 'half a ` tick'].map(text => [withCode(text)].flat()
        .map(piece => (piece.textContent === undefined ? piece : [piece.tagName, piece.textContent])));""") == [
        ["no code"], ["the ", ["code", "old"], " one"], ["half a ` tick"]]


def test_a_file_that_is_not_text_shows_no_counts():
    logo = "diff --git a/logo.png b/logo.png\nnew file mode 100644\nindex 0000000..1111111\nBinary files /dev/null and b/logo.png differ\n"
    menu = "diff --git a/menu.js b/menu.js\n--- a/menu.js\n+++ b/menu.js\n@@ -1 +1 @@\n-old\n+new\n"
    assert screen(f"""return [[{{ path: 'logo.png', added: '-', removed: '-' }}, {json.dumps(logo)}], [{{ path: 'menu.js', added: '1', removed: '1' }}, {json.dumps(menu)}],
        [{{ path: 'big.js', added: '9', removed: '0' }}]].map(([file, part]) => changedFile(file, part).textContent);""") == [
        "logo.pngnewNot a text file", "menu.js+1 -1@@ -1 +1 @@\n-old\n+new\n", "big.js+9 -0Too large to show"]
