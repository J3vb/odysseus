// What runs on the laptop and what is being downloaded: the tab Laptop of Usage and storage.
// Talks only to /api/laptop-programs (routes/laptop_programs_routes.py).

import { h, icon } from './projects.js';

const GB = 1024 ** 3;
const NONE = '–';
const GROUPS = {
  odysseus: ['Odysseus', 'code'],
  claude: ['Claude', 'models'],
  other: ['Other programs', 'copies'],
  windows: ['Windows', 'rest'],
};
const OURS = {
  linux: ['Odysseus itself', 'Runs in Docker, with everything else in Linux (WSL)'],
  voice: ['Voice', 'Listens and speaks in voice chat'],
  pictures: ['Pictures', 'Makes pictures for threads'],
  companion: ['Odysseus Companion', 'The icon next to the clock'],
};
const NOT_MEASURED = 'Odysseus Companion measures this, but it is not running on the laptop.';

let _open = new Set();

// ── Texts ──

export function memory(bytes) {
  if (bytes >= 0.1 * GB) return `${(bytes / GB).toFixed(1)} GB`;
  const megabytes = Math.round(bytes / 1024 ** 2);
  return megabytes ? `${megabytes} MB` : NONE;
}

export function percent(value) {
  return value >= 0.5 ? `${Math.round(value)}%` : NONE;
}

export function timeLeft(seconds) {
  if (typeof seconds !== 'number') return '';
  if (seconds < 60) return 'less than a minute left';
  if (seconds < 90 * 60) return `about ${Math.round(seconds / 60)} min left`;
  return `about ${Math.round(seconds / 3600)} hours left`;
}

export function amount(done, total) {
  const large = total >= GB;
  const text = bytes => (large ? (bytes / GB).toFixed(1) : String(Math.round(bytes / 1024 ** 2)));
  return `${text(done)} of ${text(total)} ${large ? 'GB' : 'MB'}`;
}

export function downloadText(item) {
  if (item.kind === 'update') return `Step ${item.step} of ${item.steps}: ${item.text}`;
  if (!item.done || !item.total) return 'Waiting';
  if (item.done >= item.total) return 'Almost ready';
  return [amount(item.done, item.total), timeLeft(item.seconds_left)].filter(Boolean).join(', ');
}

export function about(program, now = new Date()) {
  const parts = [];
  if (program.window === false) parts.push('No window');
  if (program.chain?.length) {
    const started = new Date(program.started * 1000);
    const time = started.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    const day = started.toDateString() === now.toDateString() ? '' : `${started.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}, `;
    parts.push(`Started by ${program.chain[0]} at ${day}${time}`);
  }
  if (program.processes > 1) parts.push(`${program.processes} processes`);
  return parts.join('. ');
}

export function ownName(name, models) {
  if (name === 'models') return models.length ? [models.join(', '), `The local ${models.length === 1 ? 'model that is' : 'models that are'} loaded`] : ['Local models', 'No model is loaded'];
  return OURS[name] || [name, ''];
}

// ── The page ──

const color = id => `var(--usage-${GROUPS[id][1]})`;

function mark(id) {
  const node = h('span', { class: 'laptop-mark', 'aria-hidden': 'true' });
  node.style.background = color(id);
  return node;
}

function bar(label, name, whole, groups) {
  const total = whole.total_mb * 1024 ** 2;
  const parts = h('div', { class: 'usage-parts laptop-parts', 'aria-hidden': 'true' }, groups.filter(group => group[name] > 0).map(group => {
    const part = h('span');
    part.style.background = color(group.id);
    part.style.flex = `0 1 ${(100 * group[name] / total).toFixed(2)}%`;
    return part;
  }));
  return h('div', {},
    h('div', { class: 'laptop-line' }, h('h3', {}, label), h('span', { class: 'usage-muted' }, `${(whole.used_mb / 1024).toFixed(1)} of ${Math.round(whole.total_mb / 1024)} GB`)),
    parts);
}

function download(item) {
  const track = h('div', { class: 'laptop-track', role: 'progressbar', 'aria-label': item.name, 'aria-valuetext': downloadText(item) });
  if (item.kind === 'update') {
    track.classList.add('is-steps');
    track.append(...Array.from({ length: item.steps }, (_, index) => h('span', { class: index < item.step ? 'is-done' : '' })));
  } else {
    const share = item.total ? Math.min(100, 100 * item.done / item.total) : 0;
    const done = h('span', { class: 'is-done' });
    done.style.width = `${share.toFixed(1)}%`;
    track.setAttribute('aria-valuenow', String(Math.round(share)));
    track.append(done);
  }
  return h('div', { class: 'laptop-download' },
    h('div', { class: 'laptop-line' }, h('strong', {}, item.name), h('span', { class: 'usage-muted' }, downloadText(item))), track);
}

const numbers = part => [memory(part.memory), memory(part.gpu_memory), percent(part.cpu), percent(part.gpu)].map(text => h('td', { class: text === NONE ? 'is-none' : '' }, text));

function programRow(program, name = program.name, text = about(program)) {
  return h('tr', {}, h('th', { scope: 'row' }, h('div', { class: 'laptop-program' }, name,
    text && h('div', { class: 'usage-muted' }, text),
    program.chain?.length > 2 && h('div', { class: 'usage-muted' }, program.chain.join(' › ')),
    program.project && h('div', { class: 'usage-muted' }, `Project: ${program.project}`))), numbers(program));
}

function smallRows(group, redraw) {
  const { small } = group;
  if (!small.length) return [];
  const open = _open.has(group.id);
  const sum = key => small.reduce((total, program) => total + program[key], 0);
  const fold = h('button', {
    type: 'button', class: 'usage-fold', 'aria-expanded': String(open), 'data-fold': group.id,
    onclick: () => {
      if (open) _open.delete(group.id);
      else _open.add(group.id);
      redraw();
    },
  }, icon('right', 14), `${small.length} small ${small.length === 1 ? 'program' : 'programs'}`);
  const total = { memory: sum('memory'), gpu_memory: sum('gpu_memory'), cpu: sum('cpu'), gpu: sum('gpu') };
  return [
    h('tr', {}, h('th', { scope: 'row' }, h('div', { class: 'laptop-program is-fold' }, fold)), numbers(total)),
    ...(open ? small.map(program => programRow(program)) : []),
  ];
}

function groupRows(group, models, redraw) {
  if (group.id !== 'windows' && !group.programs.length && !group.small.length) return [];
  const rest = group.id === 'windows' && h('div', { class: 'usage-muted laptop-rest' }, 'Windows itself, drivers and memory that programs share');
  return [
    h('tr', { class: 'laptop-group' }, h('th', { scope: 'row' }, h('div', { class: 'laptop-name' }, mark(group.id), GROUPS[group.id][0]), rest), numbers(group)),
    ...group.programs.map(program => (group.id === 'odysseus' ? programRow(program, ...ownName(program.name, models)) : programRow(program))),
    ...smallRows(group, redraw),
  ];
}

export function programsPage(report, redraw) {
  const groups = report.groups || [];
  const downloads = report.downloads || [];
  const parts = [];
  if (report.ram || report.gpu) {
    parts.push(h('section', {},
      h('div', { class: 'laptop-bars' }, report.ram && bar('Memory (RAM)', 'memory', report.ram, groups), report.gpu && bar('GPU memory', 'gpu_memory', report.gpu, groups)),
      groups.length > 0 && h('ul', { class: 'usage-legend' }, groups.map(group => h('li', {}, mark(group.id), h('span', {}, GROUPS[group.id][0]))))));
  }
  if (downloads.length) parts.push(h('section', {}, h('h3', {}, 'Downloads'), h('div', {}, downloads.map(download))));
  if (!report.available || report.stale) parts.push(h('p', { role: 'status' }, NOT_MEASURED));
  if (report.available && !report.stale) {
    parts.push(h('section', {}, h('h3', {}, 'What is running'), h('table', { class: 'usage-table is-programs' },
      h('thead', {}, h('tr', {}, ['Program', 'Memory', 'GPU memory', 'Processor', 'GPU'].map(label => h('th', { scope: 'col' }, label)))),
      groups.map(group => h('tbody', {}, groupRows(group, report.models || [], redraw))))));
  }
  return h('div', { class: 'usage-page' }, parts);
}
