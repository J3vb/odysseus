// The dashboard, in the place of the empty chat: the chat with Odysseus (openHome in projects.js), next to it what needs the user,
// what was found and what works, and a window on top for a question of a project.
// The server and the network at home come from dashboardModules.js.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { h, icon, button, iconButton, hideSidebarOnPhone, closeProjects, openHome, refreshHome, homeVoice, openProjectThread, whyReady, needMark, capital, withCode } from './projects.js';
import { emblem } from './dashboardChat.js';
import { Dictation } from './projectVoice.js';
import { MODULES, REFRESH_MS, call, many, messageRow } from './dashboardModules.js';
import { actionButton, actionsOf, howOften } from './problems.js';
import { CLAUDE_SOURCE, claudeParts, readClaude } from './dashboardClaude.js';
import { CREDIT_SOURCE, creditParts, readCredit } from './dashboardCredit.js';

const BUTTONS = ['sidebar-dashboard-btn', 'rail-dashboard'];
// A click on one of these shows something in the place of the dashboard.
const CHAT_BUTTONS = '#session-list, #sidebar-new-chat-btn, #rail-new-session, #sidebar-brand-btn, #mobile-new-chat-btn, #tool-compare-btn, #rail-compare';
const CLOSED_KEY = 'odysseus-dashboard-closed';
const MOST_CLOSED = 50;
// An older question still stands in the list, but does not open a window by itself.
const FRESH_S = 86_400;
const SOURCES = [
  { id: 'projects', load: () => call('/project-threads/dashboard/now'), every: 5000 },
  { id: 'problems', load: () => call('/problems'), every: 10_000 },
  { id: 'messages', load: () => call('/dashboard/alerts') },
  ...MODULES.filter(module => module.load),
  CLAUDE_SOURCE,
  CREDIT_SOURCE,
];
const COUNTED = {
  question: ['question', 'questions'], approval: ['approval', 'approvals'], ready: ['thread is ready', 'threads are ready'],
  stuck: ['thread is stuck', 'threads are stuck'], error: ['error', 'errors'],
};

let _view = null;
// Whether the dashboard comes back when Projects, Second brain or Usage is closed: yes, until the user opens a chat.
let _isHome = false;
let _timers = [];
let _shown = {};
let _data = {};
let _read = {};
// What the user opened in the column: 'home', 'messages' or nothing.
let _details = '';
// The question that the user opened from the list. Otherwise the newest one that was not closed.
let _asked = '';
let _writer = null;

const part = name => _view.querySelector(`[data-part="${name}"]`);
const keyOf = item => `${item.chat_id} ${item.question?.message_id || item.at}`;
const closedKeys = () => {
  try {
    return JSON.parse(localStorage.getItem(CLOSED_KEY)) || [];
  } catch {
    return [];
  }
};

// Only what changed is drawn again, so a click or the keyboard focus is not lost.
function changed(name, value) {
  const print = JSON.stringify(value);
  if (_shown[name] === print) return false;
  _shown[name] = print;
  return true;
}

// ── The column next to the chat ──

const unreadMessages = () => (_data.messages?.alerts || []).filter(message => !message.read);

function perProject(items) {
  const groups = new Map();
  for (const item of items) groups.set(item.project_id, [...(groups.get(item.project_id) || []), item]);
  return [...groups.values()];
}

const needWord = item => ({ question: 'asks you something', approval: 'waits for your approval', error: 'stopped with an error' }[item.kind] || whyReady(item.pull));

function needText(items) {
  const [first] = items;
  if (items.length === 1) return first.kind === 'question' && !first.is_main ? `asks about ${first.title}` : needWord(first);
  const counts = Object.entries(COUNTED).map(([kind, words]) => [items.filter(item => item.kind === kind).length, words]).filter(([count]) => count);
  return counts.map(([count, words]) => many(count, ...words)).join(', ');
}

const goTo = item => openProjectThread(item.project_id, item.is_main ? '' : item.chat_id);
const isAsking = item => item.kind === 'question' || item.kind === 'approval';

function openNeed(items) {
  const asking = items.find(isAsking);
  if (!asking) {
    goTo(items[0]);
    return;
  }
  _asked = keyOf(asking);
  draw();
  part('pop').querySelector('.dash-options button, input')?.focus();
}

function show(name) {
  _details = name;
  draw();
  if (name) part('details').querySelector('button')?.focus();
}

// Under a project stand the threads that wait, so the useful ones are one click away.
function row(key, name, state, text, open, sign, items = []) {
  return h('li', { class: items.length ? 'has-needs' : '' }, h('button', { type: 'button', class: 'dash-row', 'data-row': key, onclick: open }, emblem(name, state, sign),
    h('span', {}, h('strong', {}, name), h('small', {}, text))),
    items.length > 0 && h('ul', { class: 'dash-needs' }, items.map(item => h('li', {},
      h('button', { type: 'button', 'data-row': `need ${item.chat_id}`, onclick: () => openNeed([item]) }, needMark(item.kind),
        h('span', {}, h('strong', {}, item.is_main ? 'Main chat' : item.title), h('small', {}, withCode(item.question?.question || item.why || capital(needWord(item))))))))));
}

function columnRows() {
  const { needs = [], working = [] } = _data.projects || {};
  const unread = unreadMessages();
  const problems = MODULES.flatMap(({ id }) => _read[id]?.problems || []);
  const waits = MODULES.find(({ id }) => _read[id]?.waits);
  const notes = MODULES.filter(({ id }) => _read[id]);
  const atHome = notes.length > 0 && !problems.length && !waits;
  return [
    ['Needs you', [
      ...perProject(needs).map(items => [`need-${items[0].project_id}`, items[0].project, items.every(item => item.kind === 'error' || item.kind === 'stuck') ? 'wrong' : 'ask', needText(items), () => openProjectThread(items[0].project_id, ''), undefined, items]),
      ...(waits ? [['trust', 'Your server', 'ask', _read[waits.id].waits, () => show('home'), 'server']] : []),
    ]],
    ['Found something', [
      ...(problems.length ? [['problems', 'At home', 'wrong', problems.length > 1 ? `${problems[0]} And ${problems.length - 1} more.` : problems[0], () => show('home'), 'server']] : []),
      ...(unread.length ? [['messages', 'Messages', 'find', unread.length > 1 ? many(unread.length, 'message', 'messages') : unread[0].title, () => show('messages'), 'mail']] : []),
    ]],
    ['Working', perProject(working).map(items => [`work-${items[0].project_id}`, items[0].project, 'work',
      items.length > 1 ? `${items.length} chats at work` : items[0].is_main ? 'thinks about its answer' : items[0].title, () => goTo(items[0])])],
    ['At home', atHome ? [['home', 'Server and network', 'quiet', `${notes[0].title} ${_read[notes[0].id].note}`, () => show('home'), 'server']] : []],
  ].filter(([, rows]) => rows.length);
}

function drawColumn() {
  const groups = columnRows();
  const isQuiet = _data.projects && !groups.some(([title]) => title !== 'At home');
  if (!changed('column', [groups, isQuiet, _data.projects?.needs?.map(keyOf)])) return;
  const focused = document.activeElement?.closest?.('[data-row]')?.dataset.row;
  part('column').replaceChildren(
    ...(isQuiet ? [h('p', { class: 'dash-quiet' }, 'Nothing waits for you, and nothing is working.')] : []),
    ...groups.map(([title, rows]) => h('section', {}, h('h2', {}, title), h('ul', {}, rows.map(values => row(...values))))));
  if (focused) part('column').querySelector(`[data-row="${focused}"]`)?.focus();
}

function drawClaude() {
  const found = readClaude(_data.claude);
  if (!changed('claude', found)) return;
  part('claude').hidden = !found;
  part('claude').replaceChildren(...(found ? claudeParts(found) : []));
}

function drawCredit() {
  const found = readCredit(_data.credit);
  if (!changed('credit', found)) return;
  part('credit').hidden = !found;
  part('credit').replaceChildren(...(found ? creditParts(found) : []));
}

function drawDetails() {
  const place = part('details');
  const shown = _details === 'messages' ? unreadMessages() : MODULES.filter(({ id }) => _read[id]);
  if (!shown.length) _details = '';
  if (!changed('details', [_details, _details && _data])) return;
  place.hidden = !_details;
  if (!_details) {
    place.replaceChildren();
    return;
  }
  const focused = place.contains(document.activeElement);
  place.replaceChildren(
    h('header', {}, iconButton('Back', 'back', () => show('')), h('h2', {}, _details === 'messages' ? 'Messages' : 'At home')),
    ...(_details === 'messages' ? [h('ul', {}, shown.map(messageRow))]
      : shown.map(({ id, title }) => h('section', {}, h('div', { class: 'dash-head' }, h('h3', {}, title), h('span', { class: 'dash-muted' }, _read[id].note)), _read[id].panel()))));
  if (focused) place.querySelector('button').focus();
}

// ── The window with a question of a project ──

function questionNow() {
  const asking = (_data.projects?.needs || []).filter(isAsking);
  const closed = closedKeys();
  return asking.find(item => keyOf(item) === _asked)
    || asking.find(item => !closed.includes(keyOf(item)) && Date.now() / 1000 - item.at < FRESH_S);
}

function closeQuestion(item) {
  localStorage.setItem(CLOSED_KEY, JSON.stringify([...closedKeys().filter(key => key !== keyOf(item)), keyOf(item)].slice(-MOST_CLOSED)));
  _asked = '';
  draw();
}

async function passOn(item, answer, place) {
  const controls = [...place.querySelectorAll('button, input')];
  controls.forEach(control => { control.disabled = true; });
  try {
    await call('/project-threads/dashboard/answers', { chat_id: item.chat_id, message_id: item.question.message_id, answer });
    _asked = '';
    await refreshHome();
  } catch (error) {
    controls.forEach(control => { control.disabled = false; });
    uiModule.showError(error.message);
  }
  await load(SOURCES[0]);
}

function answerForm(item, place) {
  const field = h('input', { type: 'text', placeholder: 'Or just tell me', 'aria-label': `Answer for ${item.project}`, maxLength: 8000 });
  const attempt = async work => {
    try {
      return await work();
    } catch (error) {
      uiModule.showError(error.message);
      return null;
    }
  };
  _writer = new Dictation(field, { h, icon, attempt }, () => {
    const voice = homeVoice();
    if (!voice) throw new Error('The chat is not there yet. Try again in a moment.');
    return voice.isReady();
  });
  const writer = _writer;
  return h('form', {
    class: 'dash-tell',
    onsubmit: async event => {
      event.preventDefault();
      await attempt(() => writer.finish());
      if (field.value.trim()) await passOn(item, field.value.trim(), place);
    },
  }, field, writer.button, h('button', { type: 'submit', class: 'projects-send', title: 'Send', 'aria-label': 'Send' }, icon('send', 18)));
}

function drawQuestion() {
  const item = questionNow();
  const place = part('pop');
  if (!changed('pop', item ? [keyOf(item), item.why] : null)) return;
  _writer?.cancel();
  _writer = null;
  place.hidden = !item;
  if (!item) {
    place.replaceChildren();
    return;
  }
  const { question } = item;
  place.replaceChildren(...[
    h('header', {}, emblem(item.project, 'ask'), h('div', {}, h('h2', {}, `${item.project} needs you`), h('small', {}, item.is_main ? 'from its main chat' : `from the thread ${item.title}`)),
      iconButton('Close', 'close', () => closeQuestion(item))),
    h('p', {}, withCode(question ? question.question : item.why || 'It waits for your approval.')),
    question && h('div', { class: 'dash-options' }, question.options.map(option => h('button', {
      type: 'button', class: `projects-btn ${option.recommended ? 'is-main' : ''}`, onclick: () => passOn(item, option.label, place),
    }, h('span', {}, withCode(option.label), option.detail && h('small', {}, withCode(option.detail)))))),
    question && answerForm(item, place),
    question ? h('button', { type: 'button', class: 'dash-go', onclick: () => goTo(item) }, 'Go to the project') : button('Go to the project', () => goTo(item), { kind: 'is-main' }),
  ].filter(Boolean));
}

// ── The window with something that went wrong ──

function drawProblem() {
  const closed = closedKeys();
  const keyFor = problem => `problem ${problem.id} ${problem.opened_at}`;
  // A question of a project goes first, and there is room for one window.
  const problem = questionNow() ? null : (_data.problems?.groups?.needs || [])
    .find(item => !item.muted && !closed.includes(keyFor(item)) && Date.now() / 1000 - item.last_at < FRESH_S);
  const place = part('problem');
  if (!changed('problem', problem || null)) return;
  place.hidden = !problem;
  if (!problem) {
    place.replaceChildren();
    return;
  }
  const again = () => _view && load(SOURCES.find(({ id }) => id === 'problems'));
  const [first] = actionsOf(problem);
  place.replaceChildren(
    h('header', {}, h('div', {}, h('h2', {}, problem.title), h('small', {}, howOften(problem))),
      iconButton('Close', 'close', () => {
        localStorage.setItem(CLOSED_KEY, JSON.stringify([...closedKeys(), keyFor(problem)].slice(-MOST_CLOSED)));
        draw();
      })),
    h('p', {}, problem.why),
    h('div', { class: 'dash-options' }, first && actionButton(first, 'is-main', again),
      button('See the problem', () => document.dispatchEvent(new CustomEvent('problem-wanted', { detail: problem.id })))));
}

function draw() {
  if (!_view) return;
  _read = Object.fromEntries(MODULES.map(module => [module.id, module.read(_data)]).filter(([, found]) => found));
  drawColumn();
  drawClaude();
  drawCredit();
  drawDetails();
  drawQuestion();
  drawProblem();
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

function onDocumentClick(event) {
  if (event.target.closest(CHAT_BUTTONS)) toChat();
}

function toChat() {
  _isHome = false;
  closeDashboard();
}

function onKey(event) {
  if (event.key !== 'Escape' || !_view.contains(event.target)) return;
  if (part('pop').contains(event.target)) closeQuestion(questionNow());
  else if (_details) show('');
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
  _details = '';
  _asked = '';
  _view = h('main', { class: 'projects-view dashboard-view', id: 'dashboard-view', 'aria-label': 'Dashboard' },
    h('section', { class: 'dash-talk', 'aria-label': 'Chat with Odysseus' },
      h('div', { class: 'projects-chat', 'data-part': 'chat' }), h('div', { class: 'dash-model', 'data-part': 'home-model' })),
    h('aside', { class: 'dash-side', 'aria-label': 'What happens in your projects' },
      h('div', { class: 'dash-pop', 'data-part': 'pop', role: 'region', 'aria-label': 'A project needs you', 'aria-live': 'polite', hidden: true }),
      h('div', { class: 'dash-pop is-problem', 'data-part': 'problem', role: 'region', 'aria-label': 'Something went wrong', 'aria-live': 'polite', hidden: true }),
      h('div', { class: 'dash-column', 'data-part': 'column' }),
      h('section', { class: 'dash-claude', 'data-part': 'claude', 'aria-label': 'Claude subscription', hidden: true }),
      h('section', { class: 'dash-claude', 'data-part': 'credit', 'aria-label': 'API credit', hidden: true }),
      h('div', { class: 'dash-details', 'data-part': 'details', hidden: true })));
  document.getElementById('chat-container').after(_view);
  document.body.classList.add('dashboard-open');
  document.addEventListener('click', onDocumentClick, true);
  document.addEventListener('keydown', onKey);
  document.addEventListener('dashboard-act', onAct);
  markButtons();
  draw();
  loadAll();
  openHome(_view);
}

function closeDashboard() {
  if (!_view) return;
  _timers.forEach(clearInterval);
  _timers = [];
  _writer?.cancel();
  _writer = null;
  document.removeEventListener('click', onDocumentClick, true);
  document.removeEventListener('keydown', onKey);
  document.removeEventListener('dashboard-act', onAct);
  document.body.classList.remove('dashboard-open');
  _view.remove();
  _view = null;
  closeProjects();
  markButtons();
}

function init() {
  document.head.append(h('link', { rel: 'stylesheet', href: '/static/css/dashboard.css' }));
  for (const id of BUTTONS) document.getElementById(id)?.addEventListener('click', openDashboard);
  for (const opened of ['projects-opened', 'usage-opened', 'second-brain-opened']) document.addEventListener(opened, closeDashboard);
  document.addEventListener('open-dashboard', openDashboard);
  // Search results, notifications and links in a chat open a chat too.
  window.addEventListener('odysseus:session-changed', ({ detail }) => detail?.sessionId && toChat());
  document.addEventListener('view-left', () => _isHome && openDashboard());
  document.addEventListener('visibilitychange', () => !document.hidden && _view && loadAll());
  // A link to a chat, a project, a document or a tool shows that, and not the dashboard.
  const { pathname, search, hash } = window.location;
  if (pathname.endsWith('/') && !search && !hash) openDashboard();
}

init();
