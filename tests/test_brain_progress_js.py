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
  focus() { document.activeElement = this; }
  toggleAttribute(name, on) { if (on) this._attrs[name] = ''; else delete this._attrs[name]; }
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


# One open run in the exam table: click a mark, then walk with Previous and Next as a user does.
# The nulls are runs that are not done: they must be skipped. asked holds the runs the tab asked for, in order.
RUN_SCREEN = """
function markdown(text) { return String(text ?? ''); }
function diffNode(text) { return String(text ?? ''); }
const CSS = { escape: value => value };  // back() uses CSS.escape to find the mark again
const asked = [];
const broken = new Set();  // runs the server does not answer for, to test a walk that fails
const fetch = async url => {
  const key = url.slice(url.lastIndexOf('/runs/') + 6);
  asked.push(key);
  if (broken.has(key)) return { ok: false, status: 503, json: async () => ({ detail: 'The server did not answer' }) };
  return { ok: true, json: async () => ({
    result: { passed: true, ended: true, tests: 'ok', count: 3, seconds: 300, steps: 5, questions: 0, why: '' },
    task: 'Repair add',
    steps: [{ text: 'I looked around first', did: [{ tool: 'read_file', on: 'app.py' }] }],
    tests: '3 passed',
    changes: '',
  }) };
};
const wait = () => new Promise(done => setTimeout(done, 0));
const exam = {
  status: 'finished', why: '', model: 'Qwen4', rounds: 3, can_add_rounds: false, done: 7, total: 12,
  seconds_left: null, now: null, left_out: [],
  tasks: [
    { id: '11', title: 'Repair add', runs: { old: [true, null, false], new: [null, true, false] } },
    { id: '12', title: 'Fix login', runs: { old: [false, false, null], new: [null, null, true] } },
  ],
  numbers: { old: null, new: null },
  result: { old: 0, new: 0, count: 0, better: '', often: '', is_done: true },
};
const body = new El('div');
const tab = new ProgressTab(body);
tab.isOpen = true;
tab.data = { exam, models: ['Qwen4'], model: 'Qwen4', rounds: 3, max_rounds: 5, has_projects: true, basis: 'old' };
tab.draw();
const find = key => body.querySelector(`[data-key="${key}"]`);
const disabled = key => (find(key) === null ? 'missing' : find(key)._attrs.disabled !== undefined);
const press = async key => { find(key).fire('click'); await wait(); };
const state = step => ({ ask: asked[asked.length - 1], first: disabled('Previous'), last: disabled('Next'),
                         focus: document.activeElement && document.activeElement.textContent, top: body.scrollTop });
const screen = [];
body.scrollTop = 123;
await press('11/old/1');
screen.push(state());
const labels = ['Back to the exam', 'Previous', 'Next'].map(key => find(key).textContent);
for (let n = 0; n < 6; n += 1) {
  await press('Next');
  screen.push(state());
}
await press('Previous');
screen.push(state());
// load() replaces the data every few seconds: the tables of the screen then hold objects from before. draw() with
// equal content does not redraw, exactly as on the real page when the exam stood still for those seconds.
const after = {};
tab.data = JSON.parse(JSON.stringify(tab.data));
body.scrollTop = 400;  // the reader scrolled the open run down
await press('Next');   // from 12/old/2 to 12/new/3, while this.data is new
after.walked = state();
await press('Back to the exam');
after.back = { onExam: find('Previous') === null, top: body.scrollTop };  // back to the overview at the scroll from before
// A run opened while the table still holds the objects from before the refresh.
tab.data = JSON.parse(JSON.stringify(tab.data));
tab.draw();
await press('12/old/1');
after.opened = state();
await press('Next');   // to 12/old/2, not stuck and not jumping back to the first run
after.walked_on = state();
// A walk to another run that fails: the run on the screen must stay, and a new try must still land Back
// on the overview at the scroll it had.
broken.add('12/new/3');
body.scrollTop = 300;  // the reader scrolled the open run down
await press('Next');
after.failed = { onRun: !!find('Previous') };
broken.delete('12/new/3');
await press('Next');
after.retried = state();
await press('Back to the exam');
after.back_again = { onExam: find('Previous') === null, top: body.scrollTop };
// Data that changed while a failed walk left a run open: load() may redraw then, but the reader must stay in the run.
await press('11/old/1');
broken.add('11/old/3');
await press('Next');
tab.data = JSON.parse(JSON.stringify(tab.data));
tab.data.exam.done += 1;  // changed content, so draw() would redraw the overview if it did not hold the run
tab.draw();
after.kept = { onRun: !!find('Previous') };
// Two quick clicks in the overview, and the second one fails: nothing was opened, so the overview must stay alive.
const refresh = () => {
  tab.data = JSON.parse(JSON.stringify(tab.data));
  tab.data.exam.done += 1;
  tab.draw();
};
broken.clear();
await press('Back to the exam');
broken.add('12/old/1');
find('11/old/1').fire('click');
find('12/old/1').fire('click');
await wait();
refresh();
after.overview = { onExam: find('Previous') === null, fresh: body.textContent.includes(`${tab.data.exam.done} of 12 runs`) };
await press('Begin again');
after.overview.form = find('Cancel') !== null;
if (after.overview.form) await press('Cancel');
// The tab is closed while the next run loads: the run on the screen is still there when it opens again.
broken.clear();
await press('11/old/1');
find('Next').fire('click');
tab.isOpen = false;
await wait();
tab.isOpen = true;
refresh();
after.reopened = { onRun: !!find('Previous') };
// A run becomes done while another one is being read: the buttons follow, and the open run stays.
await press('Back to the exam');
const finish = (index, way, runs) => { tab.data.exam.tasks[index].runs[way] = runs; refresh(); };
finish(0, 'old', [null, null, false]);
finish(1, 'new', [null, null, null]);
await press('12/old/2');
after.grown = { nextBefore: disabled('Next') };
finish(1, 'new', [null, null, true]);
after.grown.nextAfter = disabled('Next');
await press('Next');
after.grown.ask = asked[asked.length - 1];
await press('Back to the exam');
await press('11/old/3');
after.grown.previousBefore = disabled('Previous');
finish(0, 'old', [true, null, false]);
after.grown.previousAfter = disabled('Previous');
console.log(JSON.stringify({ screen, asked, labels, after }));
"""


def run_screen():
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{DOM}\n{source}\n{RUN_SCREEN}")


def test_the_open_run_has_previous_and_next_buttons_next_to_back():
    assert run_screen()["labels"] == ["Back to the exam", "Previous", "Next"]


def test_previous_and_next_walk_the_finished_runs_in_the_order_of_the_table():
    result = run_screen()
    # Per task, all rounds of the old way and then all rounds of the new way; the nulls (11/old/2, 11/new/1, 12/old/3, 12/new/1, 12/new/2) are skipped.
    assert [step["ask"] for step in result["screen"]] == [
        "11/old/1", "11/old/3", "11/new/2", "11/new/3", "12/old/1", "12/old/2", "12/new/3", "12/old/2"]


def test_only_finished_runs_count_so_the_walk_never_asks_for_a_null_run():
    assert not {"11/old/2", "11/new/1", "12/old/3", "12/new/1", "12/new/2"} & set(run_screen()["asked"])


def test_the_first_run_cannot_go_back_and_the_last_run_cannot_go_further():
    screen = run_screen()["screen"]
    assert screen[0]["first"] is True and screen[0]["last"] is False  # at 11/old/1: no Previous, Next works
    assert screen[1]["first"] is False and screen[1]["last"] is False  # somewhere in the middle: both work
    assert screen[-2]["first"] is False and screen[-2]["last"] is True  # at 12/new/3: no Next, Previous works


def test_each_run_opens_the_same_way_as_the_first_one():
    for step in run_screen()["screen"]:
        assert step["top"] == 0  # scrolled to the top, also after navigating
        assert step["focus"] == "Back to the exam"  # focus lands on the back button, as when a mark is clicked


# load() replaces the data every few seconds, so the task objects on the screen are from before. The walk and the
# buttons must still work then, and "Back to the exam" must land on the overview at the scroll it had.
def test_a_refresh_of_the_data_does_not_stop_the_walk():
    after = run_screen()["after"]
    assert after["walked"]["ask"] == "12/new/3"  # Next still goes to the run after the open one
    assert after["walked"]["first"] is False and after["walked"]["last"] is True  # not stuck: at the last run only Next is off


def test_back_after_navigating_lands_on_the_overview_where_it_was():
    after = run_screen()["after"]
    assert after["back"]["onExam"] is True  # the exam overview is back
    assert after["back"]["top"] == 123  # the scroll of the overview from before the run was opened, not of the run page


def test_a_run_opened_after_a_refresh_can_walk_both_ways():
    after = run_screen()["after"]
    assert after["opened"]["ask"] == "12/old/1"
    # 12/old/1 is the fifth finished run: neither button is off, and the walk goes on in the table order.
    assert after["opened"]["first"] is False and after["opened"]["last"] is False
    assert after["walked_on"]["ask"] == "12/old/2"  # Next goes on, and does not jump back to the first run


def test_a_walk_that_fails_keeps_the_run_on_the_screen():
    assert run_screen()["after"]["failed"]["onRun"] is True


def test_a_new_try_after_a_failed_walk_still_goes_back_to_where_the_overview_was():
    after = run_screen()["after"]
    assert after["retried"]["ask"] == "12/new/3"
    assert after["retried"]["first"] is False and after["retried"]["last"] is True  # at the last run only Next is off
    assert after["back_again"]["onExam"] is True
    assert after["back_again"]["top"] == 123  # the scroll of the overview, not the 300 of the run page


def test_changed_data_during_an_open_run_does_not_throw_the_reader_out():
    assert run_screen()["after"]["kept"]["onRun"] is True  # the run is still on the screen after a redraw


def test_the_overview_goes_on_when_the_second_of_two_quick_clicks_fails():
    assert run_screen()["after"]["overview"] == {"onExam": True, "fresh": True, "form": True}


def test_closing_the_tab_while_the_next_run_loads_keeps_the_open_run():
    assert run_screen()["after"]["reopened"]["onRun"] is True


def test_the_buttons_follow_when_a_run_becomes_done_while_another_one_is_open():
    assert run_screen()["after"]["grown"] == {
        "nextBefore": True, "nextAfter": False, "ask": "12/new/3", "previousBefore": True, "previousAfter": False}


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
