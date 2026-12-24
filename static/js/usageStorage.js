// Usage of the local models, the space on the disk and what runs on the laptop, in the place of the chat.
// Talks to /api/usage-storage (routes/usage_storage_routes.py); laptopPrograms.js draws the tab Laptop, problems.js the tab Problems.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { h, icon, button, iconButton, hideSidebarOnPhone, closeProjects, openProjectThread } from './projects.js';
import { programsPage } from './laptopPrograms.js';
import { ProblemsTab, showCount } from './problems.js';

const API = `${window.location.origin}/api/usage-storage`;
const PROGRAMS = `${window.location.origin}/api/laptop-programs`;
const PROGRAMS_MS = 3000;
const PROBLEMS_MS = 5000;
const CHOICE_KEY = 'odysseus-usage-choice';
const BUTTONS = ['usage-storage-btn', 'rail-usage-storage'];
const TABS = [['usage', 'Usage'], ['storage', 'Storage'], ['laptop', 'Laptop'], ['problems', 'Problems']];
const PERIODS = [['7', '7 days'], ['30', '30 days'], ['all', 'All time']];
const PER_BAR = { 1: 'Saved per day', 7: 'Saved per week', 28: 'Saved per 4 weeks' };
const WHERE = { chats: 'Chats outside projects', deleted: 'Deleted projects' };
const STATES = { working: 'Working', waiting: 'Waits for you', nothing: 'Changed nothing', kept: 'Not merged, stays' };
const PARTS = [
  ['models', 'Local models'], ['code', 'Code folders'], ['copies', 'Thread copies'], ['backups', 'Back-ups'],
  ['rest', 'Chats, files and logs'],
];
const NONE = '–';

let _view = null;
let _body = null;
let _tab = 'usage';
let _turn = 0;
let _timer = null;
let _choice = { period: '30', price: 'sonnet' };
let _open = new Set();
let _problems = null;

// ── Numbers ──

function money(value) {
  if (value > 0 && value < 0.01) return 'less than $0.01';
  return `$${value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function axisMoney(value) {
  return value >= 0.1 ? money(value) : `$${Number(value.toPrecision(2))}`;
}

function tokens(count) {
  if (count >= 999_500) return `${(count / 1e6).toFixed(1)}M`;
  return count >= 1000 ? `${Math.round(count / 1000)}K` : String(count);
}

function size(bytes) {
  const gigabytes = bytes / 1024 ** 3;
  if (gigabytes >= 100) return `${Math.round(gigabytes)} GB`;
  if (gigabytes >= 0.95) return `${gigabytes.toFixed(1)} GB`;
  const megabytes = bytes / 1024 ** 2;
  return megabytes >= 1 || !bytes ? `${Math.round(megabytes)} MB` : 'less than 1 MB';
}

function roundTop(highest) {
  if (!(highest > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(highest));
  return [1, 1.5, 2, 3, 4, 5, 6, 8, 10].map(step => step * power).find(top => top >= highest) || 10 * power;
}

function barLabel(day, days) {
  const from = new Date(`${day}T00:00`);
  if (days === 1) return from.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });
  const until = new Date(from.getFullYear(), from.getMonth(), from.getDate() + days - 1);
  const short = date => date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  return `${short(from)} to ${short(until)}`;
}

// ── Loading ──

async function ask(path, method = 'GET', api = API) {
  const response = await fetch(api + path, { method, credentials: 'same-origin' });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : `The server answered with ${response.status}`);
  return answer;
}

async function load() {
  const turn = ++_turn;
  const tab = _tab;
  if (!_body.firstElementChild) _body.replaceChildren(page(h('p', { role: 'status' }, tab === 'usage' ? 'Counting…' : 'Measuring the folders…')));
  _body.firstElementChild.classList.add('is-loading');
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  try {
    const report = await ask(tab === 'usage' ? `/usage?period=${_choice.period}&zone=${encodeURIComponent(zone)}` : '/storage');
    if (turn !== _turn || !_view) return;
    if (tab === 'usage') showUsage(report);
    else showStorage(report);
  } catch (error) {
    if (turn !== _turn || !_view) return;
    _body.replaceChildren(page(h('p', { role: 'alert' }, error.message), h('div', {}, button('Try again', load))));
  }
}

// The programs change all the time, so this tab keeps looking as long as someone can see it.
async function loadPrograms() {
  clearTimeout(_timer);
  const turn = ++_turn;
  if (!_body.firstElementChild) _body.replaceChildren(page(h('p', { role: 'status' }, 'Looking at the laptop…')));
  try {
    const report = await ask('', 'GET', PROGRAMS);
    if (turn !== _turn || !_view) return;
    showPrograms(report);
  } catch (error) {
    if (turn !== _turn || !_view) return;
    _body.replaceChildren(page(h('p', { role: 'alert' }, error.message)));
  }
  if (!document.hidden) _timer = setTimeout(loadPrograms, PROGRAMS_MS);
}

async function loadProblems() {
  clearTimeout(_timer);
  const turn = ++_turn;
  if (!_body.firstElementChild) _body.replaceChildren(page(h('p', { role: 'status' }, 'Looking for problems…')));
  try {
    await _problems.load();
  } catch (error) {
    if (turn !== _turn || !_view) return;
    if (!_body.querySelector('.problems')) _body.replaceChildren(page(h('p', { role: 'alert' }, error.message)));
  }
  if (turn === _turn && _view && !document.hidden) _timer = setTimeout(loadProblems, PROBLEMS_MS);
}

function showPrograms(report) {
  const kept = _body.scrollTop;
  const fold = _body.contains(document.activeElement) ? document.activeElement.dataset.fold : '';
  _body.replaceChildren(programsPage(report, () => showPrograms(report)));
  _body.scrollTop = kept;
  if (fold) _body.querySelector(`[data-fold="${fold}"]`)?.focus();
}

const page = (...parts) => h('div', { class: 'usage-page' }, parts);

function table(kind, head, rows, foot = null) {
  const cells = (row, first) => row.map((cell, index) => h(index ? 'td' : 'th', index ? {} : { scope: first }, cell));
  return h('table', { class: `usage-table is-${kind}` },
    h('thead', {}, h('tr', {}, head.map(label => h('th', { scope: 'col' }, label)))),
    h('tbody', {}, rows.map(row => h('tr', {}, cells(row, 'row')))),
    foot && h('tfoot', {}, h('tr', {}, cells(foot, 'row'))));
}

// ── Usage ──

function choose(change) {
  _choice = { ..._choice, ...change };
  localStorage.setItem(CHOICE_KEY, JSON.stringify(_choice));
}

function periodSwitch() {
  return h('div', { class: 'usage-periods', role: 'group', 'aria-label': 'Period' }, PERIODS.map(([id, label]) => h('button', {
    type: 'button', 'aria-pressed': String(id === _choice.period), 'data-period': id,
    onclick: async () => {
      choose({ period: id });
      await load();
      _body?.querySelector(`[data-period="${id}"]`)?.focus();
    },
  }, label)));
}

function chart(report, price) {
  const days = report.days_per_bar;
  const top = roundTop(Math.max(...report.chart.map(bar => bar.saved[price.id])));
  const now = h('div', { class: 'usage-muted', 'aria-hidden': 'true' });
  const text = bar => `${barLabel(bar.day, days)}: ${money(bar.saved[price.id])}`;
  const last = report.chart.length - 1;
  const bars = h('div', {
    class: 'usage-bars', role: 'group', 'aria-label': PER_BAR[days],
    onmouseleave: () => { now.textContent = ''; },
    onkeydown: event => {
      const next = { ArrowLeft: event.target.previousElementSibling, ArrowRight: event.target.nextElementSibling }[event.key];
      if (!next) return;
      event.preventDefault();
      event.target.tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    },
  }, report.chart.map((bar, index) => {
    const column = h('span');
    const share = bar.saved[price.id] / top * 100;
    column.style.height = share ? `max(2px, ${share.toFixed(1)}%)` : '0';
    const show = () => { now.textContent = text(bar); };
    return h('button', { type: 'button', tabIndex: index === last ? 0 : -1, 'aria-label': text(bar), onmouseenter: show, onfocus: show, onclick: show }, column);
  }));
  return h('section', {},
    h('div', { class: 'usage-row' }, h('h3', {}, PER_BAR[days]), now),
    h('div', { class: 'usage-chart' }, h('div', { class: 'usage-axis', 'aria-hidden': 'true' }, h('span', {}, axisMoney(top)), h('span', {}, '$0')), bars),
    h('div', { class: 'usage-dates', 'aria-hidden': 'true' }, h('span', {}, last ? barLabel(report.chart[0].day, 1) : ''), h('span', {}, 'Today')));
}

function showUsage(report) {
  const price = report.prices.find(item => item.id === _choice.price) || report.prices[0];
  const { total } = report;
  const line = (name, part) => [name, part.calls.toLocaleString('en-US'), tokens(part.read), tokens(part.written), money(part.saved[price.id])];
  const compare = h('select', {
    'aria-label': 'Compared with',
    onchange: event => {
      choose({ price: event.target.value });
      showUsage(report);
      _body.querySelector('.usage-compare select').focus();
    },
  }, report.prices.map(item => h('option', { value: item.id, selected: item.id === price.id }, item.name)));
  const checked = new Date(`${report.prices_checked}T00:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
  const head = first => [first, 'Model calls', 'Tokens read', 'Tokens written', 'Saved'];
  const long = price.long ? ` Long prompts, above 100K tokens, cost ${price.long} times as much.` : '';
  const kept = _body.scrollTop;
  _body.replaceChildren(page(
    h('section', {},
      h('div', { class: 'usage-row' }, h('h2', {}, 'Saved by running locally'), periodSwitch()),
      h('div', { class: 'usage-headline' }, h('div', { class: 'usage-big' }, money(total.saved[price.id])),
        h('label', { class: 'usage-compare' }, h('span', { class: 'usage-muted' }, 'Compared with'), compare)),
      h('p', {}, total.calls
        ? `An estimate. The same work through the ${price.name} API would have cost about this much. Electricity is not taken off.`
        : 'No local model was used in this period.')),
    total.calls > 0 && chart(report, price),
    total.calls > 0 && h('section', {}, h('h3', {}, 'Where it was used'),
      table('usage', head('Project'), report.where.map(part => line(WHERE[part.kind] || part.name, part)), line('Total', total))),
    total.calls > 0 && h('section', {}, h('h3', {}, 'Local models'),
      table('usage', head('Model'), report.models.map(part => line(part.name, part)))),
    h('details', { class: 'usage-details' }, h('summary', {}, 'How this is counted'),
      h('p', {}, 'In every step a thread sends its whole chat to the model again. A cloud API charges only a small part for text it has just seen. So repeated text counts at that low price, and only new text at the full price.'),
      total.calls > 0 && h('p', {}, `Counting every token at the full price would give ${money(total.every_token[price.id])}, which is too high.`),
      h('p', {}, `Prices per million tokens for ${price.name}: $${price.new} for new text, $${price.repeated} for repeated text, $${price.written} for answers.${long} Checked on ${checked}.`))));
  _body.scrollTop = kept;
}

// ── Storage ──

function projectRows(project) {
  const open = _open.has(project.id) && project.threads.length > 0;
  const name = project.threads.length ? h('button', {
    type: 'button', class: 'usage-fold', 'aria-expanded': String(open),
    onclick: event => {
      if (open) _open.delete(project.id);
      else _open.add(project.id);
      const row = event.currentTarget.closest('tr');
      const rows = projectRows(project);
      while (row.nextElementSibling?.dataset.thread) row.nextElementSibling.remove();
      row.replaceWith(...rows);
      rows[0].querySelector('button').focus();
    },
  }, icon('right', 14), project.name) : h('div', { class: 'usage-thread' }, project.name);
  const code = project.shared ? 'same folder' : project.code ? size(project.code) : NONE;
  return [
    h('tr', {}, h('th', { scope: 'row' }, name), h('td', {}, code), h('td', {}, project.copies ? size(project.copies) : NONE),
      h('td', {}, size(project.copies + (project.shared ? 0 : project.code)))),
    ...(open ? project.threads.map(thread => h('tr', { 'data-thread': thread.id },
      h('th', { scope: 'row' }, h('div', { class: 'usage-thread' },
        h('button', { type: 'button', class: 'usage-thread-link', onclick: () => openProjectThread(project.id, thread.id) }, thread.title),
        h('div', { class: 'usage-muted' }, STATES[thread.state]))),
      h('td'), h('td', {}, size(thread.size)), h('td'))) : []),
  ];
}

function cleanCard(report, removed) {
  const { count, size: bytes } = report.spare;
  const threads = `${count} ${count === 1 ? 'thread' : 'threads'}`;
  if (count) {
    const clean = button(`Clean up ${size(bytes)}`, async () => {
      clean.disabled = true;
      try {
        const after = await ask('/storage/clean-up', 'POST');
        if (!_view || _tab !== 'storage') return;
        showStorage(after, { count: after.removed, bytes: Math.max(0, bytes - after.spare.size) });
      } catch (error) {
        clean.disabled = false;
        uiModule.showError(error.message);
      }
    }, { kind: 'is-main' });
    return h('section', { class: 'usage-clean' },
      h('div', {}, h('h3', {}, `${size(bytes)} can go`),
        h('p', {}, `${count === 1 ? 'The copy' : 'Copies'} of ${threads} that ${count === 1 ? 'is' : 'are'} not working and changed nothing. ${count === 1 ? 'Its chat stays.' : 'Their chats stay.'}`)),
      clean);
  }
  if (!removed) return h('p', { class: 'usage-muted' }, 'Nothing to clean up. Work that is not merged always stays.');
  return h('section', { class: 'usage-clean' }, h('div', { role: 'status' },
    h('h3', {}, removed.count ? `${size(removed.bytes)} removed` : 'Nothing was removed'),
    h('p', {}, 'Nothing else can go safely. Work that is not merged always stays.'),
    removed.count > 0 && report.disk.from_laptop && h('p', { class: 'usage-muted' }, 'Odysseus can use this room again. The free space of Windows may stay the same.')));
}

function showStorage(report, removed = null) {
  const { disk, parts } = report;
  const low = disk.free < report.least_free;
  const least = size(report.least_free).replace('.0', '');
  const shown = PARTS.filter(([id]) => parts[id] > 0);
  const color = id => `var(--usage-${id})`;
  const bar = h('div', { class: 'usage-parts', 'aria-hidden': 'true' }, shown.map(([id]) => {
    const node = h('span');
    node.style.background = color(id);
    node.style.flex = `${parts[id]} 1 0`;
    return node;
  }));
  const legend = h('ul', { class: 'usage-legend' }, shown.map(([id, label]) => {
    const mark = h('span', { 'aria-hidden': 'true' });
    mark.style.background = color(id);
    return h('li', {}, mark, h('span', {}, label), h('strong', {}, size(parts[id])));
  }));
  const cookbook = h('a', {
    href: '/cookbook',
    onclick: event => {
      event.preventDefault();
      document.getElementById('tool-cookbook-btn')?.click();
    },
  }, 'Manage them in the Cookbook');
  const models = report.model_count ? `${report.model_count} ${report.model_count === 1 ? 'model' : 'models'}. ` : 'Only models that Odysseus downloaded itself. ';
  const rest = [
    ['Local models', [models, cookbook], parts.models ? size(parts.models) : NONE],
    ['Back-ups', parts.backups === null ? 'Not known. Odysseus Companion measures them.' : 'The last 3, made before each update', parts.backups === null ? NONE : size(parts.backups)],
    ['Chats, files and logs', 'Logs of threads are removed after 30 days', size(parts.rest)],
  ];
  const projects = h('table', { class: 'usage-table is-storage' },
    h('thead', {}, h('tr', {}, ['Project', 'Code folder', 'Thread copies', 'Total'].map(label => h('th', { scope: 'col' }, label)))),
    h('tbody', {}, report.projects.flatMap(projectRows)));
  const kept = _body.scrollTop;
  _body.replaceChildren(page(
    h('section', {}, h('h2', {}, 'Free on this laptop'),
      h('div', { class: 'usage-headline is-free' }, h('div', { class: 'usage-big' }, size(disk.free)), h('span', { class: 'usage-muted' }, `of ${size(disk.total)}`)),
      h('p', { class: low ? 'usage-warning' : '' }, low
        ? `Too little for new threads. Odysseus starts them again from ${least} free.`
        : `Enough for new threads. Below ${least} free, Odysseus starts no new ones.`),
      !disk.from_laptop && h('p', { class: 'usage-muted' }, 'This is the disk of Odysseus itself. The real free space of Windows shows when Odysseus Companion runs.')),
    h('section', {}, h('h3', {}, `Odysseus uses ${size(report.used)}`), bar, legend),
    cleanCard(report, removed),
    report.projects.length > 0 && h('section', {}, h('h3', {}, 'Per project'), projects),
    h('section', {}, h('h3', {}, 'The rest'), h('table', { class: 'usage-table is-rest' }, h('tbody', {},
      rest.map(([name, text, amount]) => h('tr', {}, h('th', { scope: 'row' }, name), h('td', { class: 'is-text' }, text), h('td', {}, amount))))))));
  _body.scrollTop = kept;
}

// ── Opening and closing ──

function showTab(tab, problem = 0) {
  _tab = tab;
  for (const node of _view.querySelectorAll('[role="tab"]')) {
    const on = node.dataset.tab === tab;
    node.classList.toggle('active', on);
    node.setAttribute('aria-selected', String(on));
    if (!on) continue;
    _body.setAttribute('aria-labelledby', node.id);
    node.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  clearTimeout(_timer);
  _body.replaceChildren();
  _turn += 1;
  if (tab === 'problems') {
    _problems = new ProblemsTab(_body);
    if (problem) _problems.want(problem);
    loadProblems();
  } else if (tab === 'laptop') loadPrograms();
  else load();
}

function markButtons() {
  for (const id of BUTTONS) {
    const node = document.getElementById(id);
    node?.classList.toggle('active', Boolean(_view));
    if (_view) node?.setAttribute('aria-current', 'page');
    else node?.removeAttribute('aria-current');
  }
}

// Choosing or starting a normal chat in the sidebar leaves this view.
function onSidebarClick(event) {
  if (event.target.closest('#session-list, #sidebar-new-chat-btn, #rail-new-session')) closeUsage();
}

function openUsage() {
  hideSidebarOnPhone();
  closeProjects();
  document.dispatchEvent(new Event('usage-opened'));
  _body = h('div', { class: 'usage-body', role: 'tabpanel', id: 'usage-body', tabIndex: -1 });
  _view = h('main', { class: 'projects-view usage-view', id: 'usage-view', 'aria-label': 'Usage and storage' },
    h('header', { class: 'projects-head' },
      h('div', { class: 'projects-tabs', role: 'tablist' }, TABS.map(([id, label]) => h('button', {
        type: 'button', role: 'tab', class: 'projects-tab', id: `usage-tab-${id}`, 'data-tab': id, 'aria-controls': 'usage-body',
        onclick: () => showTab(id),
      }, label))),
      iconButton('Close usage and storage', 'close', leaveUsage)),
    _body);
  document.getElementById('chat-container').after(_view);
  document.body.classList.add('usage-open');
  document.addEventListener('click', onSidebarClick, true);
  markButtons();
  showTab(_tab);
}

function closeUsage() {
  if (!_view) return;
  _turn += 1;
  clearTimeout(_timer);
  document.removeEventListener('click', onSidebarClick, true);
  document.body.classList.remove('usage-open');
  _view.remove();
  _view = null;
  _body = null;
  markButtons();
}

function leaveUsage() {
  closeUsage();
  document.dispatchEvent(new Event('view-left'));
}

// A notification from Odysseus Companion links to its problem, see scripts/companion_projects.py.
function openLinkedProblem() {
  const wanted = new URLSearchParams(window.location.search);
  const problem = Number(wanted.get('problem'));
  if (!problem) return;
  wanted.delete('problem');
  const rest = wanted.toString();
  window.history.replaceState(null, '', window.location.pathname + (rest && `?${rest}`) + window.location.hash);
  openUsage();
  showTab('problems', problem);
}

function init() {
  for (const name of ['usage-storage', 'problems']) document.head.append(h('link', { rel: 'stylesheet', href: `/static/css/${name}.css` }));
  try {
    _choice = { ..._choice, ...JSON.parse(localStorage.getItem(CHOICE_KEY)) };
  } catch { /* a broken value, so the standard choice stays */ }
  if (!PERIODS.some(([id]) => id === _choice.period)) _choice.period = '30';
  const toggle = () => (_view ? leaveUsage() : openUsage());
  for (const id of BUTTONS) document.getElementById(id)?.addEventListener('click', toggle);
  document.addEventListener('laptop-programs-wanted', () => {
    if (!_view) openUsage();
    showTab('laptop');
  });
  document.addEventListener('problem-wanted', ({ detail }) => {
    if (!_view) openUsage();
    showTab('problems', detail);
  });
  showCount(BUTTONS);
  openLinkedProblem();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && _view && _tab === 'laptop') loadPrograms();
    if (!document.hidden && _view && _tab === 'problems') loadProblems();
  });
  for (const opened of ['projects-opened', 'dashboard-opened', 'second-brain-opened']) document.addEventListener(opened, closeUsage);
}

init();
