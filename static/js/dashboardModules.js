// What the dashboard shows. One entry of MODULES is one zone on the board, one button and one panel.
//
// To add something: write one entry below. Placing, copper lanes, camera, button and refreshing follow by themselves.
//   id, title, icon  the zone, and an icon of projects.js
//   link             optional: the id of the zone that this one hangs under
//   load             optional: gets the data, every `every` milliseconds
//   read(data)       data has the answers of all modules by id. Gives null when there is nothing to show, or
//     { note, items, problems, urgent, panel }
//     items      parts on the board: { id, name, shape, state, level, lines, open }, see dashboardBoard.js for shapes and states
//     problems   sentences for the headline
//     urgent     opens this panel by itself, for something that only the user can do
//     panel      function that gives the content of the panel

import settingsModule from './settings.js?v=20260912writingstyle3';
import { h, button, ago, openProjectThread, threadsNow } from './projects.js';

export const REFRESH_MS = 30_000;
const DISK_FULL = 95;
const BUSY = 90;
const DISK_PROBLEMS = {
  DISK_DSBL: 'is disabled', DISK_DSBL_NEW: 'is disabled', DISK_NP_DSBL: 'is missing', DISK_NP_MISSING: 'is missing',
  DISK_INVALID: 'is not valid', DISK_WRONG: 'is the wrong disk', DISK_NEW: 'is new',
};
const UNRAID_PARTS = {
  system: 'the version', load: 'CPU and memory', array: 'the disks', parity: 'the parity check', docker: 'the containers', vms: 'the virtual machines',
};

export async function call(path, body = undefined) {
  const response = await fetch(`${window.location.origin}/api${path}`, {
    method: body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body),
  });
  const answer = await response.json().catch(() => null);
  if (response.status === 403 && !body) return { hidden: true };
  if (!response.ok) throw new Error(typeof answer?.detail === 'string' ? answer.detail : `The server answered with ${response.status}`);
  return answer;
}

// The dashboard does the work, shows an error when it fails and loads the module again.
const act = (name, work) => document.dispatchEvent(new CustomEvent('dashboard-act', { detail: { name, work } }));

// ── Words and numbers ──

export const many = (count, one, more) => `${count} ${count === 1 ? one : more}`;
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

// ── Pieces for the panels ──

function meter(label, value, note = '') {
  const bar = h('span', { class: `dash-meter ${value >= BUSY ? 'is-full' : ''}` }, h('span', {}));
  bar.firstChild.style.width = `${value}%`;
  return h('div', { class: 'dash-reading' }, h('dt', {}, label), h('dd', {}, h('strong', {}, `${Math.round(value)}%`), note && h('span', { class: 'dash-muted' }, note), bar));
}

const readings = (...meters) => h('dl', { class: 'dash-readings' }, meters);

function names(items) {
  return h('ul', { class: 'dash-names' }, items.map(item => h('li', { class: { wrong: 'is-wrong', off: 'is-off' }[item.state] || '', title: item.hint || '' },
    h('span', { class: 'dash-led' }), h('span', {}, item.name), item.word && h('small', {}, item.word))));
}

export function threadRow(item) {
  return h('li', {}, h('button', { type: 'button', class: 'dash-row', onclick: () => openProjectThread(item.projectId, item.id) },
    h('span', { class: `projects-dot is-${item.dot}` }),
    h('span', { class: 'dash-row-text' }, h('strong', {}, item.title), h('span', {}, item.why), h('small', {}, `${item.project}, ${ago(item.at)}`))));
}

export function messageRow(message) {
  const kind = { warn: 'waiting', error: 'error' }[message.level] || 'done';
  const facts = [message.source, message.created_at && ago(Date.parse(message.created_at) / 1000)].filter(Boolean).join(', ');
  return h('li', { class: 'dash-row' },
    h('span', { class: `projects-dot is-${kind}` }),
    h('span', { class: 'dash-row-text' }, h('strong', {}, message.title), message.body && h('span', {}, message.body), facts && h('small', {}, facts)),
    button('Got it', () => act('messages', () => call('/dashboard/alerts/read', { id: message.id })), { 'aria-label': `Got it: ${message.title}` }));
}

// ── This laptop: the core of the board ──

function readLaptop({ core }) {
  if (!core?.available || core.stale) return null;
  const { cpu, gpu, ram } = core;
  const gigabytes = part => (part?.total_mb ? `${Math.round(part.used_mb / 1024)} of ${Math.round(part.total_mb / 1024)} GB` : '');
  const known = part => typeof part?.percent === 'number';
  return {
    note: known(gpu) ? `GPU ${Math.round(gpu.percent)}%` : known(cpu) ? `CPU ${Math.round(cpu.percent)}%` : '',
    levels: [gpu, cpu, ram].map(part => (known(part) ? part.percent / 100 : 0)),
    panel: () => [
      h('p', { class: 'dash-muted' }, 'Odysseus and your local models run here. The rings on the board show GPU, CPU and memory, from the inside out.'),
      readings(
        known(gpu) && meter('GPU', gpu.percent, gpu.temperature ? `${Math.round(gpu.temperature)} °C` : ''),
        typeof gpu?.memory_percent === 'number' && meter('GPU memory', gpu.memory_percent, gigabytes(gpu)),
        known(cpu) && meter('CPU', cpu.percent, cpu.cores ? `${cpu.cores} cores` : ''),
        known(ram) && meter('Memory', ram.percent, gigabytes(ram))),
    ],
  };
}

// ── The Unraid server ──

function diskName(name) {
  const [, word, number] = /^(disk|parity|cache)(\d*)$/.exec(name) || [];
  return word ? `${word[0].toUpperCase()}${word.slice(1)}${number && ` ${number}`}` : name;
}

const diskProblem = disk => (disk.status === 'DISK_OK' || !disk.status ? '' : DISK_PROBLEMS[disk.status] || 'has a problem');
const isUnhealthy = item => /unhealthy/i.test(item.status || '');
const isRunning = item => item.state === 'RUNNING';

function diskFacts(disk) {
  const problem = diskProblem(disk);
  const full = disk.size ? percent(disk.used || 0, disk.size) : null;
  return { problem, full, isFull: full >= DISK_FULL, warmth: disk.temp ? `${Math.round(disk.temp)} °C` : 'asleep' };
}

function bay(disk) {
  const { problem, full, isFull, warmth } = diskFacts(disk);
  const state = problem ? 'is-wrong' : isFull ? 'is-full' : '';
  const fill = full !== null && h('span', { class: 'dash-fill' });
  if (fill) fill.style.width = `${full}%`;
  return h('li', { class: `dash-disk ${state}` }, h('span', { class: 'dash-led' }), h('strong', {}, diskName(disk.name)),
    h('span', { class: 'dash-muted' }, [disk.size && size(disk.size), !problem && warmth].filter(Boolean).join(', ')),
    h('span', { class: 'dash-tray' }, fill),
    state && h('span', { class: 'dash-wrong' }, problem || 'is almost full'),
    full !== null && h('span', { class: 'dash-muted' }, `${full}% full`));
}

function trust({ certificate, reason }) {
  return h('div', { class: 'dash-notice' }, h('p', {}, reason, ' ', certificate.changed
    ? 'Only trust it when you changed this yourself, for example by installing Unraid again.'
    : 'When you trust it, Odysseus remembers it and sends your key to this server only.'),
  h('p', { class: 'dash-muted dash-print' }, `Fingerprint ${certificate.fingerprint.match(/../g).join(':')}`),
  button('Trust this certificate', () => act('server', () => call('/dashboard/unraid/certificate', { fingerprint: certificate.fingerprint })), { kind: 'is-main' }));
}

function readServer({ server }) {
  if (!server || server.hidden) return null;
  const only = (state, word, extra) => ({ note: word, items: [{ id: 'main', name: 'Unraid', shape: 'main', state, lines: [word] }], ...extra });
  const notice = text => () => [h('div', { class: 'dash-notice' }, h('p', {}, text), button('Open Parameters', () => settingsModule.open('integrations')))];
  if (server.certificate) return only('waits', 'waits for your trust', { problems: ['Your server waits for your trust.'], urgent: true, panel: () => [trust(server)] });
  if (server.setup) {
    return only('off', 'not connected yet', { panel: notice('See your Unraid server here. Add its address as UNRAID_URL and an API key as UNRAID_API_KEY under Parameters.') });
  }
  if (!server.connected) return only('wrong', 'cannot be reached', { problems: ['Your server cannot be reached.'], panel: notice(server.reason) });

  const { array, load, parity, system, missing = {} } = server;
  const isOff = array && array.state !== 'STARTED';
  const disks = array?.disks || [];
  const checking = parity?.status === 'RUNNING';
  const problems = [
    ...(isOff ? ['The disks of your server are off.'] : []),
    ...disks.filter(diskProblem).map(disk => `${diskName(disk.name)} ${diskProblem(disk)}.`),
    ...(parity?.errors ? [`The parity check found ${many(parity.errors, 'error', 'errors')}.`] : []),
  ];
  const number = value => (typeof value === 'number' ? value : null);
  return {
    problems,
    note: problems.length ? many(problems.length, 'problem', 'problems') : array?.total ? `${percent(array.used, array.total)}% full` : 'online',
    items: [
      { id: 'main', name: 'Unraid', shape: 'main', state: isOff ? 'wrong' : 'ok', level: (load?.cpu || 0) / 100, lines: [system?.version && `Unraid ${system.version}`, number(load?.cpu) !== null && `CPU ${Math.round(load.cpu)}%`] },
      ...(number(load?.memory) !== null ? [{ id: 'memory', name: 'Memory', shape: 'memory', state: load.memory >= BUSY ? 'wrong' : 'ok', level: load.memory / 100, lines: [`${Math.round(load.memory)}% in use`] }] : []),
      ...disks.map(disk => {
        const { problem, full, isFull, warmth } = diskFacts(disk);
        return {
          id: disk.name, name: diskName(disk.name), shape: 'bay', level: disk.kind === 'parity' ? 1 : (full || 0) / 100, plates: disk.kind === 'parity',
          state: problem || isFull ? 'wrong' : isOff ? 'off' : checking && disk.kind === 'parity' ? 'busy' : 'ok',
          lines: [problem || (isFull && 'is almost full'), full !== null && `${full}% of ${size(disk.size)}`, full === null && disk.size && size(disk.size), !problem && warmth],
        };
      }),
    ],
    panel: () => [
      readings(
        array?.total > 0 && meter('Storage', percent(array.used, array.total), `${size(array.total - array.used)} free`),
        number(load?.cpu) !== null && meter('CPU', load.cpu), number(load?.memory) !== null && meter('Memory', load.memory),
        checking && meter('Parity check', parity.progress || 0)),
      disks.length > 0 && h('ul', { class: 'dash-disks', 'aria-label': 'Disks' }, disks.map(bay)),
      ...Object.entries(missing).map(([name, why]) => h('p', { class: 'dash-muted' }, `Nothing known about ${UNRAID_PARTS[name]}. ${why}`)),
      h('p', { class: 'dash-muted' }, system?.version && `Unraid ${system.version} `, /^https?:/.test(server.url)
        && h('a', { class: 'dash-link', href: server.url, target: '_blank', rel: 'noopener noreferrer' }, 'Open Unraid')),
    ],
  };
}

function programs(list, shape) {
  if (!list?.length) return null;
  const rank = item => (isUnhealthy(item) ? 0 : isRunning(item) ? 1 : 2);
  const items = [...list].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)).map(item => {
    const word = isUnhealthy(item) ? 'unhealthy' : isRunning(item) ? '' : { SHUTOFF: 'off', PAUSED: 'paused' }[item.state] || 'stopped';
    return { id: item.name, name: item.name, shape, state: ['wrong', 'ok', 'off'][rank(item)], word, hint: item.status, lines: [word || 'running', item.status] };
  });
  return { note: `${list.filter(isRunning).length} of ${list.length} running`, problems: list.filter(isUnhealthy).map(item => `${item.name} is unhealthy.`), items, panel: () => [names(items)] };
}

// ── Projects and the home network ──

function readProjects({ projects }) {
  const { all = [], waiting = [], working = [] } = projects || {};
  if (!all.length) return null;
  const rows = (title, list) => list.length > 0 && h('section', {}, h('h3', {}, title), h('ul', { class: 'dash-rows' }, list.map(threadRow)));
  return {
    note: waiting.length ? many(waiting.length, 'thread waits', 'threads wait') : working.length ? `${working.length} working` : many(all.length, 'project', 'projects'),
    items: all.map(project => {
      const [asks, works] = [waiting, working].map(list => list.filter(item => item.projectId === project.id));
      return {
        id: project.id, name: project.name, shape: 'wide', state: asks.length ? 'waits' : works.length ? 'busy' : 'ok',
        lines: [asks.length > 0 && many(asks.length, 'thread waits for you', 'threads wait for you'), works.length > 0 && many(works.length, 'thread works', 'threads work'), !asks.length && !works.length && 'quiet'],
        open: () => openProjectThread(project.id, asks[0]?.id),
      };
    }),
    panel: () => [
      rows('Waits for you', waiting), rows('Working now', working),
      h('section', {}, h('h3', {}, 'All projects'), h('ul', { class: 'dash-names' }, all.map(project => h('li', {}, h('button', { type: 'button', onclick: () => openProjectThread(project.id) }, project.name))))),
    ],
  };
}

function readNetwork({ network }) {
  if (!network?.devices?.length) return null;
  const items = network.devices.map(device => ({
    id: device.address, name: device.name || device.address, shape: 'port', state: device.online ? 'ok' : 'off', hint: device.address,
    word: device.online ? '' : device.online === false ? 'no answer' : device.note || 'unknown', lines: [device.address, device.online ? 'answers' : device.online === false ? 'no answer' : device.note],
  }));
  return { note: `${items.filter(item => item.state === 'ok').length} of ${items.length} online`, items, panel: () => [names(items)] };
}

export const MODULES = [
  { id: 'core', title: 'This laptop', load: () => call('/laptop-meter'), every: 5000, read: readLaptop },
  { id: 'server', title: 'Server', load: () => call('/dashboard/unraid'), read: readServer },
  { id: 'projects', title: 'Projects', load: threadsNow, read: readProjects },
  { id: 'containers', title: 'Containers', link: 'server', read: ({ server }) => programs(server?.docker, 'chip') },
  { id: 'network', title: 'Home network', load: () => call('/dashboard/network'), read: readNetwork },
  { id: 'machines', title: 'Virtual machines', link: 'server', read: ({ server }) => programs(server?.vms, 'wide') },
];
