import { registerEscapeLayer } from './escMenuStack.js';

const API = '/api/odysseus-update';
const PULLS = 'https://github.com/J3vb/odysseus/pull/';
const IDLE_MS = 30000;
const ACTIVE_MS = 1000;
const ANSWER_MS = 5000;
const STEPS = ['Get the new version', 'Back up your data', 'Restart Odysseus', 'Check that it works'];
const SEEN = 'odysseus-update-seen';
const RELOADED = 'odysseus-update-reloaded';

const icon = (paths, name = '') => `<svg class="ody-update-icon ${name}" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`;
const ICONS = {
  update: icon('<path d="M12 4v11M7 10.5l5 5 5-5"/><path d="M5 20h14"/>', 'accent'),
  done: icon('<path d="M5 12.5l4.5 4.5L19 7.5"/>', 'good'),
  busy: icon('<path d="M21 12a9 9 0 1 1-6.2-8.6"/>', 'accent spin'),
  warning: icon('<path d="M12 3L2 20h20L12 3z"/><path d="M12 10v4"/><path d="M12 17v.5"/>', 'warning'),
  failed: icon('<path d="M12 3L2 20h20L12 3z"/><path d="M12 10v4"/><path d="M12 17v.5"/>', 'bad'),
};

let state = null;
let loadedCommit;
let view = '';
let runBefore = '';
let problem = '';
let notice;
let rail;
let dialog;
let card;
let releaseEscape = null;
let timer = null;
let polling = false;

const safe = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

function remembered(storage, key) {
  try { return storage.getItem(key); } catch { return null; }
}

function remember(storage, key, value) {
  try { storage.setItem(key, value); } catch { /* Private windows can refuse this. */ }
}

export function describeWorking(working) {
  const parts = [];
  if (working?.chats) parts.push(plural(working.chats, 'chat'));
  if (working?.threads) parts.push(plural(working.threads, 'thread'));
  if (!parts.length) return '';
  return `${parts.join(' and ')} ${working.chats + working.threads === 1 ? 'is' : 'are'} still working`;
}

export function describeTime(seconds, now = new Date()) {
  const date = new Date(seconds * 1000);
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  if (date.toDateString() === now.toDateString()) return `today at ${time}`;
  return `${date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })} at ${time}`;
}

const isChanging = (s) => s.run?.status === 'running' || ['install', 'rollback', 'rollback_data'].includes(s.waiting);

/** What the sidebar says, or null when there is nothing to say. */
export function describeNotice(s, { loaded, seen } = {}) {
  if (isChanging(s)) return { kind: 'progress', title: 'Updating…', note: '' };
  if (['failed', 'recovery_needed'].includes(s.run?.status) && String(s.run.started_at) !== seen) {
    return { kind: 'failed', title: 'Update failed', note: '' };
  }
  if (loaded && s.current?.commit && s.current.commit !== loaded) {
    return { kind: 'reload', title: 'Odysseus updated', note: 'Reload' };
  }
  if (!s.update || s.skipped) return null;
  const note = plural(s.update.count, 'change');
  return { kind: 'ready', title: s.when_idle ? 'Update waiting' : 'Update ready', note };
}

const runKey = (run) => (run ? `${run.started_at} ${run.finished_at}` : '');

/** How the change ended that the page was waiting for. An older run says nothing about that. */
export function describeOutcome(s, before) {
  if (runKey(s.run) === before) {
    if (s.unanswered) return { view: 'ready', problem: 'Odysseus Companion did not start the update. Check its icon next to the Windows clock.' };
    return { view: 'ready', problem: s.companion_problem || s.error || 'The update did not start.' };
  }
  return { view: s.run.status === 'done' ? 'done' : 'failed', problem: '' };
}

const heading = (symbol, text) => `<h2 id="ody-update-title">${symbol}<span>${text}</span></h2>`;
const button = (text, action, primary = false) => `<button type="button" class="ody-update-button${primary ? ' primary' : ''}" data-action="${action}">${text}</button>`;
const buttons = (...list) => `<div class="ody-update-buttons">${list.join('')}</div>`;
const dim = (text) => `<p class="ody-update-dim">${text}</p>`;

function changeList(update) {
  const rows = update.changes.map(({ title, number }) => `<li><span>${safe(title)}</span>${
    number ? `<a href="${PULLS}${Number(number)}" target="_blank" rel="noopener">PR ${Number(number)}</a>` : ''}</li>`);
  const hidden = update.count - update.changes.length;
  if (hidden > 0) rows.push(`<li><span>And ${plural(hidden, 'more change')}</span></li>`);
  return `<ul class="ody-update-changes" tabindex="0" aria-label="Changes">${rows.join('')}</ul>`;
}

function readyView() {
  const { update } = state;
  if (!update) return heading(ICONS.done, 'Odysseus is up to date') + buttons(button('Close', 'close', true));
  const working = describeWorking(state.working);
  const parts = [
    heading(ICONS.update, 'Update Odysseus'),
    dim('New in your version since the last update:'),
    changeList(update),
  ];
  if (state.skipped) {
    parts.push(`<div class="ody-update-box">${ICONS.warning}<div><strong>You already had this version</strong><span>It did not work, or you went back from it.</span></div></div>`);
  }
  if (working) {
    parts.push(`<div class="ody-update-box">${ICONS.warning}<div><strong>${working}</strong><span>They stop when you update. You can continue them afterwards.</span></div></div>`);
  } else {
    parts.push(dim('Your data is backed up first. Odysseus is away for a moment and this page comes back by itself.'));
  }
  if (state.when_idle) {
    parts.push(dim('The update starts by itself when they finish.'));
    parts.push(buttons(button('Do not update', 'cancel'), button('Update now', 'install'), button('Close', 'close', true)));
  } else if (working) {
    parts.push(buttons(button('Later', 'close'), button('Update now', 'install'), button('Update when they finish', 'install_when_idle', true)));
  } else {
    parts.push(buttons(button('Later', 'close'), button('Update and restart', 'install', true)));
  }
  return parts.join('');
}

function progressView() {
  const run = state.run?.status === 'running' ? state.run : null;
  const step = run ? run.step : -1;
  const back = (run?.action ?? state.waiting ?? '').startsWith('rollback');
  const names = back ? STEPS.with(0, 'Get the previous version') : STEPS;
  const rows = names.map((name, index) => {
    const now = index === Math.max(step, 0);
    const symbol = index < step ? ICONS.done : now ? ICONS.busy : '<span class="ody-update-todo"></span>';
    return `<li class="${now ? 'now' : index < step ? 'done' : ''}"${now ? ' aria-current="step"' : ''}>${symbol}<span>${name}</span></li>`;
  });
  return heading(ICONS.update, back ? 'Going back' : 'Updating Odysseus')
    + `<ol class="ody-update-steps">${rows.join('')}</ol>`
    + dim('You can leave this page open. It reloads when Odysseus is back.')
    + (state.companion ? '' : dim('Odysseus Companion is not running on the laptop. The update continues when you start it.'));
}

function doneView() {
  const run = state.run;
  if (run?.action === 'rollback') {
    return heading(ICONS.done, 'You are back on the previous version')
      + `<p>${run.restore ? 'Your data is back to how it was just before the update.' : 'Your data stayed as it was.'}</p>` + buttons(button('Close', 'close', true));
  }
  const count = run?.count ?? 0;
  return heading(ICONS.done, 'Odysseus is up to date')
    + `<p>${plural(count, 'change')} ${count === 1 ? 'was' : 'were'} added.</p>`
    + buttons(button('Close', 'close', true));
}

function keptNote(kept) {
  if (!kept) return '';
  return kept === 'failed'
    ? '<p>The update was interrupted. Anything you did in Odysseus after that could not be kept.</p>'
    : `<p>The update was interrupted. Anything you did in Odysseus after that is not in your data now, but a copy is in <code>${safe(kept)}</code>.</p>`;
}

function failedView() {
  const run = state.run ?? {};
  const back = run.action === 'rollback';
  const restored = run.message === 'restored';
  const text = restored
    ? `<p>Odysseus did not start with the ${back ? 'previous' : 'new'} version, so ${back ? 'the version you had' : 'your previous version'} is running again. Your data is as it was before.</p>${keptNote(run.kept)}${back ? '' : dim('This update is skipped until there is a newer one.')}`
    : `<p>${safe(run.message || 'Something went wrong.')}</p>${run.status === 'recovery_needed' ? dim('Odysseus Companion keeps trying. "Check now" in Settings, System, Updates does it right away.') : ''}`;
  return heading(ICONS.failed, back ? 'Going back did not work' : 'The update did not work') + text
    + buttons(button('Show log', 'log'), button('Close', 'close', true));
}

const choice = (value, title, text, checked) => `<label class="ody-update-choice"><input type="radio" name="ody-update-data" value="${value}"${checked ? ' checked' : ''}><div><strong>${title}</strong><span>${text}</span></div></label>`;

function goBackView() {
  const working = describeWorking(state.working);
  return heading(ICONS.update, 'Go back to the previous version?')
    + (state.can_go_back_data
      ? `<div class="ody-update-choices" role="radiogroup" aria-labelledby="ody-update-title">${
        choice('rollback', 'Keep my data', 'Everything stays as it is now. If the newer version changed how data is stored, the previous version may not start. Then you stay on the version you have now.', true)}${
        choice('rollback_data', 'Put my data back too', `Your data goes back to ${describeTime(state.previous_at)}, just before the update. Chats, projects and settings from after that are gone.`)}</div>`
        + dim('A backup of how it is now is made first.')
      : '<p>Odysseus restarts. Your data stays as it is now.</p>')
    + (working ? `<div class="ody-update-box">${ICONS.warning}<div><strong>${working}</strong><span>They stop when you go back. You can continue them afterwards.</span></div></div>` : '')
    + buttons(button('Cancel', 'close'), button('Go back', 'rollback', true));
}

const VIEWS = { ready: readyView, progress: progressView, done: doneView, failed: failedView, goback: goBackView };

function setHtml(element, html) {
  if (element.dataset.html === html) return;
  const active = element.contains(document.activeElement) ? document.activeElement : null;
  const focused = active?.dataset.action ?? null;
  const chosen = element.querySelector('input[type="radio"]:checked')?.value;
  const onChoice = active?.type === 'radio';
  element.dataset.html = html;
  element.innerHTML = html;
  const choiceNow = chosen && element.querySelector(`input[type="radio"][value="${chosen}"]`);
  if (choiceNow) choiceNow.checked = true;
  if (onChoice && choiceNow) choiceNow.focus();
  else if (focused || onChoice) (element.querySelector(`[data-action="${focused}"]`) ?? element.querySelector('button'))?.focus();
}

function renderDialog() {
  if (!view || !state) return;
  if (view === 'log') return;
  setHtml(dialog.firstElementChild, VIEWS[view]() + (problem ? `<p class="ody-update-problem" role="alert">${safe(problem)}</p>` : ''));
}

function openView(next) {
  if (next === 'progress' && view !== 'progress') runBefore = runKey(state.run);
  view = next;
  problem = '';
  renderDialog();
  if (dialog.open) return;
  dialog.showModal();
  releaseEscape = registerEscapeLayer(closeView, () => dialog.open);
}

function closeView() {
  if (view === 'failed' || view === 'log') remember(localStorage, SEEN, String(state.run?.started_at));
  view = '';
  problem = '';
  releaseEscape?.();
  releaseEscape = null;
  if (dialog.open) dialog.close();
  renderNotice();
}

async function showLog() {
  let text = '';
  try {
    const response = await fetch(`${API}/log`);
    if (response.ok) text = await response.text();
  } catch { /* The text below says enough. */ }
  view = 'log';
  setHtml(dialog.firstElementChild, `${heading(ICONS.update, 'Update log')}<pre class="ody-update-log" tabindex="0">${safe(text || 'The log could not be read.')}</pre>${buttons(button('Close', 'close', true))}`);
  dialog.querySelector('button').focus();
}

function renderNotice() {
  const now = describeNotice(state, { loaded: loadedCommit, seen: remembered(localStorage, SEEN) });
  for (const element of [notice, rail]) {
    element.hidden = !now;
    element.dataset.kind = now?.kind ?? '';
  }
  if (!now) return;
  const symbol = { progress: ICONS.busy, failed: ICONS.failed }[now.kind] ?? ICONS.update;
  const spoken = now.note ? `${now.title}: ${now.note}` : now.title;
  setHtml(notice, `${symbol}<strong>${now.title}</strong><span>${now.note}</span>`);
  setHtml(rail, symbol);
  rail.title = spoken;
  rail.setAttribute('aria-label', spoken);
}

function row(title, text, control = '') {
  return `<div class="ody-update-row"><div><div class="admin-toggle-label">${title}</div><div class="admin-toggle-sub">${text}</div></div>${control}</div>`;
}

const smallButton = (text, action, { primary = false, off = false } = {}) => `<button type="button" class="ody-update-button small${primary ? ' primary' : ''}" data-action="${action}"${off ? ' disabled' : ''}>${text}</button>`;

function renderCard() {
  if (!card) return;
  const { current, update } = state;
  const off = !state.companion || Boolean(state.waiting) || isChanging(state);
  const version = current?.commit ? safe(current.commit.slice(0, 8)) : 'Not known yet';
  const installed = current?.installed_at ? `, installed ${describeTime(current.installed_at)}` : '';
  const checked = state.checked_at ? `. Last checked ${describeTime(state.checked_at)}.` : '.';
  const warnings = [];
  if (!state.companion) warnings.push('Odysseus Companion is not running on the laptop, so updates cannot be found or installed.');
  else if (state.unanswered) warnings.push('Odysseus Companion did not answer. Stop it with its icon next to the Windows clock and start it again.');
  if (state.companion_problem) warnings.push(`The last check or update did not finish: ${state.companion_problem}`);
  if (state.error) warnings.push(state.error);
  let updateRow = '';
  if (isChanging(state)) {
    updateRow = row('Updating…', 'Odysseus is being replaced by another version.', smallButton('Show progress', 'progress', { primary: true }));
  } else if (update) {
    const title = state.skipped ? 'Update skipped' : state.when_idle ? 'Update waiting' : 'Update ready';
    updateRow = row(title, `${plural(update.count, 'change')} from your GitHub, branch custom`, smallButton('See update', 'ready', { primary: true }));
  } else if (state.checked_at && !state.error) {
    updateRow = row('No update', 'You have the newest version from your GitHub, branch custom');
  }
  setHtml(card, `<h2>${ICONS.update}Updates</h2>`
    + row('Your version', version + installed + checked, smallButton(state.waiting === 'check' ? 'Checking…' : 'Check now', 'check', { off }))
    + warnings.map((text) => `<p class="ody-update-problem">${safe(text)}</p>`).join('')
    + updateRow
    + row('Install updates by itself', 'Only when no chat or thread is working. Off by default.', `<label class="admin-switch"><input type="checkbox" data-action="auto" aria-label="Install updates by itself"${state.auto ? ' checked' : ''}><span class="admin-slider"></span></label>`)
    + row('Previous version', state.can_go_back ? 'Go back if something is wrong.' : 'There is no previous version to go back to.', smallButton('Go back', 'goback', { off: off || !state.can_go_back })));
}

function render() {
  if (view === 'progress' && !isChanging(state)) {
    const outcome = describeOutcome(state, runBefore);
    if (outcome.view === 'done') {
      remember(sessionStorage, RELOADED, '1');
      location.reload();
      return;
    }
    openView(outcome.view);
    problem = outcome.problem;
  }
  renderDialog();
  renderNotice();
  renderCard();
}

async function send(method, path, body) {
  const response = await fetch(API + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : 'Odysseus could not do this.');
  state = answer;
}

async function act(action) {
  problem = '';
  try {
    await send('POST', '', { action });
    if (['install', 'rollback', 'rollback_data'].includes(action)) openView('progress');
    if (action === 'install_when_idle' || action === 'cancel') closeView();
  } catch (error) {
    problem = error instanceof TypeError ? 'Odysseus did not answer. Try again.' : error.message;
  }
  render();
  schedule(ACTIVE_MS);
}

function onClick(event) {
  const target = event.target.closest('[data-action]');
  if (!target || target.disabled) return;
  const { action } = target.dataset;
  if (action === 'close') closeView();
  else if (action === 'log') showLog();
  else if (action === 'auto') {
    send('PUT', '/settings', { auto: target.checked }).catch(() => {}).finally(() => {
      delete card.dataset.html;
      render();
    });
  } else if (action in VIEWS) openView(action);
  else if (action === 'rollback') act(dialog.querySelector('[name="ody-update-data"]:checked')?.value ?? action);
  else act(action);
}

function onNotice() {
  if (notice.dataset.kind === 'reload') location.reload();
  else openView(notice.dataset.kind);
}

function schedule(delay) {
  clearTimeout(timer);
  timer = document.hidden ? null : setTimeout(poll, delay);
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const response = await fetch(API, { signal: AbortSignal.timeout(ANSWER_MS) });
    if (response.status === 401 || response.status === 403) {
      if (!view) return;
    } else if (response.ok) {
      const first = !state;
      state = await response.json();
      loadedCommit ??= isChanging(state) ? undefined : state.current?.commit;
      if (first && remembered(sessionStorage, RELOADED)) {
        sessionStorage.removeItem(RELOADED);
        if (state.run?.status === 'done') openView('done');
      }
      render();
    }
  } catch { /* Odysseus is away during an update; the next round tries again. */ } finally {
    polling = false;
  }
  schedule(view === 'progress' || (state && (isChanging(state) || state.waiting)) ? ACTIVE_MS : IDLE_MS);
}

function build(sidebar) {
  const stylesheet = document.createElement('link');
  stylesheet.rel = 'stylesheet';
  stylesheet.href = '/static/css/odysseus-update.css';
  document.head.appendChild(stylesheet);

  [notice, rail] = ['ody-update-notice', 'ody-update-rail'].map((id) => {
    const element = document.createElement('button');
    element.type = 'button';
    element.id = id;
    element.hidden = true;
    element.addEventListener('click', onNotice);
    return element;
  });
  const meter = document.getElementById('laptop-meter');
  sidebar.insertBefore(notice, meter ?? document.getElementById('sidebar-user-bar'));
  const below = document.getElementById('laptop-meter-rail') ?? document.getElementById('rail-settings');
  below?.parentElement.insertBefore(rail, below);

  dialog = document.createElement('dialog');
  dialog.id = 'ody-update-dialog';
  dialog.setAttribute('aria-labelledby', 'ody-update-title');
  dialog.appendChild(document.createElement('div'));
  dialog.addEventListener('click', onClick);
  dialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    closeView();
  });
  document.body.appendChild(dialog);

  const panel = document.querySelector('[data-settings-panel="system"]');
  if (panel) {
    card = document.createElement('div');
    card.className = 'admin-card';
    card.id = 'ody-update-card';
    card.addEventListener('click', onClick);
    panel.prepend(card);
  }
}

function start() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  build(sidebar);
  poll();
  document.addEventListener('visibilitychange', () => schedule(0));
}

if (typeof document !== 'undefined') start();
