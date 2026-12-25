"""The words on the tab Progress in the second brain."""

from pathlib import Path

from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "brainProgress.js"


def progress(expression):
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{source}\nconsole.log(JSON.stringify({expression}));")


def test_time_in_words():
    assert progress("[10, 90, 3540, 66420].map(duration)") == ["less than a minute", "2 min", "59 min", "18 h 27 min"]


def test_the_time_text_follows_the_rounds():
    assert progress("[1, 2, 3, 5].map(examTimeText)") == [
        "It takes about 9 hours with one round.",
        "It takes about 18 hours with two rounds.",
        "It takes about 26 hours with 3 rounds.",
        "It takes about 44 hours with 5 rounds.",
    ]


# A small stand-in for the browser, enough for h() and ProgressTab to build the form.
DOM = """
class El {
  constructor(tag) { this.tagName = tag; this.children = []; this._listeners = {}; this._text = ''; this._attrs = {}; this.style = {}; }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  fire(type) { (this._listeners[type] || []).forEach(fn => fn({ target: this })); }
  append(...kids) { kids.flat().forEach(kid => this.children.push(kid)); }
  replaceChildren(...kids) { this.children = []; this._text = ''; this.append(...kids); }
  set textContent(value) { this._text = String(value ?? ''); this.children = []; }
  get textContent() { return this._text + this.children.map(kid => (typeof kid === 'string' ? kid : kid.textContent)).join(''); }
  setAttribute(name, value) { this._attrs[name] = String(value); }
  contains() { return false; }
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
const document = { createElement: tag => new El(tag), activeElement: null };
const uiModule = { showError() {} };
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
const button = (label, onclick, options = {}) => h('button', { ...options, onclick }, label);
"""

SCREEN = """
const body = new El('div');
const tab = new ProgressTab(body);
tab.data = { exam: null, models: ['local-model'], model: 'local-model', rounds: 1, max_rounds: 5, has_projects: true, basis: 'old' };
tab.draw();
const timeText = () => body.querySelector('[data-key="exam-time"]').textContent;
const seen = [timeText()];
const rounds = body.querySelector('[data-key="rounds"]');
for (const value of ['2', '3', '5']) {
  rounds.value = value;
  rounds.fire('change');
  seen.push(timeText());
}
console.log(JSON.stringify(seen));
"""


def progress_screen():
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{DOM}\n{source}\n{SCREEN}")


def test_the_time_text_on_screen_follows_the_rounds_chosen():
    assert progress_screen() == [
        "It takes about 9 hours with one round.",
        "It takes about 18 hours with two rounds.",
        "It takes about 26 hours with 3 rounds.",
        "It takes about 44 hours with 5 rounds.",
    ]


# The rounds choice of a new exam: every number up to the maximum, and what the server sends as the default.
FORM = """
const body = new El('div');
const tab = new ProgressTab(body);
const info = () => {
  const select = body.querySelector('[data-key="rounds"]');
  return {
    offered: select.children.map(option => option.textContent),
    chosen: select.children.filter(option => option._attrs.selected !== undefined).map(option => option.textContent),
  };
};
tab.data = { exam: null, models: ['local-model'], model: 'local-model', rounds: 4, max_rounds: 20, has_projects: true, basis: 'old' };
tab.draw();
const follows = info();
tab.data = { ...tab.data, rounds: 1 };
tab.draw();
console.log(JSON.stringify({ follows: follows, now: info() }));
"""


def progress_form():
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{DOM}\n{source}\n{FORM}")


def test_the_rounds_field_offers_the_maximum_and_shows_what_the_server_sends():
    offered = [str(number) for number in range(1, 21)]
    assert progress_form() == {"follows": {"offered": offered, "chosen": ["4"]},
                               "now": {"offered": offered, "chosen": ["1"]}}


def test_says_only_that_a_way_is_better_when_it_is_clear():
    result = "{ old: 1, new: 6, count: 6, better: '%s', often: '3', is_done: %s }"
    assert progress(f"verdictText({result % ('new', 'true')})")[0] == "The new way is better"
    assert progress(f"verdictText({result % ('', 'true')})")[0] == "No clear difference"
    assert progress(f"verdictText({result % ('', 'false')})")[0] == "Too early to say which one is better"


def test_the_new_way_can_be_chosen_early_but_not_when_it_is_worse():
    exam = "{ status: '%s', result: { better: '%s' } }"
    offered = [("stopped", ""), ("finished", ""), ("running", "new"), ("running", ""), ("stopped", "old")]
    assert progress(f"[{', '.join(f'canUseNew({exam % one}, `old`)' for one in offered)}]") == [True, True, True, False, False]
    assert progress(f"canUseNew({exam % ('stopped', 'new')}, 'new')") is False


# A finished exam, drawn so the table "Right the first time" is on screen. new_numbers can be null: a way without runs.
NUMBERS_SCREEN = """
const exam = {
  status: 'finished', why: '', model: 'Qwen4', rounds: 1, can_add_rounds: false, done: 2, total: 2,
  seconds_left: null, now: null, left_out: [],
  tasks: [{ id: '11', title: 'Repair add', runs: { old: [true], new: [false] } }],
  numbers: { old: { seconds: 600, total_seconds: 5400, steps: 20, said_done: 1, unfinished: 0, questions: 0 }, new: %s },
  result: { old: 0, new: 1, count: 1, better: '', often: '', is_done: false },
};
const body = new El('div');
const tab = new ProgressTab(body);
tab.data = { exam, models: ['Qwen4'], model: 'Qwen4', rounds: 1, max_rounds: 5, has_projects: true, basis: 'old' };
tab.draw();
const findAll = (node, cls, out = []) => {
  if (typeof node !== 'string' && node.className === cls) out.push(node);
  (node.children || []).forEach(kid => findAll(kid, cls, out));
  return out;
};
const table = findAll(body, 'progress-numbers')[0];
const rows = table.children.find(part => part.tagName === 'tbody').children
  .map(tr => [tr.children[0].textContent, tr.children[1].textContent, tr.children[2].textContent]);
console.log(JSON.stringify(rows));
"""


def numbers_screen(new_numbers):
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{DOM}\n{source}\n{NUMBERS_SCREEN % new_numbers}")


def test_the_table_shows_the_total_time_of_all_runs_per_way():
    rows = numbers_screen("{ seconds: 300, total_seconds: 900, steps: 10, said_done: 0, unfinished: 0, questions: 0 }")
    assert ["Average time", "10 min", "5 min"] in rows
    assert ["Total time", "1 h 30 min", "15 min"] in rows
    assert [name for name, _, _ in rows].index("Total time") > [name for name, _, _ in rows].index("Average time")


def test_a_way_without_runs_gets_a_dash_for_the_total_time():
    rows = numbers_screen("null")
    assert ["Average time", "10 min", "-"] in rows
    assert ["Total time", "1 h 30 min", "-"] in rows


def test_what_it_does_now():
    tasks = "[{ id: '11', title: 'Make the backup work' }]"
    assert progress(f"nowText({{ task: '11', basis: 'old', round: 2, activity: 'thinking', steps: 14, seconds: 720 }}, {tasks})") == [
        "Make the backup work, old way, round 2.", "Step 14, 12 min, thinking."]
    assert progress(f"nowText({{ activity: 'checking task 3 of 13' }}, {tasks})") == ["", "Checking task 3 of 13."]


# ── The "Copy results" button ──

UI_JS = Path(__file__).resolve().parents[1] / "static" / "js" / "ui.js"


def ui_copy_source():
    """The shared copy helper the "Copy for Claude" button of problems.js uses, exactly as the browser runs it."""
    text = UI_JS.read_text(encoding="utf-8")
    start = text.index("export async function copyToClipboard")
    end = text.index("\n}", start) + 2
    return text[start:end].replace("export ", "")


# A finished exam with two tasks and two rounds: one run of task 2 was not done in one way.
EXAM = """{
  status: 'finished', model: 'demo-model', rounds: 2, done: 3, total: 4, can_add_rounds: false, why: '', now: null, seconds_left: null,
  tasks: [
    { id: '1', title: 'Fix the backup', runs: { old: [true, false], new: [true, true] } },
    { id: '2', title: 'Ship the report', runs: { old: [null, true], new: [true, null] } },
  ],
  left_out: [],
  numbers: {
    old: { seconds: 600, steps: 12, said_done: 0, unfinished: 0, questions: 1 },
    new: { seconds: 500, steps: 10, said_done: 0, unfinished: 0, questions: 0 },
  },
  result: { old: 2, new: 2, count: 4, better: '', often: '', is_done: true },
}"""

COPY_TEXT = [
    "Exam on your own tasks",
    "Model: demo-model",
    "Runs done: 3 of 4",
    "Old way: 2 of 4 right the first time",
    "New way: 2 of 4 right the first time",
    "",
    "Per task:",
    "Fix the backup — old way 1 of 2 runs right, new way 2 of 2 runs right",
    "Ship the report — old way 1 of 1 runs right, new way 1 of 1 runs right",
]


def test_the_copy_text_names_the_model_the_runs_and_both_scores():
    text = progress(f"resultsText({EXAM})")
    assert text.split("\n") == COPY_TEXT
    assert "<" not in text and ">" not in text


def test_the_copy_text_counts_the_right_runs_per_task_per_way():
    lines = progress(f"resultsText({EXAM})").split("\n")
    assert lines[-2:] == [
        "Fix the backup — old way 1 of 2 runs right, new way 2 of 2 runs right",
        "Ship the report — old way 1 of 1 runs right, new way 1 of 1 runs right",
    ]


# The button and the real copy helper of ui.js, on a page with and without navigator.clipboard.
COPY_DOM = DOM + """
let selected = null; const added = []; const removed = []; const commands = []; const written = [];
document.body = new El('body');
document.execCommand = command => { commands.push(command); return true; };
El.prototype.select = function () { selected = this; };
El.prototype.appendChild = function (kid) { added.push(kid); };
El.prototype.removeChild = function (kid) { removed.push(kid); };
El.prototype.style = {};
const showToast = () => {};
uiModule.copyToClipboard = text => copyToClipboard(text);
""" + ui_copy_source()

COPY_BODY = """
const body = new El('div');
const tab = new ProgressTab(body);
tab.data = { exam: """ + EXAM + """, models: ['demo-model'], model: 'demo-model', rounds: 2, max_rounds: 20, has_projects: true, basis: 'old' };
tab.draw();
const click = async () => {
  const btn = body.querySelector('[data-key="Copy results"]');
  await btn._listeners.click[0]({ target: btn });
  return { label: btn.textContent, written, value: selected ? selected.value : null, commands, added: added.length, removed: removed.length };
};
console.log(JSON.stringify(await click()));
"""

CLIPBOARD_ON = "const navigator = { clipboard: { writeText: async text => { written.push(text); } } };"
CLIPBOARD_OFF = "const navigator = {};"


def copy_screen(navigator_stub):
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    script = f"const window = {{ location: {{ origin: '' }} }};\n{COPY_DOM}\n{source}\n{navigator_stub}\n{COPY_BODY}"
    return run(script)


def test_the_button_copies_the_results_with_the_clipboard_of_a_secure_page():
    found = copy_screen(CLIPBOARD_ON)
    assert found["label"] == "Copy results"
    assert found["written"] == ["\n".join(COPY_TEXT)]
    assert found["commands"] == [] and found["value"] is None


def test_the_button_still_copies_without_the_clipboard_on_plain_http():
    found = copy_screen(CLIPBOARD_OFF)
    assert found["label"] == "Copy results"
    assert found["written"] == []
    assert found["value"] == "\n".join(COPY_TEXT)
    assert found["commands"] == ["copy"]
    assert found["added"] == 1 and found["removed"] == 1
