// What went wrong in Odysseus: the tab Problems of Usage and storage, and the number in the sidebar.
// Talks to /api/problems (routes/problem_routes.py).

import uiModule from './ui.js?v=20260916largetoolscroll1';
import settingsModule from './settings.js?v=20260912writingstyle3';
import { h, button, iconButton, openProjects, openProjectThread } from './projects.js';

const GROUPS = [['needs', 'Needs you'], ['trying', 'Odysseus is trying again'], ['noted', 'Errors in the log'], ['solved', 'Solved']];
const DOTS = { needs: 'is-wrong', trying: 'is-trying', noted: 'is-noted', solved: '' };
const PARTS = { on: ['', 'works'], wrong: ['is-wrong', 'has a problem'], off: ['is-off', 'not in use'] };
const FEW = 5;
const GO_ON = 'Go on with your task from where you stopped.';

export async function callProblems(path = '', body = undefined, api = '/api/problems') {
  const response = await fetch(`${window.location.origin}${api}${path}`, {
    method: body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body),
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : `The server answered with ${response.status}`);
  return answer;
}

// ── Texts ──

const time = (seconds, more = {}) => new Date(seconds * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', ...more });

function dayOf(seconds, now) {
  const date = new Date(seconds * 1000);
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === now.toDateString()) return '';
  if (date.toDateString() === yesterday.toDateString()) return 'yesterday';
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}

export function moment(seconds, now = new Date()) {
  return [dayOf(seconds, now), time(seconds)].filter(Boolean).join(' ');
}

export function howOften({ count, opened_at: first, last_at: last }, now = new Date()) {
  return count > 1 ? `${count} times since ${moment(first, now)}` : moment(last, now);
}

export function lineOf(problem, now = new Date()) {
  if (problem.status === 'solved') return `${problem.solved_how}, ${moment(problem.solved_at, now)}`;
  return `${problem.source}, ${howOften(problem, now)}`;
}

export function forClaude(problem) {
  const times = problem.times.map(item => `- ${new Date(item.at * 1000).toISOString()} ${item.text}`);
  return [`Problem in Odysseus: ${problem.title}`, `Part: ${problem.source}`, `How often: ${problem.count}`, problem.why, '', 'What happened:', ...times,
    '', 'The error itself:', problem.detail || problem.why].join('\n');
}

// ── What the user can do ──

function openChat(target) {
  if (target === 'dashboard') document.dispatchEvent(new Event('open-dashboard'));
  else openProjectThread(...target.split('/'));
}

async function goOn({ stuck }) {
  for (const chat of stuck) await callProblems(`/chats/${chat}/messages`, { text: GO_ON }, '/api/project-threads');
}

// The first one solves it most likely, so it gets the color.
export function actionsOf(problem) {
  const { action, target, stuck = [], status } = problem;
  const isOpen = status === 'needs' || status === 'trying';
  const again = {
    task: () => callProblems(`/${target}/run`, {}, '/api/tasks'),
    schedule: () => callProblems(`/${target.split('/')[1]}/run`, {}, '/api/project-threads/schedules'),
  }[action] || (stuck.length && (() => goOn(problem)));
  const found = [];
  if (isOpen && again) found.push({ label: 'Try again', done: 'Odysseus tries it again', work: again });
  if (action === 'laptop') found.push({ label: 'See what is running', work: () => document.dispatchEvent(new Event('laptop-programs-wanted')) });
  if (action === 'chat') found.push({ label: target === 'dashboard' ? 'Open the dashboard' : 'Open the chat', work: () => openChat(target) });
  if (action === 'project' || action === 'schedule') found.push({ label: 'Open the project', work: () => openProjects(target.split('/')[0]) });
  if (action === 'task') found.push({ label: 'Open Tasks', work: () => document.getElementById('tool-tasks-btn')?.click() });
  if (action === 'updates') found.push({ label: 'Open Updates', work: () => settingsModule.open('system') });
  return found;
}

export function actionButton({ label, work, done }, kind, after = () => {}) {
  const node = button(label, async () => {
    node.disabled = true;
    try {
      await work();
      if (done) uiModule.showToast(done);
    } catch (error) {
      uiModule.showError(error.message);
    }
    node.disabled = false;
    after();
  }, { kind });
  return node;
}

// ── The tab ──

export class ProblemsTab {
  constructor(body) {
    this._body = body;
    this._shown = '';
    this._open = 0;
    this._isOnPhone = false;
    this._all = new Set();
  }

  // Only what changed is drawn again, so a click or the keyboard focus is not lost.
  async load() {
    const report = await callProblems();
    const items = GROUPS.flatMap(([id]) => report.groups[id]);
    if (!items.some(item => item.id === this._open) && !this._wanted) this._open = items[0]?.id || 0;
    const problem = this._open ? await callProblems(`/${this._open}`).catch(() => null) : null;
    this._wanted = false;
    if (!this._body.isConnected) return;
    this._data = [report, problem];
    this.draw();
  }

  want(id) {
    this._open = id;
    this._wanted = true;
    this._isOnPhone = true;
  }

  draw(always = false) {
    const [report, problem] = this._data;
    const { checked_at: checked, ...rest } = report;
    const print = JSON.stringify([rest, problem, this._open, this._isOnPhone]);
    if (print !== this._shown || always) {
      this._shown = print;
      const [list, detail] = ['.problems-list', '.problems-detail'].map(name => this._body.querySelector(name)?.scrollTop || 0);
      const focused = this._body.contains(document.activeElement) && document.activeElement.dataset.key;
      this._body.replaceChildren(h('div', { class: `problems ${this._isOnPhone ? 'is-detail' : ''}` }, this._parts(report),
        h('div', { class: 'problems-panes' }, this._list(report.groups), this._detail(problem))));
      this._body.querySelector('.problems-list').scrollTop = list;
      this._body.querySelector('.problems-detail').scrollTop = detail;
      if (focused) this._body.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus();
    }
    this._body.querySelector('.problems-checked').textContent = checked ? `Checked at ${time(checked)}` : 'Not checked yet';
  }

  _parts({ parts }) {
    return h('div', { class: 'problems-parts' }, h('ul', {}, parts.map(({ name, state }) => {
      const [kind, words] = PARTS[state];
      return h('li', { class: kind, title: `${name}: ${words}` }, h('span', { class: 'problems-dot', 'aria-hidden': 'true' }), name, h('span', { class: 'visually-hidden' }, `, ${words}`));
    })), h('span', { class: 'usage-muted problems-checked' }));
  }

  _list(groups) {
    const shown = GROUPS.filter(([id]) => groups[id].length);
    return h('div', { class: 'problems-list' },
      !groups.needs.length && !groups.trying.length && h('p', { class: 'problems-fine' }, 'Nothing needs you now.'),
      shown.map(([id, title]) => {
        const all = this._all.has(id) || id === 'needs';
        const items = all ? groups[id] : groups[id].slice(0, FEW);
        return h('section', {}, h('h3', {}, title), h('ul', {}, items.map(item => this._row(item))),
          items.length < groups[id].length && h('button', { type: 'button', class: 'problems-more', 'data-key': `more-${id}`, onclick: () => { this._all.add(id); this.draw(true); } }, `Show ${groups[id].length - items.length} more`));
      }),
      h('button', { type: 'button', class: 'problems-more', 'data-key': 'log', onclick: () => settingsModule.open('system') }, 'Show the full log'));
  }

  _row(problem) {
    return h('li', {}, h('button', {
      type: 'button', class: 'problems-row', 'data-key': `row-${problem.id}`, 'aria-current': problem.id === this._open ? 'true' : undefined,
      onclick: () => {
        this._open = problem.id;
        this._isOnPhone = true;
        this.refresh();
      },
    }, h('span', { class: `problems-dot ${DOTS[problem.status]}`, 'aria-hidden': 'true' }), h('span', {}, h('strong', {}, problem.title), h('small', {}, lineOf(problem)))));
  }

  async refresh() {
    try {
      await this.load();
    } catch (error) {
      uiModule.showError(error.message);
    }
    document.dispatchEvent(new Event('problems-changed'));
  }

  _detail(problem) {
    if (!problem) return h('div', { class: 'problems-detail' }, h('p', { class: 'usage-muted' }, this._open ? 'This problem is not there any more.' : 'When something goes wrong, it shows here.'));
    const again = () => this.refresh();
    const change = what => callProblems(`/${problem.id}`, { do: what });
    const stuck = problem.stuck.length;
    const ask = async () => {
      await callProblems(`/${problem.id}/ask`, {});
      document.dispatchEvent(new Event('open-dashboard'));
    };
    const text = (label, work) => actionButton({ label, work }, 'problems-plain', again);
    return h('div', { class: 'problems-detail' },
      h('div', { class: 'problems-back' }, iconButton('Back to the list', 'back', () => { this._isOnPhone = false; this.draw(); })),
      h('h2', {}, problem.title),
      h('p', { class: 'usage-muted' }, [lineOf(problem), stuck > 0 && `${stuck} ${stuck === 1 ? 'chat waits' : 'chats wait'} for it`].filter(Boolean).join('. ')),
      problem.status === 'noted' && h('p', { class: 'usage-muted' }, 'Odysseus went on after this error. It only matters when something does not work.'),
      problem.why && h('p', { class: 'problems-why' }, problem.why),
      h('div', { class: 'problems-buttons' },
        actionsOf(problem).map((action, index) => actionButton(action, index ? '' : 'is-main', again)),
        actionButton({ label: 'Let Odysseus look into it', work: ask }, '')),
      h('h3', {}, 'What happened'),
      h('ol', { class: 'problems-times' }, problem.times.map(item => h('li', {},
        h('time', {}, [dayOf(item.at, new Date()), time(item.at, { second: '2-digit' })].filter(Boolean).join(' ')),
        item.project_id && item.chat_id && problem.target !== 'dashboard'
          ? h('button', { type: 'button', class: 'problems-chat', onclick: () => openProjectThread(item.project_id, item.chat_id) }, item.text) : h('span', {}, item.text)))),
      problem.detail && h('h3', {}, 'The error itself'),
      problem.detail && h('pre', { tabIndex: 0 }, problem.detail),
      h('div', { class: 'problems-buttons' },
        button('Copy for Claude', () => uiModule.copyToClipboard(forClaude(problem))),
        problem.status !== 'solved' && text('Mark as solved', () => change('solved')),
        problem.status !== 'noted' && (problem.muted ? text('Notify me about this again', () => change('unmute')) : text('Do not notify me about this', () => change('mute')))));
  }
}

// ── The number in the sidebar ──

export function showCount(ids) {
  const EVERY_MS = 20_000;
  let timer = null;
  const update = async () => {
    clearTimeout(timer);
    if (!document.hidden) {
      try {
        const { count } = await callProblems('/count');
        for (const id of ids) {
          const place = document.getElementById(id);
          place?.querySelector('.problems-count')?.remove();
          if (count) place?.append(h('span', { class: 'problems-count', title: `${count} ${count === 1 ? 'problem needs' : 'problems need'} you` }, String(count)));
        }
      } catch { /* not signed in, or Odysseus is away for a moment */ }
    }
    timer = setTimeout(update, EVERY_MS);
  };
  document.addEventListener('problems-changed', update);
  document.addEventListener('visibilitychange', () => !document.hidden && update());
  update();
}
