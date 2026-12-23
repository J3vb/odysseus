// The dashboard, in the place of the empty chat: a living board of the home (dashboardBoard.js) with what the user needs around it.
// What is on it comes from dashboardModules.js. A browser without 3D, and a phone below the board, shows the panels in one list.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { h, icon, hideSidebarOnPhone, closeProjects } from './projects.js';
import { MODULES, REFRESH_MS, call, many, messageRow, threadRow } from './dashboardModules.js';

const BUTTONS = ['sidebar-dashboard-btn', 'rail-dashboard'];
// A click on one of these shows something in the place of the dashboard.
const CHAT_BUTTONS = '#session-list, #sidebar-new-chat-btn, #rail-new-session, #sidebar-brand-btn, #mobile-new-chat-btn, #tool-compare-btn, #rail-compare';
const NARROW = '(max-width: 1000px)';
const SOURCES = [{ id: 'messages', load: () => call('/dashboard/alerts') }, ...MODULES.filter(module => module.load)];

let _view = null;
// Whether the dashboard comes back when Projects or Usage is closed: yes, until the user opens a chat.
let _isHome = false;
let _timers = [];
let _shown = {};
let _data = {};
let _read = {};
let _board = null;
let _sizes = null;
// The module in the panel: null is the overview, undefined is nothing chosen yet.
let _chosen;

const part = name => _view.querySelector(`[data-part="${name}"]`);
const chosen = () => (_chosen === undefined ? MODULES.find(({ id }) => _read[id]?.urgent)?.id || null : _read[_chosen] ? _chosen : null);

// ── What there is to say ──

function headline() {
  const problems = MODULES.flatMap(({ id }) => (_read[id]?.problems || []).map(text => ({ text, id })));
  const waiting = _data.projects?.waiting?.length || 0;
  const unread = _data.messages?.unread || 0;
  const lines = [
    ...problems.slice(0, 2),
    problems.length > 2 && { text: `And ${many(problems.length - 2, 'more problem', 'more problems')}.`, id: problems[2].id },
    waiting > 0 && { text: many(waiting, 'thread waits for you.', 'threads wait for you.'), id: 'projects' },
    unread > 0 && { text: many(unread, 'new message.', 'new messages.'), id: null },
  ].filter(Boolean);
  if (lines.length) return lines;
  if (SOURCES.some(({ id }) => !(id in _data))) return [{ text: 'One moment, looking around.' }];
  return [_data.server?.connected && { text: 'Your server is fine.', id: 'server' }, { text: 'Nothing waits for you.' }].filter(Boolean);
}

function overview() {
  const { waiting = [], working = [] } = _data.projects || {};
  const unread = (_data.messages?.alerts || []).filter(message => !message.read);
  const list = (title, rows) => rows.length > 0 && h('section', {}, h('h3', {}, title), h('ul', { class: 'dash-rows' }, rows));
  return [list('Waits for you', [...unread.map(messageRow), ...waiting.map(threadRow)]), list('Working now', working.map(threadRow))].filter(Boolean);
}

function state({ items = [], urgent }) {
  const states = items.map(item => item.state);
  return urgent ? 'waits' : ['wrong', 'waits', 'busy', 'ok'].find(name => states.includes(name)) || (items.length ? 'off' : 'ok');
}

// ── Drawing ──

// Only what changed is drawn again, so a click or the keyboard focus is not lost.
function changed(name, value) {
  const print = JSON.stringify(value);
  if (_shown[name] === print) return false;
  _shown[name] = print;
  return true;
}

function draw() {
  if (!_view) return;
  _read = Object.fromEntries(MODULES.map(module => [module.id, module.read(_data)]).filter(([, found]) => found));
  const lines = headline();
  if (changed('headline', lines)) {
    part('headline').replaceChildren(...lines.flatMap(({ text, id }) => [
      id === undefined ? h('span', {}, text) : h('button', { type: 'button', onclick: () => choose(id) }, text), ' ']).slice(0, -1));
  }
  const now = chosen();
  const shown = MODULES.filter(({ id }) => _read[id]);
  if (changed('modules', shown.map(({ id }) => [id, _read[id].note, state(_read[id]), id === now]))) {
    const focused = document.activeElement?.closest?.('[data-module]')?.dataset.module;
    part('modules').replaceChildren(...shown.map(({ id, title }) => h('button', {
      type: 'button', class: `dash-module is-${state(_read[id])}`, 'data-module': id, 'aria-pressed': String(id === now), onclick: () => choose(id === chosen() ? null : id),
    }, h('span', { class: 'dash-led' }), h('strong', {}, title), h('span', {}, _read[id].note))));
    if (focused) part('modules').querySelector(`[data-module="${focused}"]`)?.focus();
  }
  drawPanels(shown, now);
  _board?.update(shown.filter(({ id }) => _read[id].items?.length).map(({ id, title, link }) => ({ id, title, link, items: _read[id].items })),
    { state: 'ok', levels: _read.core?.levels || [] });
  _board?.focus(now);
  measure();
}

function drawPanels(shown, now) {
  const panels = part('panels');
  for (const { id, title, make, sources } of [
    { id: 'overview', make: overview, sources: [_data.messages, _data.projects] },
    ...shown.map(module => ({ ...module, make: _read[module.id].panel, sources: [_data[module.id] || _data[module.link], _read[module.id].note] })),
  ]) {
    let panel = panels.querySelector(`[data-panel="${id}"]`);
    if (!panel) {
      panel = h('section', { class: 'dash-panel', 'data-panel': id, 'aria-label': title || 'Overview' });
      panels.append(panel);
    }
    if (changed(`panel-${id}`, sources)) {
      const content = make();
      panel.replaceChildren(...[title && h('header', { class: 'dash-head' }, h('h2', {}, title), h('span', { class: 'dash-muted' }, _read[id].note),
        h('button', { type: 'button', class: 'projects-icon-btn dash-close', title: 'Close', 'aria-label': `Close ${title}`, onclick: () => choose(null) }, icon('close', 18))), ...content].filter(Boolean));
      panel.classList.toggle('is-empty', !content.length);
    }
    panel.classList.toggle('is-chosen', id === (now || 'overview'));
  }
  const known = ['overview', ...shown.map(({ id }) => id)];
  for (const panel of panels.querySelectorAll('.dash-panel')) {
    if (known.includes(panel.dataset.panel)) continue;
    delete _shown[`panel-${panel.dataset.panel}`];
    panel.remove();
  }
  // On a phone the panels stand below each other: the chosen one, then the order of the modules.
  for (const [at, id] of known.entries()) panels.querySelector(`[data-panel="${id}"]`).style.order = id === now ? -1 : at;
}

function choose(id) {
  _chosen = id;
  draw();
}

// The board stays in the part of the screen that no text covers.
function measure() {
  if (!_board) return;
  if (window.matchMedia(NARROW).matches) {
    _board.setFree({ left: 6, top: 6, right: 6, bottom: 6 });
    return;
  }
  const whole = _view.getBoundingClientRect();
  const panel = part('panels').querySelector('.dash-panel.is-chosen:not(.is-empty)');
  // The board fades out below the headline, so that the words stay readable.
  const top = part('headline').getBoundingClientRect().bottom - whole.top;
  _view.style.setProperty('--dash-top', `${Math.round(top)}px`);
  _board.setFree({
    left: 24, top: top + 14,
    right: panel ? whole.right - panel.getBoundingClientRect().left + 12 : 24,
    bottom: whole.bottom - _view.querySelector('.dash-dock').getBoundingClientRect().top - 8,
  });
}

function hover(found) {
  const tip = part('tip');
  tip.hidden = !found;
  if (!found) return;
  const { item, x, y } = found;
  tip.replaceChildren(h('strong', {}, item.name), ...(item.lines || []).filter(Boolean).map(line => h('span', {}, line)));
  const [width, height] = [tip.offsetWidth, tip.offsetHeight];
  tip.style.transform = `translate(${Math.round(Math.min(x + 18, _view.clientWidth - width - 12))}px, ${Math.round(Math.max(8, y - height - 14))}px)`;
}

function pick({ zone, item }) {
  if (item?.open) item.open();
  else choose(zone && _read[zone] ? zone : null);
}

async function startBoard() {
  const view = _view;
  try {
    if (!document.createElement('canvas').getContext('webgl2')) throw new Error('this browser has no WebGL 2');
    const { createBoard } = await import('./dashboardBoard.js');
    if (view !== _view) return;
    const board = await createBoard(part('stage'), { onHover: hover, onPick: pick });
    if (view !== _view) {
      board.dispose();
      return;
    }
    _board = board;
    view.classList.add('has-board');
    draw();
  } catch (error) {
    // Without 3D the panels say the same.
    console.warn('The dashboard has no board:', error.message);
    view.classList.add('is-list');
  }
}

// ── Loading ──

async function load(source) {
  const view = _view;
  try {
    _data[source.id] = await source.load();
  } catch (error) {
    // What was known stays on the screen. The next round tries again.
    if (!_data[source.id]) _data[source.id] = source.id === 'server' ? { connected: false, reason: error.message } : {};
  }
  if (view === _view) draw();
}

function loadAll() {
  _timers.forEach(clearInterval);
  _timers = SOURCES.map(source => setInterval(() => !document.hidden && load(source), source.every || REFRESH_MS));
  if (!document.hidden) SOURCES.forEach(load);
}

async function onAct({ detail: { name, work } }) {
  try {
    await work();
  } catch (error) {
    uiModule.showError(error.message);
  }
  await load(SOURCES.find(({ id }) => id === name));
}

// ── Opening and closing ──

function markButtons() {
  for (const id of BUTTONS) {
    const node = document.getElementById(id);
    node?.classList.toggle('active', Boolean(_view));
    if (_view) node?.setAttribute('aria-current', 'page');
    else node?.removeAttribute('aria-current');
  }
}

function askForm() {
  const send = () => {
    const text = field.value.trim();
    if (!text) return;
    toChat();
    document.dispatchEvent(new CustomEvent('dashboard-ask', { detail: text }));
  };
  const field = h('textarea', {
    class: 'projects-input', rows: 1, placeholder: 'Ask something in a new chat', 'aria-label': 'Ask something in a new chat',
    onkeydown: event => {
      if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      send();
    },
  });
  return h('form', { class: 'dash-ask', onsubmit: event => { event.preventDefault(); send(); } }, field,
    h('button', { type: 'submit', class: 'projects-send', title: 'Send', 'aria-label': 'Send' }, icon('send', 18)));
}

function onDocumentClick(event) {
  if (event.target.closest(CHAT_BUTTONS)) toChat();
}

function toChat() {
  _isHome = false;
  closeDashboard();
}

function onKey(event) {
  if (event.key === 'Escape' && chosen() && _view.contains(event.target)) choose(null);
}

function openDashboard() {
  hideSidebarOnPhone();
  if (_view) return;
  _isHome = true;
  // Without the chat in the address, a reload shows the dashboard again.
  window.history.replaceState(null, '', window.location.pathname);
  closeProjects();
  document.dispatchEvent(new Event('dashboard-opened'));
  _shown = {};
  _chosen = undefined;
  _view = h('main', { class: 'projects-view dashboard-view', id: 'dashboard-view', 'aria-label': 'Dashboard' },
    h('canvas', { class: 'dash-stage', 'data-part': 'stage', 'aria-hidden': 'true' }),
    h('h1', { 'data-part': 'headline', 'aria-live': 'polite' }),
    h('div', { class: 'dash-dock' }, askForm(), h('nav', { class: 'dash-modules', 'data-part': 'modules', 'aria-label': 'Parts of the dashboard' })),
    h('div', { class: 'dash-panels', 'data-part': 'panels' }),
    h('div', { class: 'dash-tip', 'data-part': 'tip', hidden: true, 'aria-hidden': 'true' }));
  document.getElementById('chat-container').after(_view);
  document.body.classList.add('dashboard-open');
  document.addEventListener('click', onDocumentClick, true);
  document.addEventListener('keydown', onKey);
  document.addEventListener('dashboard-act', onAct);
  _sizes = new ResizeObserver(measure);
  _sizes.observe(_view);
  markButtons();
  draw();
  loadAll();
  startBoard();
  if (window.innerWidth >= 768) _view.querySelector('textarea').focus({ preventScroll: true });
}

function closeDashboard() {
  if (!_view) return;
  _timers.forEach(clearInterval);
  _timers = [];
  _sizes.disconnect();
  _board?.dispose();
  _board = null;
  document.removeEventListener('click', onDocumentClick, true);
  document.removeEventListener('keydown', onKey);
  document.removeEventListener('dashboard-act', onAct);
  document.body.classList.remove('dashboard-open');
  _view.remove();
  _view = null;
  markButtons();
}

function init() {
  document.head.append(h('link', { rel: 'stylesheet', href: '/static/css/dashboard.css' }));
  for (const id of BUTTONS) document.getElementById(id)?.addEventListener('click', openDashboard);
  for (const opened of ['projects-opened', 'usage-opened']) document.addEventListener(opened, closeDashboard);
  // Search results, notifications and links in a chat open a chat too.
  window.addEventListener('odysseus:session-changed', ({ detail }) => detail?.sessionId && toChat());
  document.addEventListener('view-left', () => _isHome && openDashboard());
  document.addEventListener('visibilitychange', () => !document.hidden && _view && loadAll());
  // A link to a chat, a project, a document or a tool shows that, and not the dashboard.
  const { pathname, search, hash } = window.location;
  if (pathname.endsWith('/') && !search && !hash) openDashboard();
}

init();
