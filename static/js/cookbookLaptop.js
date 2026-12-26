// Local models on this laptop: the Laptop tab, and "This laptop" in the Download tab.
// Odysseus Companion does the work; this page shows its state and passes on clicks.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { bindMenuDismiss } from './escMenuStack.js';
import { topPortalZ } from './toolWindowZOrder.js';
import { mountPictures } from './cookbookPictures.js';
import { mountSpeed } from './cookbookSpeed.js';
import { mountVoice } from './cookbookVoice.js';

const API = '/api/laptop-models';
const POLL_MS = 1500;
const PENDING_MS = 20000;
const GB = 1024 ** 3;
const COLORS = 4;
const FIT_KEY = 'hwfit_fit_only_v1';
const IN_MEMORY = ['loaded', 'loading'];
const FITS = {
  fits: ['good', 'Fits now'],
  later: ['warn', 'Needs more free memory'],
  too_big: ['bad', 'Too big'],
  unknown: ['busy', 'Unknown fit'],
};
const ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1px;margin-right:3px;"><rect x="4" y="5" width="16" height="11" rx="1"/><path d="M2 20h20"/></svg>';

let state = null;
let body = null;
let rescan = () => {};
let timer = null;
let onlyInstalled = false;
let rescanned = false;
let choice = null;
const colors = new Map();
const pending = new Map();
const versions = new Map();
const HERMES = '\u0000hermes';
let checking = false;

const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = (text) => String(text ?? '').replace(/[&<>"']/g, (letter) => escapes[letter]);

export function size(bytes) {
  const amount = (bytes || 0) / GB;
  return `${amount >= 10 || amount === 0 ? Math.round(amount) : amount.toFixed(1)} GB`;
}

export function timeLeft(seconds) {
  if (typeof seconds !== 'number') return '';
  if (seconds < 60) return 'less than a minute left';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} minute${minutes === 1 ? '' : 's'} left`;
  const hours = Math.round(minutes / 60);
  return `about ${hours} hour${hours === 1 ? '' : 's'} left`;
}

export function repoFrom(text) {
  const clean = text.trim().replace(/^(https?:\/\/)?(www\.)?(huggingface\.co|hf\.co)\//i, '');
  const match = /^([\w.-]+\/[\w.-]+)(?:[/?#].*)?$/.exec(clean);
  return match ? match[1] : '';
}

// The part of the memory bar for each model, for Hermes, for other programs and for what is free.
export function memoryParts(models, gpu, use = null) {
  const total = gpu.total_mb * 1024 * 1024;
  const parts = models
    .filter((model) => IN_MEMORY.includes(model.status) && model.memory)
    .map((model) => ({ id: model.id, name: model.id, bytes: Math.min(model.memory, total) }));
  const guess = parts.reduce((sum, part) => sum + part.bytes, 0);
  // What Windows measures is better than our guess, which also counts memory outside the GPU.
  const measured = guess && use?.ours ? Math.min(use.ours, total) : guess;
  for (const part of parts) part.bytes *= measured / guess;
  if (use?.hermes >= GB) {
    parts.push({ id: HERMES, name: use.hermes_model ? `${use.hermes_model} in Hermes` : 'Hermes', bytes: Math.min(use.hermes, total) });
  }
  const known = parts.reduce((sum, part) => sum + part.bytes, 0);
  const used = Math.min(total, Math.max(known, gpu.used_mb * 1024 * 1024));
  // Together they can come out too high, because they are not measured at the same moment.
  const scale = known > total ? total / known : 1;
  for (const part of parts) part.bytes *= scale;
  return { total, used, parts, other: Math.max(0, used - known), free: total - used };
}

function pickColors(models) {
  const loaded = models.filter((model) => IN_MEMORY.includes(model.status)).map((model) => model.id);
  if (state?.gpu_use?.hermes >= GB) loaded.push(HERMES);
  for (const id of colors.keys()) if (!loaded.includes(id)) colors.delete(id);
  for (const id of loaded) {
    if (colors.has(id)) continue;
    const taken = new Set(colors.values());
    let color = 1;
    while (taken.has(color) && color < COLORS) color += 1;
    colors.set(id, color);
  }
}

export function installedFor(model, installed) {
  const repos = [model.name, model.quant_repo, ...(model.gguf_sources || []).map((source) => source?.repo)];
  const short = String(model.name || '').split('/').pop().replace(/-GGUF$/i, '').toLowerCase();
  const found = installed.filter((item) => {
    const id = item.id.toLowerCase();
    return (item.repo && repos.includes(item.repo)) || id === short || id.startsWith(`${short}-`);
  });
  const quant = String(model.quant || '').toUpperCase();
  return found.find((item) => item.quant === quant) || found[0] || null;
}

async function call(path = '', content = null) {
  const options = content
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(content) }
    : {};
  const answer = await fetch(API + path, { credentials: 'same-origin', ...options });
  const result = await answer.json().catch(() => ({}));
  if (!answer.ok) {
    throw new Error(typeof result.detail === 'string' ? result.detail : `Odysseus gave error ${answer.status}.`);
  }
  return result;
}

async function ask(content) {
  if (content.action === 'update') checking = true;
  if (content.model && !['context', 'answers'].includes(content.action)) pending.set(content.model, { until: Date.now() + PENDING_MS, was: statusOf(content.model) });
  render();
  try {
    state = await call('', content);
    render();
    return true;
  } catch (error) {
    pending.delete(content.model);
    checking = false;
    render();
    uiModule.showError(error.message);
    return false;
  }
}

const statusOf = (id) => state?.models.find((model) => model.id === id)?.status;

function settle() {
  if (!state.waiting && state.server !== 'updating') checking = false;
  for (const [id, wait] of pending) {
    const answered = !state.waiting && (state.error || statusOf(id) !== wait.was);
    if (answered || Date.now() > wait.until) pending.delete(id);
  }
}

function percent(model) {
  const { done = 0, total = 0 } = model.progress || {};
  return total ? Math.floor((100 * done) / total) : 0;
}

const button = (action, label, id, extra = '') =>
  `<button type="button" class="cookbook-btn" data-laptop="${action}" data-model="${esc(id)}"${pending.has(id) ? ' disabled' : ''}${extra}>${label}</button>`;

// 262144 is called 262k, as the makers of models do.
export const tokens = (count) => (count >= 1000 ? `${Math.floor(count / 1000)}k` : String(count));

// What stands on the button, and the line below the model when there is something to say about it.
export function contextOf(model) {
  const { context, chosen, contexts, again } = model;
  if (!contexts?.length) return null;
  const running = [...IN_MEMORY, 'sleeping'].includes(model.status);
  const label = chosen ? tokens(chosen) : running && context && !again ? tokens(context) : 'Automatic';
  const now = context ? tokens(context) : '';
  const wanted = chosen ? tokens(chosen) : 'The longest that fits';
  const note = again ? `Now ${now}. ${wanted} starts when the model loads again. An answer that is busy now stops then.`
    : running && chosen && context < chosen ? `${tokens(chosen)} did not fit in the memory, so this model runs with ${now}.` : '';
  return { label, note, again: Boolean(again) };
}

// What a model got when it was loaded: its conversations at the same time, and what it remembers of the older ones.
export function memoryOf({ slots, cache }) {
  const parts = [];
  if (slots) parts.push(`${slots.count} ${slots.count === 1 ? 'slot' : 'slots'}, up to ${tokens(slots.context)} context each`);
  if (cache) parts.push(`keeps ${size(cache.mb * 1024 ** 2)} of older chats, ${cache.checkpoints} checkpoints per chat${cache.most ? '' : ' (less, because memory was short)'}`);
  return parts.join(' \u00B7 ');
}

// How many answers a model can make at the same time: 1, 2 and 4, as far as it has places for them.
export function answerChoices(model) {
  const places = model.slots?.count;
  return [1, 2, 4].filter((number) => number === 1 || !places || number <= places);
}

// A menu under a button of a model, in which one row is the choice of now.
function showMenu(anchor, rows, chosen, help, pick) {
  document.querySelector('.lm-context-menu')?._dismiss?.();
  const menu = document.createElement('div');
  menu.className = 'dropdown session-dropdown-menu projects-menu lm-context-menu';
  menu.setAttribute('role', 'menu');
  menu.innerHTML = rows.map((row) => `<button type="button" role="menuitemradio" aria-checked="${row.value === chosen}" class="dropdown-item-compact" data-value="${row.value}"${row.off ? ' disabled' : ''}>`
    + `<span class="lm-context-row${row.value === chosen ? ' is-chosen' : ''}"><span>${row.name}${row.detail ? `<small>${row.detail}</small>` : ''}</span><span>${row.side || ''}</span></span></button>`).join('')
    + `<p class="lm-help">${help}</p>`;
  document.body.append(menu);
  menu.style.display = 'block';
  menu.style.position = 'fixed';
  menu.style.right = 'auto';
  menu.style.zIndex = String(topPortalZ());
  const at = anchor.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(at.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${at.bottom + 4 + menu.offsetHeight > window.innerHeight ? Math.max(4, at.top - menu.offsetHeight - 4) : at.bottom + 4}px`;
  const dismiss = bindMenuDismiss(menu, () => menu.remove(), (event) => !menu.contains(event.target));
  menu.addEventListener('click', (event) => {
    const picked = event.target.closest('[data-value]');
    if (!picked) return;
    dismiss();
    pick(Number(picked.dataset.value));
  });
  menu.querySelector('.is-chosen')?.closest('button').focus();
}

function contextMenu(anchor) {
  const model = state?.models.find((item) => item.id === anchor.dataset.model);
  if (!model?.contexts?.length) return;
  const best = model.contexts.find((item) => item.fits);
  const rows = [{ value: 0, name: 'Automatic', detail: `The longest that fits${best ? `, now ${tokens(best.size)}` : ''}` },
    ...model.contexts.map((item) => ({ value: item.size, name: tokens(item.size), side: size(item.bytes) + (item.fits ? '' : ' \u00B7 too big now'), off: !item.fits }))];
  showMenu(anchor, rows, model.chosen || 0, 'Memory for the context, on top of the model. A long conversation reads slower.',
    (context) => ask({ action: 'context', model: model.id, context }));
}

// What the menu of Answers says. llama.cpp gives the answers one context together, unless each got a part of the whole.
export function answersHelp({ slots, context }) {
  if (slots?.count === 1) return 'Answers at the same time. This model makes one answer at a time.';
  const apart = slots && context >= slots.count * slots.context;
  const room = !slots ? '' : apart ? `Each has its own context of ${tokens(slots.context)}. `
    : `They share the context of ${tokens(slots.context)}, so long chats may not fit together. `;
  return `Answers at the same time. ${room}The speed test shows if it is faster.`;
}

function answersMenu(anchor) {
  const model = state?.models.find((item) => item.id === anchor.dataset.model);
  if (!model) return;
  const rows = answerChoices(model).map((number) => ({ value: number, name: String(number), detail: number === 1 ? 'One at a time, the others wait' : `${number} chats or threads at the same time` }));
  showMenu(anchor, rows, model.answers || 1, answersHelp(model), (answers) => ask({ action: 'answers', model: model.id, answers }));
}

function modelRow(model) {
  const { id, status } = model;
  const color = colors.get(id);
  const swatch = color ? `<span class="lm-swatch lm-${color}"></span>` : '';
  const parts = [];
  let tag = '';
  let buttons = '';
  let bar = '';
  if (status === 'downloading') {
    const { done, total, seconds_left: left } = model.progress || {};
    parts.push('Downloading', total ? `${size(done)} of ${size(total)}` : size(model.size));
    if (timeLeft(left)) parts.push(timeLeft(left));
    if (model.run) parts.push('starts by itself when ready');
    bar = `<div class="lm-bar"><i style="width:${percent(model)}%"></i></div>`;
    buttons = button('cancel', 'Cancel', id);
  } else if (status === 'cancelled' || status === 'failed') {
    parts.push(status === 'failed' ? model.error || 'The download failed' : 'Download stopped', size(model.size));
    buttons = button('resume', 'Resume', id) + button('delete', 'Delete', id);
  } else {
    if (model.quant) parts.push(esc(model.quant));
    if (IN_MEMORY.includes(status)) {
      tag = `<span class="lm-tag ${status === 'loaded' ? 'good' : 'busy'}">${status === 'loaded' ? 'Loaded' : 'Loading'}</span>`;
      if (model.memory) parts.push(`uses about ${size(model.memory)} of memory`);
      buttons = button('unload', 'Unload', id);
    } else {
      if (status === 'sleeping') tag = '<span class="lm-tag busy">Asleep</span>';
      if (model.run) tag = '<span class="lm-tag busy">Starting</span>';
      if (model.least) parts.push(`needs about ${size(model.least)} of memory`);
      buttons = status === 'sleeping' ? button('unload', 'Unload', id) : button('load', 'Load', id);
    }
    parts.push(`${size(model.size)} on disk`);
    buttons += button('delete', 'Delete', id);
  }
  const context = contextOf(model);
  let again = '';
  const pill = (action, name, value) => button(action, `<span class="lm-soft">${name}</span> ${value} <span class="lm-soft" aria-hidden="true">\u2304</span>`, id, ' aria-haspopup="menu"');
  if (context) {
    // A model that is not there yet has no Context, and then Answers is not for it either.
    buttons = pill('context-menu', 'Context', context.label) + pill('answers-menu', 'Answers', model.answers || 1) + buttons;
    if (context.note) again = `<span class="lm-again lm-meta"><span>${context.note}</span>${context.again ? button('reload', 'Load again', id) : ''}</span>`;
  }
  const got = memoryOf(model);
  const memory = got ? `<span class="lm-meta lm-got">${got}</span>` : '';
  const error = status !== 'failed' && model.error ? `<span class="lm-problem">${esc(model.error)}</span>` : '';
  return `<li><span class="lm-name">${swatch}${esc(id)}${tag}</span><span class="lm-actions">${buttons}</span>`
    + `<span class="lm-meta">${parts.join(' \u00B7 ')}${error}</span>${memory}${again}${bar}</li>`;
}

function memoryCard() {
  if (!state.gpu) return '';
  const { total, used, parts, other, free } = memoryParts(state.models, state.gpu, state.gpu_use);
  const share = (bytes) => `${((100 * bytes) / total).toFixed(2)}%`;
  const key = (color, name, bytes) => `<li><span class="lm-swatch lm-${color}"></span>${esc(name)} <b>${size(bytes)}</b></li>`;
  const blocks = parts.map((part) => `<i class="lm-${colors.get(part.id)}" style="width:${share(part.bytes)}" title="${esc(part.name)}"></i>`);
  if (other) blocks.push(`<i class="lm-other" style="width:${share(other)}" title="Other programs"></i>`);
  const keys = parts.map((part) => key(colors.get(part.id), part.name, part.bytes));
  if (other) keys.push(key('other', 'Other programs', other));
  keys.push(key('free', 'Free', free));
  const loaded = state.models.filter((model) => IN_MEMORY.includes(model.status)).reduce((sum, model) => sum + (model.memory || 0), 0);
  const room = Math.max(0, (state.room_bytes || 0) - loaded);
  const note = state.room_bytes && room < free
    ? `<p class="lm-help">Windows has ${size(room)} left for another model, because the GPU shares its memory with other programs.</p>`
    : '';
  const names = (state.gpu_use?.others || []).map((item) => `${esc(item.name)} ${size(item.bytes)}`);
  const others = other && names.length ? `<p class="lm-help">Other programs that use the most: ${names.join(', ')}.</p>` : '';
  const twice = parts.some((part) => part.id === HERMES)
    ? '<p class="lm-help">Hermes has a model in memory too. Unload it in Hermes to free that memory.</p>'
    : '';
  return `<div class="admin-card"><div class="lm-head"><h2>GPU memory</h2><span class="lm-space"></span><span>${size(used).replace(' GB', '')} of ${size(total)} in use</span></div>`
    + `<div class="lm-stack">${blocks.join('')}</div><ul class="lm-key">${keys.join('')}</ul>${twice}${others}${note}</div>`;
}

const count = (number, word) => `${number} ${word}${number === 1 ? '' : 's'}`;

function elsewhereCard() {
  const { server, models, projects, chats } = state.elsewhere || {};
  if (!server) return '';
  const who = [projects && count(projects, 'project'), chats && count(chats, 'chat')].filter(Boolean).join(' and ');
  const one = projects + chats === 1;
  return `<div class="admin-card"><p class="lm-help" style="margin-top:0;" role="status">${who} still ${one ? 'uses' : 'use'} ${esc(models.join(', '))} from ${esc(server)}. `
    + `A question there loads the model a second time. Let ${one ? 'it' : 'them'} use the one in this list instead?</p>`
    + `<div class="lm-foot"><span></span><button type="button" class="cookbook-btn cookbook-run-btn" data-laptop="move-here">Switch to this laptop</button></div></div>`;
}

function modelsCard() {
  if (!state.companion) {
    return '<div class="admin-card"><div class="lm-head"><h2>Models on this laptop</h2></div><p class="lm-help">Odysseus Companion is not running on the laptop. Start it from the Windows Start menu.</p></div>';
  }
  const running = state.server === 'running';
  const labels = { running: 'Running', stopped: 'Stopped', starting: 'Starting', updating: 'Updating' };
  const busy = !['running', 'stopped'].includes(state.server);
  const toggle = busy ? '' : `<button type="button" class="cookbook-btn" data-laptop="${running ? 'stop' : 'start'}">${running ? 'Stop' : 'Start'}</button>`;
  let engine = '';
  if (state.engine?.total) {
    const done = percent({ progress: state.engine });
    engine = `<p class="lm-help" role="status">Downloading llama.cpp, the program that runs the models: ${done}%.</p><div class="lm-bar"><i style="width:${done}%"></i></div>`;
  } else if (state.engine || checking || state.server === 'updating') {
    engine = '<p class="lm-help" role="status">Looking for the newest llama.cpp...</p>';
  } else if (state.notice) {
    engine = `<p class="lm-help" role="status">${esc(state.notice)}</p>`;
  }
  const rows = state.models.map(modelRow);
  for (const found of state.found) {
    rows.push(`<li><span class="lm-name">${esc(found.id)}<span class="lm-tag busy">From Hermes</span></span><span class="lm-actions">${button('adopt', 'Add', found.id)}</span>`
      + `<span class="lm-meta">Already on this laptop \u00B7 ${size(found.size)} \u00B7 adding it takes no extra space</span></li>`);
  }
  const list = rows.length ? `<ul class="lm-list">${rows.join('')}</ul>` : '<p class="lm-help">No models yet. Pick one in the Download tab, or paste a link below.</p>';
  const footer = `<div class="lm-foot"><span>${state.build ? `llama.cpp ${esc(state.build)} \u00B7 ` : ''}${size(state.free_bytes)} free on disk</span>`
    + `${state.build && !busy && !checking ? '<button type="button" class="cookbook-btn" data-laptop="update">Update llama.cpp</button>' : ''}</div>`;
  const error = state.error ? `<p class="lm-problem" role="alert">${esc(state.error)}</p>` : '';
  return `<div class="admin-card"><div class="lm-head"><h2>Models on this laptop</h2><span class="lm-space"></span>`
    + `<span class="lm-state"><i class="lm-dot${running ? ' on' : ''}"></i>${labels[state.server] || ''}</span>${toggle}</div>${error}${engine}${list}${footer}</div>`;
}

function setHtml(element, html) {
  if (!element || element._shown === html) return;
  const focused = element.contains(document.activeElement) ? document.activeElement : null;
  const { laptop, model } = focused?.dataset || {};
  element.innerHTML = html;
  element._shown = html;
  if (laptop) {
    [...element.querySelectorAll('[data-laptop]')].find((item) => item.dataset.laptop === laptop && item.dataset.model === model)?.focus();
  }
}

function render() {
  if (!body || !state) return;
  pickColors(state.models);
  setHtml(body.querySelector('#laptop-models'), elsewhereCard() + memoryCard() + modelsCard());
  nameLocal();
  const list = body.querySelector('#hwfit-list');
  if (list) markLaptopRows(list);
  const panel = body.querySelector('.hwfit-action-panel');
  if (panel?._laptop) paintPanel(panel);
}

// Without Odysseus Companion "Local" stays what the makers mean by it.
function nameLocal() {
  if (!state.companion || !state.gpu) return;
  for (const option of body.querySelectorAll('#hwfit-server-select option[value="local"], #hwfit-dl-server option[value="local"]')) {
    option.textContent = option.textContent.replace(/Local$/, 'This laptop');
    option.parentElement.style.minWidth = '122px';
  }
}

const visible = () => body?.isConnected && body.offsetParent !== null && !document.hidden;

async function poll() {
  const tab = body?.querySelector('.cookbook-tab.active')?.dataset.backend;
  if (visible() && ['Laptop', 'Search'].includes(tab)) {
    try {
      state = await call();
      settle();
      render();
      scanOnce();
    } catch {
      // Odysseus can be restarting; the next round tries again.
    }
  }
  timer = setTimeout(poll, POLL_MS);
}

// The saved list can still be from the container, which has no GPU.
function scanOnce() {
  if (rescanned || !state.companion || !state.gpu) return;
  rescanned = true;
  if (localStorage.getItem(FIT_KEY) === null) localStorage.setItem(FIT_KEY, '1');
  rescan(true);
}

async function click(event) {
  const target = event.target.closest('[data-laptop]');
  if (!target || target.disabled) return;
  const { laptop: action, model } = target.dataset;
  if (action === 'delete') {
    const sure = await uiModule.styledConfirm(`Delete ${model}? This removes it from the disk of this laptop.`, { confirmText: 'Delete', danger: true });
    if (!sure) return;
  }
  if (action === 'context-menu' || action === 'answers-menu') {
    event.stopPropagation();
    return action === 'context-menu' ? contextMenu(target) : answersMenu(target);
  }
  if (action === 'install-choice') return installChoice(target);
  if (action === 'versions') return showVersions(target.dataset.repo);
  if (action === 'open') return openTab();
  if (action === 'move-here') return moveHere(target);
  await ask(model ? { action, model } : { action });
}

async function moveHere(target) {
  target.disabled = true;
  try {
    state = await call('/move-here', {});
    uiModule.showToast('Done. They use the model on this laptop now.');
  } catch (error) {
    target.disabled = false;
    uiModule.showError(error.message);
  }
  render();
}

function openTab() {
  body.querySelector('.cookbook-tab[data-backend="Laptop"]')?.click();
}

const tagFor = (fit) => `<span class="lm-tag ${FITS[fit][0]}">${FITS[fit][1]}</span>`;

const NO_GGUF = 'Nobody made a GGUF version of this model yet, so it cannot run on this laptop.';

// The version the list asks for, else the only one, else one with as many bits.
export function pickVersion(versions, quant) {
  const wanted = String(quant || '').toUpperCase();
  const bits = wanted.match(/Q\d/)?.[0];
  return versions.find((version) => version.quant === wanted)
    || (versions.length === 1 ? versions[0] : null)
    || (bits && versions.findLast((version) => version.quant.includes(bits)))
    || null;
}

function versionsFor(repo) {
  if (!versions.has(repo)) {
    const asked = call(`/versions?repo=${encodeURIComponent(repo)}`);
    versions.set(repo, asked);
    asked.catch(() => {}).finally(() => setTimeout(() => versions.delete(repo), 60000));
  }
  return versions.get(repo);
}

async function showVersions(text) {
  openTab();
  const input = body.querySelector('#laptop-repo');
  const place = body.querySelector('#laptop-versions');
  const repo = repoFrom(text);
  if (repo) input.value = repo;
  const problem = (message) => { place.innerHTML = `<p class="lm-problem" role="alert">${esc(message)}</p>`; };
  if (!repo) return problem('Type it as org/model-name, or paste a Hugging Face link.');
  place.innerHTML = '<p class="lm-help">Looking on Hugging Face...</p>';
  const mine = Symbol(repo);
  choice = { mine };
  try {
    const found = await versionsFor(repo);
    if (choice?.mine !== mine) return;
    if (!found.versions.length) return problem(NO_GGUF);
    input.value = found.repo;
    choice = { mine, ...found };
    const best = Math.max(0, found.versions.findLastIndex((version) => version.fit === 'fits'));
    place.innerHTML = found.versions.map((version, index) => `<label class="lm-choice"><input type="radio" name="laptop-version" value="${index}"${index === best ? ' checked' : ''}>`
      + `<span>${esc(version.quant)}</span><span class="lm-meta">${size(version.size)}${version.images ? ' \u00B7 reads images' : ''}</span>${tagFor(version.fit)}</label>`).join('')
      + `<div class="lm-foot"><span>${size(found.free_bytes)} free on disk</span><button type="button" class="cookbook-btn" data-laptop="install-choice">Download</button>`
      + '<button type="button" class="cookbook-btn cookbook-run-btn" data-laptop="install-choice" data-run="1">Run</button></div>';
    place.scrollIntoView({ block: 'end', behavior: 'smooth' });
  } catch (error) {
    if (choice?.mine === mine) problem(error.message);
  }
}

async function install(repo, version, run) {
  const known = state?.models.find((model) => model.id === version.id);
  if (known) return known.status === 'ready' && run ? ask({ action: 'load', model: known.id }) : openTab();
  const sent = await ask({ action: 'install', repo, files: version.files, run });
  if (sent) uiModule.showToast(run ? 'Downloading. The model starts when it is ready.' : 'Downloading to this laptop.');
  return sent;
}

async function installChoice(target) {
  const picked = body.querySelector('input[name="laptop-version"]:checked');
  if (!picked || !choice?.versions) return;
  target.disabled = true;
  const sent = await install(choice.repo, choice.versions[Number(picked.value)], target.dataset.run === '1');
  target.disabled = false;
  if (sent) {
    body.querySelector('#laptop-versions').innerHTML = '';
    body.querySelector('#laptop-repo').value = '';
    choice = null;
  }
}

export function mountLaptop(cookbookBody, startScan) {
  body = cookbookBody;
  rescan = startScan;
  const tab = document.createElement('button');
  tab.className = 'cookbook-tab';
  tab.dataset.backend = 'Laptop';
  tab.innerHTML = `${ICON}Laptop`;
  body.querySelector('.cookbook-tab[data-backend="Search"]').after(tab);
  const group = document.createElement('div');
  group.className = 'cookbook-group hidden';
  group.dataset.backendGroup = 'Laptop';
  group.innerHTML = '<div id="laptop-models" class="lm-cards"><p class="lm-help">Looking at the laptop...</p></div><div id="laptop-speed" class="lm-cards"></div><div id="laptop-voice"></div><div id="laptop-pictures"></div>'
    + '<div class="admin-card"><div class="lm-head"><h2>Add a model</h2></div>'
    + '<p class="memory-desc doclib-desc" style="margin-top:6px;">Paste a Hugging Face link, or pick a model in the Download tab.</p>'
    + '<form class="lm-add"><input type="text" class="cookbook-field-input" id="laptop-repo" aria-label="Hugging Face model" placeholder="org/model-name or Hugging Face link"><button class="cookbook-btn">Show versions</button></form>'
    + '<div id="laptop-versions" class="lm-versions"></div></div>';
  body.append(group);
  mountSpeed(group.querySelector('#laptop-speed'), { laptop: () => state });
  mountVoice(group.querySelector('#laptop-voice'), { size });
  mountPictures(group.querySelector('#laptop-pictures'), { size, timeLeft });
  group.addEventListener('click', click);
  group.querySelector('form').addEventListener('submit', (event) => {
    event.preventDefault();
    showVersions(group.querySelector('#laptop-repo').value);
  });
  // A pasted link must go to the laptop too when that is the chosen machine.
  body.querySelector('#cookbook-dl-btn')?.addEventListener('click', (event) => {
    const text = body.querySelector('#cookbook-dl-repo')?.value || '';
    if (!onLaptop() || !repoFrom(text)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    showVersions(text);
  }, { capture: true });
  render();
  clearTimeout(timer);
  timer = setTimeout(poll, 0);
}

function onLaptop() {
  const chosen = body?.querySelector('#hwfit-server-select')?.value;
  return !!(state?.companion && state.gpu && (!chosen || chosen === 'local'));
}

function filterBar(list, shown) {
  let bar = list.parentElement.querySelector('.lm-filter');
  if (!shown) return bar?.remove();
  if (!bar) {
    bar = document.createElement('div');
    bar.className = 'lm-filter';
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', 'Which models to show');
    bar.addEventListener('click', (event) => {
      const filter = event.target.closest('button')?.dataset.filter;
      if (!filter) return;
      onlyInstalled = filter === 'installed';
      if (!onlyInstalled) localStorage.setItem(FIT_KEY, filter === 'fits' ? '1' : '0');
      rescan(false);
    });
    list.before(bar);
  }
  const chosen = onlyInstalled ? 'installed' : localStorage.getItem(FIT_KEY) === '1' ? 'fits' : 'all';
  const options = [['fits', 'Fits this laptop'], ['installed', `On this laptop (${state.models.length})`], ['all', 'All']];
  setHtml(bar, options.map(([id, label]) => `<button type="button" data-filter="${id}" aria-pressed="${id === chosen}">${label}</button>`).join(''));
}

// AWQ, GPTQ and the like never run in llama.cpp. Of the others a GGUF version is looked up later.
const canRun = (model) => model.is_gguf || model.gguf_sources?.length || /^(I?Q\d|B?F16|F32)/i.test(model.quant || '');

// Keep the models llama.cpp can run, and add those that are not in the list of the makers.
export function laptopRows(models, system, search = '') {
  if (!system?.laptop || !state || models.some((model) => model.is_image_gen)) return models;
  const usable = models.filter((model) => !model._isOllama && canRun(model));
  if (!onlyInstalled) return usable;
  const known = usable.filter((model) => installedFor(model, state.models));
  const covered = new Set(known.map((model) => installedFor(model, state.models).id));
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const wanted = (model) => words.every((word) => `${model.repo} ${model.id}`.toLowerCase().includes(word));
  const others = state.models.filter((model) => !covered.has(model.id) && wanted(model)).map((model) => ({
    name: model.repo || model.id,
    quant: model.quant,
    required_gb: (model.memory || model.least || model.size) / GB,
    context: model.context || 0,
    fit_level: 'good',
    is_gguf: true,
    _laptopId: model.id,
  }));
  return [...known, ...others];
}

export function markLaptopRows(list, models = list._laptopModels || [], system = list._laptopSystem) {
  list._laptopModels = models;
  list._laptopSystem = system;
  const shown = !!system?.laptop && !!state;
  filterBar(list, shown);
  if (!shown) return;
  for (const row of list.querySelectorAll('.hwfit-row[data-model]')) {
    const model = models.find((item) => item.name === row.dataset.model);
    const found = model && installedFor(model, state.models);
    const name = row.querySelector('.hwfit-name');
    let tag = name.querySelector('.lm-tag');
    if (!found) { tag?.remove(); continue; }
    const label = { loaded: 'Loaded', loading: 'Loading', downloading: `Downloading ${percent(found)}%`, cancelled: 'Stopped', failed: 'Failed' }[found.status] || 'On laptop';
    if (!tag) {
      tag = document.createElement('span');
      name.append(tag);
    }
    tag.className = `lm-tag ${found.status === 'loaded' ? 'good' : 'busy'}`;
    if (tag.textContent !== label) tag.textContent = label;
  }
}

function paintPanel(panel) {
  const { model, repo, version, problem } = panel._laptop;
  const found = installedFor(model, state.models);
  const actions = panel.querySelector('.hwfit-panel-actions');
  const help = panel.querySelector('.lm-help');
  if (found) {
    const { id, status } = found;
    // cookbookServe.js closes this panel on every button in it that is called Cancel.
    const main = status === 'downloading' ? button('cancel', 'Stop download', id)
      : ['cancelled', 'failed'].includes(status) ? button('resume', 'Resume', id)
      : IN_MEMORY.includes(status) ? button('unload', 'Unload', id)
      : button('load', 'Run', id).replace('cookbook-btn', 'cookbook-btn cookbook-run-btn');
    setHtml(actions, `${main}<button type="button" class="cookbook-btn" data-laptop="open">Open Laptop tab</button>`);
    help.textContent = status === 'downloading'
      ? `Downloading ${percent(found)}%.${found.run ? ' It starts by itself when it is ready.' : ''}`
      : found.error || `${id} is on this laptop.`;
    return;
  }
  const off = version ? '' : ' disabled';
  setHtml(actions, `<button type="button" class="cookbook-btn" data-panel="download"${off}>Download</button>`
    + `<button type="button" class="cookbook-btn cookbook-run-btn" data-panel="run"${off}>Run</button>`
    + `<button type="button" class="cookbook-btn" data-laptop="versions" data-repo="${esc(repo)}">Other versions</button>`);
  if (!version) {
    help.textContent = problem || 'Looking on Hugging Face...';
    return;
  }
  const warning = version.fit === 'fits' ? ''
    : version.fit === 'too_big' ? ' This is too big for this laptop.'
    : version.fit === 'later' ? ` Windows has ${size(state.room_bytes)} of memory for models now, so close other programs first.` : '';
  help.textContent = `Run downloads the model to this laptop and starts it when it is ready. Download only saves it. This is version ${version.quant} from ${repo}. ${size(version.size)} to download, ${size(state.free_bytes)} free on disk.${warning}`;
}

// Returns true when the buttons under a model are for the laptop and need nothing else.
export function laptopPanel(panel, model, repo, system) {
  if (!system?.laptop || !state || model.is_image_gen) return false;
  panel._laptop = { model, repo };
  panel.querySelector('.hwfit-panel-note')?.remove();
  panel.querySelector('.hwfit-panel-actions').innerHTML = '';
  const help = document.createElement('div');
  help.className = 'lm-help';
  panel.append(help);
  panel.addEventListener('click', (event) => {
    const action = event.target.closest('[data-panel]');
    if (!action) return click(event);
    const { version, repo: source } = panel._laptop;
    if (version) install(source, version, action.dataset.panel === 'run');
  });
  paintPanel(panel);
  if (installedFor(model, state.models)) return true;
  versionsFor(repo).then((found) => {
    panel._laptop.repo = found.repo;
    panel._laptop.version = pickVersion(found.versions, model.quant);
    panel._laptop.problem = found.versions.length ? `${model.quant} is not there. Choose another version.` : NO_GGUF;
  }).catch((error) => {
    panel._laptop.problem = error.message;
  }).finally(() => { if (panel.isConnected) paintPanel(panel); });
  return true;
}
