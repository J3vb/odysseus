"""The "Copy" button in the header row of the tab Time of a thread, which says where the time went."""
from pathlib import Path

from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "projectTime.js"
UI_JS = Path(__file__).resolve().parents[1] / "static" / "js" / "ui.js"


def time_source():
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    return "\n".join(line for line in lines if not line.startswith("import "))


def time(expression):
    return run(f"{time_source()}\nconsole.log(JSON.stringify({expression}));")


# One thread with much work behind it: a short wait, three parts with time, one full re-read and two tools.
DATA = """{
  parts: { wait: 0.4, read: 30, think: 90, write: 120 },
  steps: 2,
  tokens: { tokens_read: 12800, reused: 6100, out: 900, thoughts: 500 },
  speeds: { read: 1000, write: 50 },
  rereads: [{ step: 3, why: 'lost', tokens: 6000, seconds: 0.4 }],
  tools: [{ name: 'read_file', count: 1, seconds: 2 }, { name: 'list_files', count: 2, seconds: 5 }],
}"""

# What the screen shows, in the words of timeText(), countOf() and the "under 1%" cut.
COPY_LINES = [
    "Fix the login: where the time went",
    "Total: 4 min",
    "Waiting: under 1 s, under 1%",
    "Reading: 30 s, 12%",
    "Thinking: 1 min 30 s, 37%",
    "Writing: 2 min, 50%",
    "2 answers of the model",
    "Read 13k tokens at 1000 per second. Another 6k were still in memory (32%).",
    "Wrote 900 tokens at 50 per second, about 500 of them thoughts.",
    "1 full re-read",
    "Step 3: 6k tokens in under 1 s, because the model server did not have the chat any more",
    "Tools: read_file 1x (2 s), list_files 2x (5 s)",
]

# The same rows as the table on the screen: name, time, share.
ROWS = [["Waiting", "under 1 s", "under 1%"], ["Reading", "30 s", "12%"],
        ["Thinking", "1 min 30 s", "37%"], ["Writing", "2 min", "50%"]]


# ── The text of the button ──

def test_the_copy_text_has_the_title_the_time_every_part_the_facts_the_rereads_and_the_tools():
    assert time(f"copyText('Fix the login', {DATA})").split("\n") == COPY_LINES


def test_the_copy_text_has_no_empty_lines_and_no_undefined_when_there_are_no_rereads_or_tools():
    quiet = DATA.replace("rereads: [{ step: 3, why: 'lost', tokens: 6000, seconds: 0.4 }],", "rereads: [],").replace(
        "tools: [{ name: 'read_file', count: 1, seconds: 2 }, { name: 'list_files', count: 2, seconds: 5 }],", "tools: [],")
    lines = time(f"copyText('Fix the login', {quiet})").split("\n")
    assert "" not in lines and "undefined" not in "\n".join(lines)
    assert lines[0] == "Fix the login: where the time went" and "0 full re-reads" in lines


# A small stand-in for the browser, enough for h() to build the block (as in the tests of brainProgress.js).
DOM = """
class El {
  constructor(tag) { this.tagName = tag; this.children = []; this._listeners = {}; this._text = ''; this._attrs = {}; this.style = {}; }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  append(...kids) { kids.flat().forEach(kid => this.children.push(kid)); }
  replaceChildren(...kids) { this.children = []; this._text = ''; this.append(...kids); }
  set textContent(value) { this._text = String(value ?? ''); this.children = []; }
  get textContent() { return this._text + this.children.map(kid => (typeof kid === 'string' ? kid : kid.textContent)).join(''); }
  setAttribute(name, value) { this._attrs[name] = String(value); }
  querySelector(selector) {
    const key = selector.match(/\\[data-key="([^"]+)"\\]/)[1];
    const visit = node => {
      if (node._attrs['data-key'] === key) return node;
      for (const kid of node.children) {
        if (typeof kid !== 'string') { const found = visit(kid); if (found) return found; }
      }
      return null;
    };
    return visit(this);
  }
}
const document = { createElement: tag => new El(tag) };
function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter(kid => kid !== null && kid !== undefined && kid !== false && kid !== ''));
  return node;
}
let pending = Promise.resolve();
const attempt = fn => { pending = pending.then(fn); return pending; };
const api = async () => DATA;
"""

SCREEN = """
const copies = [];
const view = timeParts({ h, api, attempt, copy: text => copies.push(text) });
const node = view.panel({ id: 'c1', title: 'Fix the login' });
await pending;
const header = node.children[0];
const table = node.children[1].children.find(kid => kid.tagName === 'table');
const rows = table.children[0].children.map(tr => tr.children.map(td => td.textContent));
// What the block shows besides the table: the fact lines, the re-reads and the tools, as plain paragraphs.
const factsBox = node.children[1].children.find(kid => String(kid.className).includes('projects-time-facts'));
const plain = factsBox.children.filter(kid => kid.tagName === 'p' && !kid.className && !kid.children.some(c => typeof c !== 'string'));
const facts = plain.filter(kid => !kid.textContent.startsWith('Tools:')).map(kid => kid.textContent);
const tools = plain.map(kid => kid.textContent).filter(text => text.startsWith('Tools:'));
const rereads = factsBox.children.filter(kid => kid.tagName === 'ul').flatMap(ul => ul.children.map(li => li.textContent));
const copyButton = header.querySelector('[data-key="Copy time"]');
copyButton._listeners.click[0]({ target: copyButton });
await pending;
node.isConnected = true;
view.refresh({ id: 'c1', title: 'Fix the sign-in' }, false);
copyButton._listeners.click[0]({ target: copyButton });
await pending;
console.log(JSON.stringify({ visible: header.hidden === false, inHeader: header.children.includes(copyButton), total: header.children[0].textContent,
                             label: copyButton.textContent, rows, facts, rereads, tools, copies }));
"""


def screen():
    return run(f"{DOM}\nconst DATA = {DATA};\n{time_source()}\n{SCREEN}")


def test_the_copy_button_sits_in_the_header_row_and_knows_the_new_name_of_a_thread():
    found = screen()
    assert found["visible"] and found["inHeader"] and found["label"] == "Copy" and found["total"] == "4 min in total"
    assert [text.split("\n")[0] for text in found["copies"]] == [COPY_LINES[0], "Fix the sign-in: where the time went"]


def test_the_copied_text_is_word_for_word_what_the_screen_shows():
    found = screen()
    lines = found["copies"][0].split("\n")
    # The table: name, time and share of each part.
    assert found["rows"] == ROWS
    assert [line for line in lines if line.startswith(("Waiting: ", "Reading: ", "Thinking: ", "Writing: "))] == [
        f"{name}: {seconds}, {percent}" for name, seconds, percent in ROWS]
    # The fact lines, the re-reads with their reason and the tools: word for word, so a second wording
    # in the copy that the screen does not show (or the other way around) fails here.
    assert found["facts"] == COPY_LINES[6:9] and len(found["facts"]) == 3
    assert found["rereads"] == COPY_LINES[10:11]
    assert found["tools"] == COPY_LINES[11:12]
    for line in found["facts"] + found["rereads"] + found["tools"]:
        assert line in lines, f"the screen shows {line!r} but the copy does not"


# ── The copy helper of ui.js, on a page without https ──

def ui_copy_source():
    """The shared copy helper the button uses, exactly as the browser runs it."""
    text = UI_JS.read_text(encoding="utf-8")
    start = text.index("export async function copyToClipboard")
    end = text.index("\n}", start) + 2
    return text[start:end].replace("export ", "")


FALLBACK = """
let selected = null; const added = []; const removed = []; const commands = [];
document.body = new El('body');
document.execCommand = command => { commands.push(command); return true; };
El.prototype.select = function () { selected = this; };
El.prototype.appendChild = function (kid) { added.push(kid); };
El.prototype.removeChild = function (kid) { removed.push(kid); };
const showToast = () => {};
""" + ui_copy_source()

FALLBACK_BODY = """
const navigator = {};  // a page without https has no clipboard
const copies = [];
const view = timeParts({ h, api, attempt, copy: text => { copies.push(text); return copyToClipboard(text); } });
const node = view.panel({ id: 'c1', title: 'Fix the login' });
await pending;
const copyButton = node.querySelector('[data-key="Copy time"]');
copyButton._listeners.click[0]({ target: copyButton });
await pending;
console.log(JSON.stringify({ value: selected ? selected.value : null, commands, added: added.length, removed: removed.length, copies }));
"""


def fallback():
    return run(f"{DOM}\nconst DATA = {DATA};\n{time_source()}\n{FALLBACK}\n{FALLBACK_BODY}")


def test_the_button_still_copies_on_plain_http_with_the_textarea_of_ui_js():
    found = fallback()
    assert found["commands"] == ["copy"] and found["added"] == 1 and found["removed"] == 1
    assert found["value"] == "\n".join(COPY_LINES) and found["copies"] == [found["value"]]
