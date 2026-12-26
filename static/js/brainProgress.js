// Progress in the second brain: the exam on own tasks, where a local model does earlier pull requests again in two ways.
// Talks to /api/project-threads/exam (routes/project_thread_routes.py), see src/project_threads/exam.py.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { h, button, markdown, diffNode } from './projects.js';

const API = `${window.location.origin}/api/project-threads/exam`;
const WAYS = [['old', 'Old way'], ['new', 'New way']];
const WAY_NAMES = Object.fromEntries(WAYS);
const BUSY_MS = 5_000;
const QUIET_MS = 20_000;
const TOOLS = {
  read_file: 'Read', edit_file: 'Changed', write_file: 'Wrote', delete_file: 'Deleted', run_command: 'Ran', search_files: 'Searched for',
  list_files: 'Listed files', show_file: 'Showed', read_skill: 'Read the skill', remember: 'Remembered', ask_user: 'Asked', update_steps: 'Updated its steps',
};

export function duration(seconds) {
  const minutes = Math.round(seconds / 60);
  if (!minutes) return 'less than a minute';
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')} min`;
}

// 26 turns per round × 20 minutes per turn ≈ 8.7 hours per round.
export function examTimeText(rounds) {
  const count = Math.max(1, Math.round(Number(rounds) || 1));
  const hours = Math.ceil((count * 26 * 20) / 60);
  const words = { 1: 'one round', 2: 'two rounds' };
  return `It takes about ${hours} hours with ${words[count] || `${count} rounds`}.`;
}

export function verdictText(result) {
  if (result.better) {
    return [`The ${result.better} way is better`, `If both were equally good, a difference this big would come up in ${result.often} of 100 exams.`];
  }
  if (result.is_done && result.count) return ['No clear difference', 'This can be luck. More rounds measure more precisely.'];
  return ['Too early to say which one is better', 'Odysseus says it here as soon as luck is unlikely.'];
}

// The user may choose before the difference is clear, once the exam no longer runs.
export function canUseNew(exam, basis) {
  return basis === 'old' && (exam.result.better === 'new' || (exam.status !== 'running' && !exam.result.better));
}

// Plain text of the results, for the "Copy results" button: no HTML, the model, the runs done, the score of both ways, and per task how many runs were right.
export function resultsText(exam) {
  const { result } = exam;
  const score = way => `${WAY_NAMES[way]}: ${result[way]} of ${result.count} right the first time`;
  const task = item => {
    const counts = WAYS.map(([way]) => {
      const runs = item.runs[way].filter(right => right !== null);
      return `${WAY_NAMES[way].toLowerCase()} ${runs.filter(Boolean).length} of ${runs.length} runs right`;
    });
    return `${item.title} — ${counts.join(', ')}`;
  };
  return ['Exam on your own tasks', `Model: ${exam.model}`, `Runs done: ${exam.done} of ${exam.total}`, score('old'), score('new'),
    '', 'Per task:', ...exam.tasks.map(task)].join('\n');
}

export function nowText(now, tasks) {
  const task = tasks.find(item => item.id === now.task);
  const place = task ? `${task.title}, ${WAY_NAMES[now.basis].toLowerCase()}, round ${now.round}.` : '';
  const steps = now.steps === undefined ? '' : `Step ${now.steps}, ${duration(now.seconds)}, `;
  const activity = now.activity || 'busy';
  return [place, `${steps}${steps ? activity : activity[0].toUpperCase() + activity.slice(1)}.`];
}

async function api(path = '', method = 'GET', body = undefined) {
  const response = await fetch(API + path, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw new Error(typeof detail === 'string' ? detail : `The server answered with ${response.status}`);
  }
  return response.json();
}

export class ProgressTab {
  constructor(body) {
    this.body = body;
    this.data = null;
    this.drawn = '';
    this.timer = null;
    this.isOpen = false;
    this.isBusy = false;
    this.wantsAnother = false;
    this.choice = {};
    this.run = null; // the run that is open or still loading
    this.shown = null; // the run that is on the screen, nothing for the overview
    this.runScroll = 0;
    this.turn = 0;
    this.onVisible = () => !document.hidden && this.load();
  }

  open() {
    if (this.isOpen) return;
    this.isOpen = true;
    document.addEventListener('visibilitychange', this.onVisible);
    this.load();
  }

  close() {
    this.isOpen = false;
    this.turn += 1;
    clearTimeout(this.timer);
    document.removeEventListener('visibilitychange', this.onVisible);
  }

  async load() {
    clearTimeout(this.timer);
    const turn = ++this.turn;
    if (!document.hidden) {
      try {
        const data = await api();
        if (turn !== this.turn) return;
        this.data = data;
        this.draw();
      } catch (error) {
        if (turn !== this.turn) return;
        if (!this.data) this.body.replaceChildren(h('div', { class: 'progress-page' }, h('p', { class: 'is-error', role: 'alert' }, error.message)));
      }
    }
    if (this.isOpen) this.timer = setTimeout(() => this.load(), this.data?.exam?.status === 'running' ? BUSY_MS : QUIET_MS);
  }

  async change(work) {
    if (this.isBusy) return;
    this.isBusy = true;
    this.draw();
    try {
      await work();
      this.wantsAnother = false;
    } catch (error) {
      uiModule.showError(error.message);
    }
    this.isBusy = false;
    if (this.isOpen) await this.load();
  }

  order(body) {
    return this.change(() => api('', 'POST', body));
  }

  // Only when something changed, so a choice that is open on the screen stays open.
  draw() {
    const now = JSON.stringify([this.data, this.isBusy, this.wantsAnother]);
    if (this.shown) this.updateSteps();
    if (this.run || now === this.drawn) return;
    this.drawn = now;
    const { exam } = this.data;
    const kept = this.body.scrollTop;
    const focused = this.body.contains(document.activeElement) ? document.activeElement.dataset.key : '';
    const isForm = !exam || exam.status === 'failed' || this.wantsAnother;
    this.body.replaceChildren(h('div', { class: 'progress-page' }, isForm ? this.startForm() : this.examNodes(exam)));
    this.body.scrollTop = kept;
    if (focused) this.body.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }

  button(label, onclick, options = {}) {
    return button(label, onclick, { disabled: this.isBusy, 'data-key': label, ...options });
  }

  // ── Before the start ──

  startForm() {
    const { exam, models, model, rounds, max_rounds: most, has_projects: hasProjects, basis } = this.data;
    const chosen = { model, rounds, ...this.choice };
    const names = models.length ? models : [''];
    const pick = (key, values, name) => h('select', {
      class: 'projects-field-input', 'data-key': key,
      onchange: event => {
        this.choice[key] = key === 'rounds' ? Number(event.target.value) : event.target.value;
        if (key === 'rounds') this.body.querySelector('[data-key="exam-time"]').textContent = examTimeText(this.choice.rounds);
      },
    }, values.map(value => h('option', { value, selected: value === chosen[key] }, name(value))));
    const problem = !hasProjects ? 'Make a project in Projects first.' : !models.length ? 'Install a local model first.' : exam?.status === 'failed' ? exam.why : '';
    return [h('h1', {}, 'Exam on your own tasks'),
      h('p', {}, 'A local model does your earlier pull requests again, the old and the new way of working. The tests of the real pull request decide what is right.'),
      h('div', { class: 'progress-form' },
        h('label', { class: 'projects-field' }, 'Model', pick('model', names, name => name || 'No local model')),
        h('label', { class: 'projects-field' }, 'Rounds', pick('rounds', Array.from({ length: most }, (_, index) => index + 1), String))),
      problem && h('p', { class: 'is-error', role: 'alert' }, problem),
      h('p', { class: 'progress-muted' }, h('span', { 'data-key': 'exam-time' }, examTimeText(this.choice.rounds || rounds)),
        ' Your own chats go first, and it goes on after a restart.',
        this.wantsAnother && ' The runs of now are put away and do not count in the new exam.'),
      h('div', { class: 'progress-buttons' },
        this.button('Start', () => this.order({ do: 'start', model: this.choice.model || model, rounds: this.choice.rounds || rounds, again: this.wantsAnother }),
          { kind: 'is-main', disabled: this.isBusy || !hasProjects || !models.length }),
        this.wantsAnother && this.button('Cancel', () => {
          this.wantsAnother = false;
          this.draw();
        })),
      basis === 'new' ? this.wayInUse() : h('div', { class: 'progress-in-use' }, h('span', {}, 'Your chats and threads use the old way.'),
        this.button('Use the new way', () => this.useWay('new')))];
  }

  // ── The exam ──

  examNodes(exam) {
    const status = { running: 'Running', stopped: 'Stopped', finished: 'Finished' }[exam.status];
    const again = this.button('Begin again', () => {
      this.wantsAnother = true;
      this.draw();
    });
    const goOn = rounds => this.order({ do: 'start', rounds });
    const copy = button('Copy results', () => uiModule.copyToClipboard(resultsText(exam)), { 'data-key': 'Copy results' });
    const buttons = {
      running: [this.button('Stop', () => this.order({ do: 'stop' })), copy],
      stopped: [again, copy, this.button('Go on', () => goOn(exam.rounds), { kind: 'is-main' })],
      finished: [again, copy, exam.can_add_rounds && this.button('2 more rounds', () => goOn(exam.rounds + 2))],
    }[exam.status];
    const isReady = exam.tasks.length > 0 && (exam.done > 0 || Boolean(exam.now?.task) || exam.status !== 'running');
    return [
      h('header', { class: 'progress-top' }, h('h1', {}, 'Exam on your own tasks'),
        h('p', { class: `progress-status is-${exam.status}` }, `${status}, ${exam.model}`), h('div', { class: 'progress-buttons' }, buttons)),
      isReady ? this.runsSoFar(exam) : h('p', { class: 'progress-count' }, h('strong', {}, exam.status === 'running' ? 'Getting ready' : 'Nothing was done yet')),
      exam.now && this.nowLine(exam),
      exam.status === 'stopped' && [h('p', {}, exam.why), h('p', { class: 'progress-muted' }, 'Everything that was done stays. Only the run that was busy is done again.')],
      isReady && h('div', { class: 'progress-two' }, this.taskTable(exam), this.comparison(exam))].flat(2);
  }

  runsSoFar(exam) {
    const part = exam.total ? (100 * exam.done) / exam.total : 0;
    const bar = h('i');
    bar.style.width = `${part}%`;
    return [h('p', { class: 'progress-count' }, h('strong', {}, `${exam.done} of ${exam.total} runs`),
      exam.seconds_left !== null && h('span', {}, `about ${duration(exam.seconds_left)} of work left`)),
    h('div', { class: `progress-bar is-${exam.status}`, role: 'progressbar', 'aria-label': 'Runs that are done', 'aria-valuenow': exam.done, 'aria-valuemin': 0, 'aria-valuemax': exam.total }, bar)];
  }

  nowLine(exam) {
    const [place, activity] = nowText(exam.now, exam.tasks);
    return [h('p', {}, place && `Now: ${place} `, h('span', { class: 'progress-muted' }, activity, ' Your own chats go first.')),
      exam.now.still > 0 && h('p', { class: 'is-error' }, `Nothing changed for ${duration(exam.now.still)}.`)];
  }

  taskTable(exam) {
    const mark = (task, way, right, index) => {
      const round = index + 1;
      const isNow = exam.now?.task === task.id && exam.now.basis === way && exam.now.round === round;
      const about = `${WAY_NAMES[way]}, round ${round}: ${right === null ? (isNow ? 'busy' : 'not done yet') : right ? 'right' : 'wrong'}`;
      if (right === null) return h('span', { class: `progress-mark ${isNow ? 'is-busy' : ''}`, role: 'img', title: about, 'aria-label': about });
      return h('button', {
        type: 'button', class: `progress-mark ${right ? 'is-right' : 'is-wrong'}`, title: about, 'aria-label': `${task.title}. ${about}. Read what it did`,
        'data-key': `${task.id}/${way}/${round}`, onclick: () => this.openRun(task, way, round),
      });
    };
    return h('section', {},
      h('table', { class: 'progress-tasks' },
        h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, `${exam.tasks.length} of your earlier pull requests, done again`), WAYS.map(([, name]) => h('th', { scope: 'col' }, name)))),
        h('tbody', {}, exam.tasks.map(task => h('tr', { class: exam.now?.task === task.id ? 'is-now' : '' }, h('th', { scope: 'row' }, task.title),
          WAYS.map(([way]) => h('td', {}, h('div', { class: 'progress-marks' }, task.runs[way].map((right, index) => mark(task, way, right, index))))))))),
      h('p', { class: 'progress-muted' }, 'Click a run to read what it did.'),
      exam.left_out.length > 0 && h('details', {}, h('summary', {}, `Left out: ${exam.left_out.length}`),
        exam.left_out.map(task => h('p', {}, `${task.title}: ${task.why}`))));
  }

  comparison(exam) {
    const { result, numbers } = exam;
    const [title, text] = verdictText(result);
    const bar = way => {
      const fill = h('i');
      fill.style.width = `${result.count ? (100 * result[way]) / result.count : 0}%`;
      return h('div', { class: `progress-compare is-${way}` }, h('span', {}, WAY_NAMES[way]), h('div', {}, fill), h('strong', {}, `${result[way]} of ${result.count}`));
    };
    const rows = [
      ['Average time', own => duration(own.seconds)], ['Total time', own => duration(own.total_seconds)], ['Average steps', own => own.steps],
      ['Said done, but tests fail', own => own.said_done],
      ['Did not finish', own => own.unfinished], ['Questions', own => own.questions],
    ];
    const canUse = canUseNew(exam, this.data.basis);
    return h('section', {}, h('h2', {}, 'Right the first time'), WAYS.map(([way]) => bar(way)),
      h('p', { class: 'progress-muted' }, 'Counts the rounds that both ways did.'),
      h('div', { class: 'progress-verdict' }, h('strong', {}, title), h('p', {}, text),
        canUse && [this.button('Use the new way', () => this.useWay('new'), { kind: result.better ? 'is-main' : '' }), h('p', { class: 'progress-muted' }, 'For all your project chats and threads with a local model.')]),
      this.data.basis === 'new' && this.wayInUse(),
      h('table', { class: 'progress-numbers' },
        h('thead', {}, h('tr', {}, h('td', {}), WAYS.map(([, name]) => h('th', { scope: 'col' }, name)))),
        h('tbody', {}, rows.map(([name, value]) => h('tr', {}, h('th', { scope: 'row' }, name), WAYS.map(([way]) => h('td', {}, numbers[way] ? String(value(numbers[way])) : '-')))))));
  }

  wayInUse() {
    return h('div', { class: 'progress-in-use' }, h('span', {}, 'Your chats and threads use the new way.'), this.button('Back to the old way', () => this.useWay('old')));
  }

  useWay(way) {
    return this.change(() => api('/basis', 'PUT', { basis: way }));
  }

  // ── One run ──

  // The finished runs in the order of the table: per task, the old way and then the new way, then the rounds.
  // A run counts when it is done: in the table only null means it is still busy or not done yet.
  finishedRuns(exam) {
    const turns = [];
    exam.tasks.forEach(task => WAYS.forEach(([way]) => task.runs[way].forEach((right, index) => {
      if (right !== null) turns.push({ key: `${task.id}/${way}/${index + 1}`, task, way, round: index + 1 });
    })));
    return turns;
  }

  // The finished runs before and after this one. By key and not by the task object, because load() replaces the data.
  around(key) {
    const turns = this.data.exam?.tasks ? this.finishedRuns(this.data.exam) : [];
    const at = turns.findIndex(item => item.key === key);
    return at < 0 ? {} : { previous: turns[at - 1], next: turns[at + 1] };
  }

  // A run can become done while another one is being read.
  updateSteps() {
    const { previous, next } = this.around(this.shown.key);
    this.body.querySelector('[data-key="Previous"]')?.toggleAttribute('disabled', !previous);
    this.body.querySelector('[data-key="Next"]')?.toggleAttribute('disabled', !next);
  }

  async openRun(task, way, round) {
    const own = { key: `${task.id}/${way}/${round}` };
    // The scroll of the exam overview is kept while you walk from run to run, so "Back to the exam" always lands there.
    const scrolled = this.shown ? this.runScroll : this.body.scrollTop;
    this.runScroll = scrolled;
    this.run = own;
    const back = () => {
      this.run = null;
      this.shown = null;
      this.drawn = '';
      this.draw();
      this.body.scrollTop = scrolled;
      this.body.querySelector(`[data-key="${CSS.escape(own.key)}"]`)?.focus({ preventScroll: true });
    };
    let run;
    try {
      run = await api(`/runs/${encodeURIComponent(task.id)}/${way}/${round}`);
    } catch (error) {
      // Back to what is on the screen: an open run stays open, and the overview goes on with its updates.
      if (this.run === own) this.run = this.shown;
      uiModule.showError(error.message);
      return;
    }
    if (this.run !== own || !this.isOpen) {
      if (this.run === own) this.run = this.shown;
      return;
    }
    this.shown = own;
    const { result } = run;
    const outcome = result.passed ? 'Right the first time' : !result.ended ? `Did not finish: ${result.why}` : 'It said it was done, but the tests fail';
    const did = item => h('li', {}, `${TOOLS[item.tool] || item.tool.replaceAll('_', ' ')} `, item.on && h('code', {}, item.on));
    const backButton = button('Back to the exam', back, { symbol: 'back', 'data-key': 'Back to the exam' });
    const { previous, next } = this.around(own.key);
    const step = side => {
      const to = this.around(own.key)[side]; // looked up at the click, the data can be newer than the page
      if (to) this.openRun(to.task, to.way, to.round);
    };
    const previousButton = button('Previous', () => step('previous'), { symbol: 'back', disabled: !previous, 'data-key': 'Previous' });
    const nextButton = button('Next', () => step('next'), { symbol: 'right', disabled: !next, 'data-key': 'Next' });
    this.body.replaceChildren(h('div', { class: 'progress-page progress-run' }, h('div', { class: 'progress-buttons' }, backButton, previousButton, nextButton),
      h('h1', {}, task.title),
      h('p', { class: `progress-outcome ${result.passed ? 'is-right' : 'is-wrong'}` }, `${outcome}.`),
      h('p', { class: 'progress-muted' }, `${WAY_NAMES[way]}, round ${round}, ${duration(result.seconds)}, ${result.steps} steps, questions: ${result.questions}`),
      h('details', {}, h('summary', {}, 'The task'), markdown(run.task)),
      h('details', { open: !result.passed }, h('summary', {}, `The tests${result.count ? `: ${result.count}` : ''}`), h('pre', {}, run.tests || 'Nothing')),
      h('details', {}, h('summary', {}, 'What it changed'), run.changes ? diffNode(run.changes) : h('p', {}, 'Nothing')),
      h('h2', {}, 'What it did'),
      h('ol', { class: 'progress-steps' }, run.steps.map(step => h('li', {}, step.text && markdown(step.text), step.did.length > 0 && h('ul', {}, step.did.map(did)))))));
    this.body.scrollTop = 0;
    backButton.focus({ preventScroll: true });
  }
}
