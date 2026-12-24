// What the dashboard shows next to the chat, besides the projects: the server and the network at home, and messages.
//
// To add something: write one entry in MODULES at the bottom.
//   id, title  its name above its part of the panel "At home"
//   load       optional: gets the data, every `every` milliseconds
//   read(data) data has the answers of all modules by id. Gives null when there is nothing to show, or
//     { note, problems, waits, panel }
//     note       a few words about how it is
//     problems   sentences that stand under "Found something"
//     waits      a sentence for something that only the user can do, it stands under "Needs you"
//     panel      function that gives the content of its part of the panel

import settingsModule from './settings.js?v=20260912writingstyle3';
import { h, button, ago } from './projects.js';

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

export function messageRow(message) {
  const kind = { warn: 'waiting', error: 'error' }[message.level] || 'done';
  const facts = [message.source, message.created_at && ago(Date.parse(message.created_at) / 1000)].filter(Boolean).join(', ');
  return h('li', { class: 'dash-message' },
    h('span', { class: `projects-dot is-${kind}` }),
    h('div', {}, h('strong', {}, message.title), message.body && h('p', {}, message.body), facts && h('span', { class: 'dash-muted' }, facts)),
    button('Got it', () => act('messages', () => call('/dashboard/alerts/read', { id: message.id })), { 'aria-label': `Got it: ${message.title}` }));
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
  const notice = text => () => [h('div', { class: 'dash-notice' }, h('p', {}, text), button('Open Parameters', () => settingsModule.open('integrations')))];
  if (server.certificate) return { note: 'waits for your trust', waits: 'waits for your trust', panel: () => [trust(server)] };
  if (server.setup) {
    return { note: 'not connected yet', panel: notice('See your Unraid server here. Add its address as UNRAID_URL and an API key as UNRAID_API_KEY under Parameters.') };
  }
  if (!server.connected) return { note: 'cannot be reached', problems: ['Your server cannot be reached.'], panel: notice(server.reason) };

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

function programs(list) {
  if (!list?.length) return null;
  const rank = item => (isUnhealthy(item) ? 0 : isRunning(item) ? 1 : 2);
  const items = [...list].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)).map(item => {
    const word = isUnhealthy(item) ? 'unhealthy' : isRunning(item) ? '' : { SHUTOFF: 'off', PAUSED: 'paused' }[item.state] || 'stopped';
    return { name: item.name, state: ['wrong', 'ok', 'off'][rank(item)], word, hint: item.status };
  });
  return { note: `${list.filter(isRunning).length} of ${list.length} running`, problems: list.filter(isUnhealthy).map(item => `${item.name} is unhealthy.`), panel: () => [names(items)] };
}

// ── The home network ──

function readNetwork({ network }) {
  if (!network?.devices?.length) return null;
  const items = network.devices.map(device => ({
    name: device.name || device.address, state: device.online ? 'ok' : 'off', hint: device.address,
    word: device.online ? '' : device.online === false ? 'no answer' : device.note || 'unknown',
  }));
  return { note: `${items.filter(item => item.state === 'ok').length} of ${items.length} online`, panel: () => [names(items)] };
}

export const MODULES = [
  { id: 'server', title: 'Server', load: () => call('/dashboard/unraid'), read: readServer },
  { id: 'containers', title: 'Containers', read: ({ server }) => programs(server?.docker) },
  { id: 'machines', title: 'Virtual machines', read: ({ server }) => programs(server?.vms) },
  { id: 'network', title: 'Home network', load: () => call('/dashboard/network'), read: readNetwork },
];
