"""What the screen shows when the model of a thread checked the page of the project, and where the user says how that page starts."""

import json
import shutil
import subprocess

import pytest

from tests.test_project_threads_js import AROUND, SHOWN, screen, source

CHECKS = """
_files = [{ id: 41, chat_id: 'work', name: 'page 2.png', kind: 'seen', created_at: 1 }];
// Nothing is fetched here, the small picture stays empty.
globalThis.fetch = () => new Promise(() => {});
const errors = [{ text: 'TypeError: player is undefined', place: 'game.js:42' }, { text: 'Failed to load resource', place: '' }];
const check = (id, ok, page, pictures) => ({ id, content: '', meta: { name: 'check_page', ok, call_id: `c${id}`, page, pictures, seconds: 9 } });
const bad = check(1, true, { address: 'http://localhost:5173/', clicked: ['Start', 'Menu'], missed: 'Play', count: 14, errors }, [{ id: 41, name: 'page.png' }]);
// The kept copy of this one is gone, because only the newest screenshots are kept.
const good = check(2, true, { address: 'index.html', clicked: [], missed: '', count: 0, errors: [] }, [{ id: 99, name: 'page.png' }]);
const failed = check(3, false);
const rows = card => card.all(node => node.classList.contains('projects-page-facts'))[0].children.map(row => row.children.map(item => item.textContent));
"""


def test_a_check_shows_a_card_and_not_a_line_in_the_steps():
    found = screen(CHECKS + """
        const lines = tools => actionLines(tools, new Map()).map(line => [line.text, line.status]);
        const read = { id: 5, content: '', meta: { name: 'read_file', ok: true, call_id: 'r' } };
        return [lines([bad, good]), lines([failed]), lines([read, bad, failed]), [bad, good, failed, read].map(message => Boolean(checkedPage(message)))];""")
    # A check that did not work has no card, so the list says it.
    assert found == [[], [["Could not check the page", "failed"]], [["Read ", "done"], ["Could not check the page", "failed"]],
                     [True, True, False, False]]


def test_the_card_of_a_check_with_errors():
    found = screen(CHECKS + """
        const card = pageCard(checkedPage(bad));
        const head = card.all(node => node.classList.contains('projects-page-head'))[0];
        const picture = card.all(node => node.tagName === 'button')[0];
        return {
          head: [head.className, head.children.map(item => item.textContent), head.children[0].attributes['aria-label']],
          rows: rows(card),
          red: card.all(node => node.classList.contains('is-error')).map(node => node.textContent),
          picture: [picture.className, texts(picture, 'projects-card-name'), picture.all(node => node.classList.contains('projects-preview')).map(node => node.className)],
        };""")
    assert found["head"] == ["projects-page-head is-done", ["", "Checked the page", "9 s"], "done"]
    assert found["rows"] == [
        ["Address", "http://localhost:5173/"], ["Clicked", "Start, Menu", "Not found: Play"],
        ["Console", "14 errors", "TypeError: player is undefinedgame.js:42", "Failed to load resource", "and 12 more"]]
    assert found["red"] == ["Not found: Play", "14 errors", "TypeError: player is undefinedgame.js:42", "Failed to load resource"]
    # The name is the one that the model read, not that of the kept copy.
    assert found["picture"] == ["projects-card is-seen", ["page.png"], ["projects-preview is-image is-small"]]


def test_the_card_of_a_check_without_errors_and_without_its_screenshot():
    found = screen(CHECKS + """
        const card = pageCard(checkedPage(good));
        return [rows(card), card.all(node => node.classList.contains('is-error')).length, card.all(node => node.tagName === 'button').length,
          pageCard(checkedPage({ ...bad, meta: { ...bad.meta, page: { ...bad.meta.page, count: 1, errors: errors.slice(0, 1), missed: '' } } }))
            .all(node => node.classList.contains('projects-page-facts'))[0].children[2].children.map(item => item.textContent)];""")
    assert found == [[["Address", "index.html"], ["Console", "No errors"]], 0, 0, ["Console", "1 error", "TypeError: player is undefinedgame.js:42"]]


def settings(work):
    """What `work` gives back, with the real settings part of projectCommands.js on the stand-in for the page."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    around = AROUND.replace("const commandParts = () => ({ wants: chat => `Wants to run ${chat.asked.command}` });\n", "")
    assert around != AROUND
    script = "\n".join([around, source("projectCommands.js"), source("projectDone.js"), source("projects.js"), SHOWN, """
        const asked = [];
        let answer = null;
        globalThis.fetch = async (url, options) => {
          asked.push([url, options.method, options.body ? JSON.parse(options.body) : null]);
          return answer instanceof Error ? { ok: false, status: 400, json: async () => ({ detail: answer.message }) } : { ok: true, json: async () => answer };
        };
        const shown = [];
        uiModule.showToast = text => shown.push(text);
        uiModule.showError = text => shown.push(`error: ${text}`);
        Object.assign(_project, { page_command: '', page_address: '', commands: { on: true, mode: 'ask', always: [], never: [], home: false } });
        const lines = section => section.children.map(node => node.textContent);
        const inputs = section => section.all(node => node.tagName === 'input');
        const submit = section => section.all(node => node.tagName === 'form')[0].events.submit({ preventDefault() {} });
        """, f"const result = await (async () => {{ {work} }})();", "console.log(JSON.stringify(result));"])
    result = subprocess.run(["node", "--input-type=module", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_user_fills_in_how_the_page_starts():
    found = settings("""
        const section = new El('section');
        section.isConnected = true;
        pageCheckSettings(section);
        const before = lines(section);
        const [command, address] = inputs(section);
        const empty = [command.attributes.value, address.attributes.value, command.attributes.placeholder, address.attributes.placeholder];
        Object.assign(command, { value: 'npm run dev' });
        Object.assign(address, { value: 'localhost:5173' });
        answer = new Error('The address must start with http://localhost, such as http://localhost:5173/');
        await submit(section);
        const wrong = [shown.splice(0), _project.page_command, inputs(section)[0] === command, command.value];
        answer = { ..._project, page_command: 'npm run dev', page_address: 'http://localhost:5173/' };
        await submit(section);
        return { before, empty, wrong, asked, shown, kept: [_project.page_command, _project.page_address],
          after: inputs(section).map(input => input.attributes.value) };""")
    assert found["before"] == [
        "Page check",
        "A thread opens the page of this project in a browser, clicks in it, reads the console and looks at a screenshot. "
        "That happens in its own copy of the code, without internet and without your keys, so it does not ask you first.",
        "Start commandAddress of the pageLeave both empty when the page is only files. Odysseus then opens index.html.Save"]
    assert found["empty"] == ["", "", "npm run dev", "http://localhost:5173/"]
    # What the user typed stays when it was wrong, and the project is not changed.
    assert found["wrong"] == [["error: The address must start with http://localhost, such as http://localhost:5173/"], "", True, "npm run dev"]
    assert found["asked"] == [["/api/project-threads/projects/p/page-check", "PUT", {"command": "npm run dev", "address": "localhost:5173"}]] * 2
    assert found["shown"] == ["Page check saved"] and found["kept"] == ["npm run dev", "http://localhost:5173/"]
    # The fields show what was saved, with the address as Odysseus keeps it.
    assert found["after"] == ["npm run dev", "http://localhost:5173/"]


def test_the_page_check_says_when_commands_are_off():
    found = settings("""
        const note = 'This works when threads can run commands. That is off for this project.';
        const page = part('page-check');
        pageCheckSettings(page);
        const rules = new El('section');
        rules.isConnected = true;
        commandSettings(rules);
        const on = lines(page).includes(note);
        // The user types a command, and then turns commands off above it.
        Object.assign(inputs(page)[0], { value: 'make serve' });
        answer = { ..._project, commands: { ..._project.commands, mode: 'approve' } };
        await rules.all(node => node.attributes.type === 'radio')[1].events.change();
        const typed = inputs(page)[0].value;
        answer = { ..._project, commands: { ..._project.commands, on: false } };
        await rules.all(node => node.attributes.role === 'switch')[0].events.change({ target: { checked: false } });
        return [on, typed, lines(page).includes(note), asked.filter(([, method]) => method !== 'GET').map(([url, method, body]) => [url.split('/p/')[1], method, body])];""")
    # A change that says nothing about the page check leaves what the user typed there.
    assert found == [False, "make serve", True, [["commands", "PATCH", {"mode": "approve"}], ["commands", "PATCH", {"on": False}]]]
