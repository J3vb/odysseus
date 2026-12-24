import { registerEscapeLayer } from './escMenuStack.js';

const POLL_MS = 3000;
const FULL_PERCENT = 90;
const LINE_WIDTH = 100;
const LINE_HEIGHT = 24;
const HISTORY_POINTS = 100;
const SMOOTH_POINTS = 5;
const WARNING_ICON = '<svg class="laptop-meter-warning" hidden aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3L2 20h20L12 3z"/><path d="M12 10v4"/><path d="M12 17v.5"/></svg>';

const ROWS = [['cpu', 'CPU'], ['gpu', 'GPU'], ['ram', 'RAM']];
const DETAILS = [['cpu', 'CPU'], ['gpu', 'GPU'], ['ram', 'RAM'], ['gpu_memory', 'GPU memory']];
const NOT_RUNNING = 'Not updating: Odysseus Companion is not running';
const SIGN_IN_AGAIN = 'Not updating: sign in to Odysseus again';
const UNREACHABLE = 'Not updating: Odysseus cannot be reached';

let button;
let railButton;
let panel;
let releaseEscape = null;
let timer = null;
let downloading = null;

function smooth(history) {
  return history.map((value, index) => {
    if (typeof value !== 'number') return null;
    const recent = history.slice(Math.max(0, index - SMOOTH_POINTS + 1), index + 1).filter((v) => typeof v === 'number');
    return recent.reduce((sum, v) => sum + v, 0) / recent.length;
  });
}

export function linePoints(history) {
  const offset = HISTORY_POINTS - history.length;
  return smooth(history)
    .map((value, index) => [index, value])
    .filter(([, value]) => typeof value === 'number')
    .map(([index, value]) => {
      const x = ((offset + index) * LINE_WIDTH) / (HISTORY_POINTS - 1);
      const y = LINE_HEIGHT - 1 - ((LINE_HEIGHT - 2) * value) / 100;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
}

function gigabytes(part) {
  return `${Math.round(part.used_mb / 1024)} / ${Math.round(part.total_mb / 1024)} GB`;
}

export function describe(stats) {
  const { cpu, ram, gpu } = stats;
  const memoryNote = (percent) => (percent >= FULL_PERCENT ? `${percent}%, almost full` : `${percent}%`);
  return {
    cpu: { percent: cpu.percent, value: `${cpu.percent}%`, note: `${cpu.cores} cores`, full: false },
    ram: { percent: ram.percent, value: gigabytes(ram), note: memoryNote(ram.percent), full: ram.percent >= FULL_PERCENT },
    gpu: gpu && {
      percent: gpu.percent,
      value: `${gpu.percent}%`,
      note: typeof gpu.temperature === 'number' ? `${gpu.temperature} °C` : '',
      full: false,
    },
    gpu_memory: gpu && {
      percent: gpu.memory_percent,
      value: gigabytes(gpu),
      note: memoryNote(gpu.memory_percent),
      full: gpu.memory_percent >= FULL_PERCENT,
    },
  };
}

// One line for all downloads: the first in the list is the one that is moving.
export function describeDownloads(downloads) {
  if (!downloads?.length) return null;
  const [first] = downloads;
  if (first.kind === 'update') return { text: 'Updating Odysseus', value: `${first.step}/${first.steps}`, percent: Math.round((100 * first.step) / first.steps) };
  const percent = first.total ? Math.min(100, Math.floor((100 * first.done) / first.total)) : 0;
  const text = downloads.length > 1 ? `Downloading 1 of ${downloads.length}` : 'Downloading';
  return { text, value: `${percent}%`, percent };
}

function renderDownloads(downloads) {
  downloading = describeDownloads(downloads);
  for (const element of [button, railButton]) {
    const row = element.querySelector('[data-downloads]');
    row.hidden = !downloading;
    if (!downloading) continue;
    row.querySelector('[data-download-text]')?.replaceChildren(downloading.text);
    row.querySelector('[data-download-value]').textContent = downloading.value;
    row.querySelector('.laptop-meter-progress > span').style.width = `${downloading.percent}%`;
  }
}

function meterButton(id) {
  const element = document.createElement('button');
  element.type = 'button';
  element.id = id;
  element.hidden = true;
  element.setAttribute('aria-expanded', 'false');
  element.setAttribute('aria-controls', 'laptop-meter-details');
  element.addEventListener('click', () => (panel.hidden ? openPanel(element) : closePanel()));
  return element;
}

function build(sidebar) {
  const stylesheet = document.createElement('link');
  stylesheet.rel = 'stylesheet';
  stylesheet.href = '/static/css/laptop-meter.css';
  document.head.appendChild(stylesheet);

  button = meterButton('laptop-meter');
  button.innerHTML = `
    <span class="laptop-meter-download" data-downloads hidden>
      <span><span data-download-text></span><strong data-download-value></strong></span>
      <span class="laptop-meter-progress"><span></span></span>
    </span>${ROWS.map(([key, name]) => `
    <span class="laptop-meter-row" data-key="${key}">
      <span class="laptop-meter-name">${name}</span>
      <svg class="laptop-meter-line" aria-hidden="true" viewBox="0 0 ${LINE_WIDTH} ${LINE_HEIGHT}" preserveAspectRatio="none"><polygon/><polyline/></svg>
      <span class="laptop-meter-value">${WARNING_ICON}<span data-value></span></span>
    </span>`).join('')}`;

  railButton = meterButton('laptop-meter-rail');
  railButton.innerHTML = `
    <span class="laptop-meter-stack" data-downloads hidden>
      <span class="laptop-meter-label">Get</span>
      <span data-download-value></span>
      <span class="laptop-meter-progress"><span></span></span>
    </span>${ROWS.map(([key, name]) => `
    <span class="laptop-meter-stack" data-key="${key}">
      <span class="laptop-meter-label">${name}${WARNING_ICON}</span>
      <span data-value></span>
    </span>`).join('')}`;

  panel = document.createElement('div');
  panel.id = 'laptop-meter-details';
  panel.className = 'laptop-meter-details';
  panel.hidden = true;
  panel.setAttribute('role', 'region');
  panel.setAttribute('aria-label', 'Laptop use');
  panel.innerHTML = `<h2>Laptop</h2>${DETAILS.map(([key, name]) => `
    <div class="laptop-meter-detail" data-key="${key}">
      <div><span>${name}</span><strong data-value></strong></div>
      <div class="laptop-meter-track"><div></div></div>
      <div class="laptop-meter-note"></div>
    </div>`).join('')}<button type="button" class="laptop-meter-programs">See what is running</button>`;
  panel.querySelector('.laptop-meter-programs').addEventListener('click', () => {
    closePanel();
    document.dispatchEvent(new Event('laptop-programs-wanted'));
  });

  sidebar.insertBefore(button, document.getElementById('sidebar-user-bar'));
  const railSettings = document.getElementById('rail-settings');
  railSettings?.parentElement.insertBefore(railButton, railSettings);
  document.body.appendChild(panel);
  document.addEventListener('pointerdown', (event) => {
    if (!panel.hidden && ![panel, button, railButton].some((part) => part.contains(event.target))) closePanel();
  });
  window.addEventListener('resize', closePanel);
}

function openPanel(opener) {
  panel.hidden = false;
  opener.setAttribute('aria-expanded', 'true');
  const anchor = opener.getBoundingClientRect();
  const width = panel.offsetWidth;
  let left = anchor.right + 12;
  let bottom = window.innerHeight - anchor.bottom;
  if (left + width > window.innerWidth - 12) left = anchor.left - width - 12;
  if (left < 12) {
    left = Math.max(12, Math.min(anchor.left + 8, window.innerWidth - width - 12));
    bottom = window.innerHeight - anchor.top + 8;
  }
  panel.style.left = `${left}px`;
  panel.style.bottom = `${Math.max(12, bottom)}px`;
  releaseEscape = registerEscapeLayer(closePanel, () => !panel.hidden);
}

function closePanel() {
  if (panel.hidden) return;
  panel.hidden = true;
  for (const element of [button, railButton]) element.setAttribute('aria-expanded', 'false');
  releaseEscape?.();
  releaseEscape = null;
}

function setStale(reason) {
  for (const element of [button, railButton]) {
    element.classList.toggle('stale', Boolean(reason));
    element.title = reason || '';
    element.setAttribute('aria-label', reason || 'Laptop use');
  }
  panel.querySelector('h2').textContent = reason ? 'Laptop (not updating)' : 'Laptop';
}

function render(stats) {
  const parts = describe(stats);
  renderDownloads(stats.stale ? [] : stats.downloads);
  for (const [key] of ROWS) {
    const row = button.querySelector(`[data-key="${key}"]`);
    const stack = railButton.querySelector(`[data-key="${key}"]`);
    const part = parts[key];
    const points = linePoints(stats.history[key]);
    row.querySelector('polyline').setAttribute('points', points.join(' '));
    const area = points.length
      ? [`${points[0].split(',')[0]},${LINE_HEIGHT}`, ...points, `${points.at(-1).split(',')[0]},${LINE_HEIGHT}`]
      : [];
    row.querySelector('polygon').setAttribute('points', area.join(' '));
    const memory = key === 'gpu' ? parts.gpu_memory : part;
    for (const element of [row, stack]) {
      element.querySelector('[data-value]').textContent = part ? `${part.percent}%` : '--';
      element.querySelector('.laptop-meter-warning').toggleAttribute('hidden', !memory?.full);
    }
  }
  for (const [key] of DETAILS) {
    const detail = panel.querySelector(`[data-key="${key}"]`);
    const part = parts[key];
    detail.hidden = !part;
    if (!part) continue;
    detail.classList.toggle('full', part.full);
    detail.querySelector('[data-value]').textContent = part.value;
    detail.querySelector('.laptop-meter-track > div').style.width = `${part.percent}%`;
    detail.querySelector('.laptop-meter-note').textContent = part.note;
  }
  const spoken = DETAILS.filter(([key]) => parts[key])
    .map(([key, name]) => `${name} ${parts[key].percent}%${parts[key].full ? ', almost full' : ''}`);
  if (downloading) spoken.push(`${downloading.text} ${downloading.value}`);
  setStale(stats.stale ? NOT_RUNNING : '');
  if (!stats.stale) {
    const label = `Laptop use: ${spoken.join(', ')}`;
    for (const element of [button, railButton]) element.setAttribute('aria-label', label);
    railButton.title = spoken.join('\n');
  } else {
    for (const [key] of ROWS) {
      button.querySelector(`[data-key="${key}"] [data-value]`).textContent = '--';
      railButton.querySelector(`[data-key="${key}"] [data-value]`).textContent = '--';
    }
  }
  for (const element of [button, railButton]) element.hidden = false;
}

async function poll() {
  timer = null;
  let next = POLL_MS;
  try {
    const response = await fetch('/api/laptop-meter');
    if (response.status === 401 || response.status === 403) {
      setStale(SIGN_IN_AGAIN);
      schedule(POLL_MS * 10);
      return;
    }
    const stats = response.ok ? await response.json() : { available: false };
    if (stats.available) {
      render(stats);
    } else {
      closePanel();
      setStale('');
      button.hidden = true;
      railButton.hidden = true;
      next = POLL_MS * 10;
    }
  } catch {
    setStale(UNREACHABLE);
    for (const [key] of ROWS) {
      button.querySelector(`[data-key="${key}"] [data-value]`).textContent = '--';
      railButton.querySelector(`[data-key="${key}"] [data-value]`).textContent = '--';
    }
  }
  schedule(next);
}

function schedule(delay) {
  if (timer === null && !document.hidden) timer = setTimeout(poll, delay);
}

function start() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  build(sidebar);
  poll();
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearTimeout(timer);
      timer = null;
    } else {
      schedule(0);
    }
  });
}

if (typeof document !== 'undefined') start();
