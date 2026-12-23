// The dashboard, in the place of the empty chat: what waits for the user, the Unraid server and the home network.
// Talks to /api/dashboard (routes/dashboard_routes.py) and to the threads of the projects.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import settingsModule from './settings.js?v=20260912writingstyle3';
import { h, icon, button, ago, hideSidebarOnPhone, closeProjects, openProjectThread, threadsNow } from './projects.js';

const API = `${window.location.origin}/api/dashboard`;
const REFRESH_MS = 30_000;
const DISK_FULL = 95;
const BUSY = 90;
const BUTTONS = ['sidebar-dashboard-btn', 'rail-dashboard'];
// A click on one of these shows something in the place of the dashboard.
const CHAT_BUTTONS = '#session-list, #sidebar-new-chat-btn, #rail-new-session, #sidebar-brand-btn, #mobile-new-chat-btn, #tool-compare-btn, #rail-compare';
const DISK_PROBLEMS = {
  DISK_DSBL: 'is disabled', DISK_DSBL_NEW: 'is disabled', DISK_NP_DSBL: 'is missing', DISK_NP_MISSING: 'is missing',
  DISK_INVALID: 'is not valid', DISK_WRONG: 'is the wrong disk', DISK_NEW: 'is new',
};
const UNRAID_PARTS = {
  system: 'the version', load: 'CPU and memory', array: 'the disks', parity: 'the parity check', docker: 'the containers', vms: 'the virtual machines',
};
const LOADERS = {
  threads: threadsNow,
  messages: () => call('/alerts'),
  unraid: () => call('/unraid'),
  network: () => call('/network'),
};

let _view = null;
// Whether the dashboard comes back when Projects or Usage is closed: yes, until the user opens a chat.
let _isHome = false;
let _timer = null;
let _shown = {};
let _data = {};

async function call(path, method = 'GET', body = undefined) {
  const response = await fetch(API + path, {
    method, credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body),
  });
  const answer = await response.json().catch(() => null);
  if (response.status === 403 && method === 'GET') return { hidden: true };
  if (!response.ok) throw new Error(typeof answer?.detail === 'string' ? answer.detail : `The server answered with ${response.status}`);
  return answer;
}

// ── Words and numbers ──

const many = (count, one, more) => `${count} ${count === 1 ? one : more}`;
const percent = (part, whole) => Math.min(100, Math.round((100 * part) / whole));

// Disks are sold in steps of 1000, and Unraid counts the same way.
function size(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let step = 0;
  let value = bytes;
  while (value >= 1000 && step < units.length - 1) {
    value /= 1000;
    step += 1;
  }
  return `${value.toFixed(value >= 100 || step < 4 ? 0 : 1).replace('.0', '')} ${units[step]}`;
}

function diskName(name) {
  const [, word, number] = /^(disk|parity|cache)(\d*)$/.exec(name) || [];
  return word ? `${word[0].toUpperCase()}${word.slice(1)}${number && ` ${number}`}` : name;
}

const diskProblem = disk => (disk.status === 'DISK_OK' || !disk.status ? '' : DISK_PROBLEMS[disk.status] || 'has a problem');
const isUnhealthy = item => /unhealthy/i.test(item.status || '');

function serverProblems(unraid) {
  if (!unraid || unraid.hidden || unraid.setup) return [];
  if (unraid.certificate) return ['Your server waits for your trust.'];
  if (!unraid.connected) return ['Your server cannot be reached.'];
  const { array, parity } = unraid;
  return [
    ...(array && array.state !== 'STARTED' ? ['The disks of your server are off.'] : []),
    ...(array?.disks || []).filter(diskProblem).map(disk => `${diskName(disk.name)} ${diskProblem(disk)}.`),
    ...(parity?.errors ? [`The parity check found ${many(parity.errors, 'error', 'errors')}.`] : []),
    ...(unraid.docker || []).filter(isUnhealthy).map(item => `${item.name} is unhealthy.`),
  ];
}

function headline() {
  const { threads, messages, unraid } = _data;
  const problems = serverProblems(unraid);
  const waiting = threads?.waiting?.length || 0;
  const unread = messages?.unread || 0;
  const lines = [
    ...problems.slice(0, 2),
    problems.length > 2 && `Your server has ${many(problems.length - 2, 'more problem', 'more problems')}.`,
    waiting > 0 && many(waiting, 'thread waits for you.', 'threads wait for you.'),
    unread > 0 && many(unread, 'new message.', 'new messages.'),
  ].filter(Boolean);
  if (lines.length) return lines;
  if (Object.keys(LOADERS).some(part => !(part in _data))) return ['One moment, looking around.'];
  return [unraid?.connected && 'Your server is fine.', 'Nothing waits for you.'].filter(Boolean);
}

// ── The parts of the page ──

function heading(title, note, ...rest) {
  return h('header', { class: 'dash-head' }, h('h2', {}, title), note && h('span', { class: 'dash-muted' }, note), ...rest);
}

function threadRow(item) {
  return h('li', {}, h('button', { type: 'button', class: 'dash-row', onclick: () => openProjectThread(item.projectId, item.id) },
    h('span', { class: `projects-dot is-${item.dot}` }),
    h('span', { class: 'dash-row-text' }, h('strong', {}, item.title), h('span', {}, item.why)),
    h('span', { class: 'dash-row-side' }, h('span', {}, item.project), h('span', {}, ago(item.at)))));
}

function messageRow(message) {
  const read = async () => {
    await attempt(() => call('/alerts/read', 'POST', { id: message.id }));
    await load('messages');
  };
  const kind = { warn: 'waiting', error: 'error' }[message.level] || 'done';
  return h('li', { class: 'dash-row' },
    h('span', { class: `projects-dot is-${kind}` }),
    h('span', { class: 'dash-row-text' }, h('strong', {}, message.title), message.body && h('span', {}, message.body)),
    h('span', { class: 'dash-row-side' }, message.source && h('span', {}, message.source), message.created_at && h('span', {}, ago(Date.parse(message.created_at) / 1000))),
    button('Got it', read, { 'aria-label': `Got it: ${message.title}` }));
}

function waitingPart() {
  const { waiting = [], working = [] } = _data.threads || {};
  const unread = (_data.messages?.alerts || []).filter(message => !message.read);
  const rows = [...unread.map(messageRow), ...waiting.map(threadRow)];
  return [
    rows.length > 0 && h('section', { 'aria-label': 'Waits for you' }, heading('Waits for you'), h('ul', { class: 'dash-rows' }, rows)),
    working.length > 0 && h('section', { 'aria-label': 'Working now' }, heading('Working now'),
      h('ul', { class: 'dash-names is-wide' }, working.map(item => h('li', {}, h('span', { class: 'projects-dot is-running' }),
        h('button', { type: 'button', onclick: () => openProjectThread(item.projectId, item.id) }, item.title), h('small', {}, `${item.project}, ${ago(item.at)}`))))),
  ];
}

function bay(disk) {
  const problem = diskProblem(disk);
  const full = disk.size ? percent(disk.used || 0, disk.size) : null;
  const state = problem ? 'is-wrong' : full >= DISK_FULL ? 'is-full' : '';
  const tray = h('div', { class: 'dash-tray' }, h('span', { class: 'dash-led' }), full !== null && h('span', { class: 'dash-fill' }));
  tray.style.setProperty('--full', `${full || 0}%`);
  return h('li', { class: `dash-bay ${state} is-${disk.kind}` }, tray,
    h('strong', {}, diskName(disk.name)),
    state && h('span', { class: 'dash-wrong' }, problem.replace(/^(is|has) /, '') || 'almost full'),
    full !== null && h('span', {}, `${full}% of ${size(disk.size)}`),
    !problem && h('span', { class: 'dash-muted' }, disk.temp ? `${Math.round(disk.temp)} °C` : 'asleep'));
}

function meter(label, value, note = '') {
  const bar = h('span', { class: `dash-meter ${value >= BUSY ? 'is-full' : ''}` }, h('span', {}));
  bar.firstChild.style.width = `${value}%`;
  return h('div', { class: 'dash-reading' }, h('dt', {}, label), h('dd', {}, h('strong', {}, `${Math.round(value)}%`), note && h('span', { class: 'dash-muted' }, note), bar));
}

function readings({ array, load, parity }) {
  return h('dl', { class: 'dash-readings' },
    array?.total > 0 && meter('Storage', percent(array.used, array.total), `${size(array.total - array.used)} free`),
    typeof load?.cpu === 'number' && meter('CPU', load.cpu),
    typeof load?.memory === 'number' && meter('Memory', load.memory),
    parity?.status === 'RUNNING' && meter('Parity check', parity.progress || 0));
}

function programs(title, items) {
  if (!items?.length) return null;
  const running = item => item.state === 'RUNNING';
  const rank = item => (isUnhealthy(item) ? 0 : running(item) ? 1 : 2);
  const sorted = [...items].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  return h('section', { class: 'dash-programs', 'aria-label': title }, heading(title, `${items.filter(running).length} of ${items.length} running`),
    h('ul', { class: 'dash-names' }, sorted.map(item => {
      const state = isUnhealthy(item) ? 'unhealthy' : running(item) ? '' : { SHUTOFF: 'off', PAUSED: 'paused' }[item.state] || 'stopped';
      return h('li', { class: ['is-wrong', '', 'is-off'][rank(item)], title: item.status || '' }, h('span', { class: 'dash-led' }), h('span', {}, item.name), state && h('small', {}, state));
    })));
}

function trustPart({ certificate, reason }) {
  const trust = async () => {
    await attempt(() => call('/unraid/certificate', 'POST', { fingerprint: certificate.fingerprint }));
    await load('unraid');
  };
  return h('div', { class: 'dash-notice' }, h('p', {}, reason, ' ', certificate.changed
    ? 'Only trust it when you changed this yourself, for example by installing Unraid again.'
    : 'When you trust it, Odysseus remembers it and sends your key to this server only.'),
  h('p', { class: 'dash-muted dash-print' }, `Fingerprint ${certificate.fingerprint.match(/../g).join(':')}`),
  button('Trust this certificate', trust, { kind: 'is-main' }));
}

function serverPart() {
  const { unraid } = _data;
  if (!unraid || unraid.hidden) return [];
  const part = (...content) => h('section', { class: 'dash-server', 'aria-label': 'Server' }, content);
  const toParameters = label => button(label, () => settingsModule.open('integrations'));
  if (unraid.certificate) return [part(heading('Server'), trustPart(unraid))];
  if (unraid.setup) {
    return [part(heading('Server'), h('div', { class: 'dash-notice' },
      h('p', {}, 'See your Unraid server here. Add its address as UNRAID_URL and an API key as UNRAID_API_KEY under Parameters.'), toParameters('Open Parameters')))];
  }
  if (!unraid.connected) return [part(heading('Server'), h('div', { class: 'dash-notice' }, h('p', {}, unraid.reason), toParameters('Open Parameters')))];
  const { array, system, missing = {} } = unraid;
  return [
    part(
      heading('Server', system?.version && `Unraid ${system.version}`, /^https?:/.test(unraid.url)
        && h('a', { class: 'dash-link', href: unraid.url, target: '_blank', rel: 'noopener noreferrer' }, 'Open Unraid')),
      h('div', { class: 'dash-machine' },
        array?.disks.length > 0 && h('ul', { class: 'dash-bays', 'aria-label': 'Disks' }, array.disks.map(bay)), readings(unraid)),
      Object.entries(missing).map(([name, why]) => h('p', { class: 'dash-muted' }, `Nothing known about ${UNRAID_PARTS[name]}. ${why}`))),
    programs('Containers', unraid.docker),
  ];
}

function networkPart() {
  const { network } = _data;
  if (!network?.devices?.length) return null;
  return h('section', { class: 'dash-programs', 'aria-label': 'Home network' }, heading('Home network'),
    h('ul', { class: 'dash-names' }, network.devices.map(device => h('li', { class: device.online ? '' : 'is-off', title: device.address },
      h('span', { class: 'dash-led' }), h('span', {}, device.name || device.address),
      !device.online && h('small', {}, device.online === false ? 'no answer' : device.note || 'unknown')))));
}

function restPart() {
  const parts = [programs('Virtual machines', _data.unraid?.vms), networkPart()].filter(Boolean);
  return [parts.length > 0 && h('div', { class: 'dash-pair' }, parts)];
}

const PARTS = { waiting: [waitingPart, 'threads', 'messages'], server: [serverPart, 'unraid'], rest: [restPart, 'unraid', 'network'] };

// ── Loading ──

async function attempt(work) {
  try {
    await work();
  } catch (error) {
    uiModule.showError(error.message);
  }
}

// Only what changed is drawn again, so a click or the keyboard focus is not lost.
function draw() {
  if (!_view) return;
  const words = headline();
  const title = _view.querySelector('h1');
  if (title.textContent !== words.join(' ')) title.replaceChildren(...words.flatMap(line => [h('span', {}, line), ' ']).slice(0, -1));
  for (const [name, [make, ...sources]] of Object.entries(PARTS)) {
    const print = JSON.stringify(sources.map(source => _data[source]));
    if (_shown[name] === print) continue;
    _shown[name] = print;
    _view.querySelector(`[data-part="${name}"]`).replaceChildren(...make().filter(Boolean));
  }
}

async function load(name) {
  const view = _view;
  try {
    _data[name] = await LOADERS[name]();
  } catch (error) {
    // A part that was known stays on the screen. The next round tries again.
    if (!_data[name]) _data[name] = name === 'unraid' ? { connected: false, reason: error.message } : {};
  }
  if (view === _view) draw();
}

function loadAll() {
  clearTimeout(_timer);
  _timer = setTimeout(loadAll, REFRESH_MS);
  if (!document.hidden) for (const name of Object.keys(LOADERS)) load(name);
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

function openDashboard() {
  hideSidebarOnPhone();
  if (_view) return;
  _isHome = true;
  // Without the chat in the address, a reload shows the dashboard again.
  window.history.replaceState(null, '', window.location.pathname);
  closeProjects();
  document.dispatchEvent(new Event('dashboard-opened'));
  _shown = {};
  _view = h('main', { class: 'projects-view dashboard-view', id: 'dashboard-view', 'aria-label': 'Dashboard' },
    h('div', { class: 'dash-page' }, h('h1', { 'aria-live': 'polite' }), askForm(), Object.keys(PARTS).map(name => h('div', { class: 'dash-part', 'data-part': name }))));
  document.getElementById('chat-container').after(_view);
  document.body.classList.add('dashboard-open');
  document.addEventListener('click', onDocumentClick, true);
  markButtons();
  draw();
  loadAll();
  if (window.innerWidth >= 768) _view.querySelector('textarea').focus({ preventScroll: true });
}

function closeDashboard() {
  if (!_view) return;
  clearTimeout(_timer);
  document.removeEventListener('click', onDocumentClick, true);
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
