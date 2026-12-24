// The Laptop card in Settings, System: notifications in Windows and keeping the laptop awake.
// Odysseus Companion does the work (scripts/companion_projects.py).

const API = '/api/laptop-projects';
const POLL_MS = 3000;

let state = null;
let problem = '';
let sent = false;
let card;
let timer = null;
let visible = false;

const safe = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** What the laptop does now, in words. */
export function describeNow(s) {
  if (!s.companion) return 'Odysseus Companion is not running on the laptop.';
  const threads = s.working === 1 ? '1 thread is working' : `${s.working} threads are working`;
  if (!s.working) return 'No thread is working, so the laptop can go to sleep';
  if (s.awake) return `Staying awake, ${threads}`;
  if (s.keep_awake && !s.plugged_in) return `On battery, so the laptop can go to sleep. ${threads[0].toUpperCase()}${threads.slice(1)}.`;
  return `The laptop can go to sleep, ${threads}`;
}

function row(title, text, control = '') {
  return `<div class="ody-update-row"><div><div class="admin-toggle-label">${title}</div><div class="admin-toggle-sub">${text}</div></div>${control}</div>`;
}

function toggle(name, label) {
  return `<label class="admin-switch"><input type="checkbox" data-setting="${name}" aria-label="${label}"${state[name] ? ' checked' : ''}><span class="admin-slider"></span></label>`;
}

function render() {
  const html = '<h2>Laptop</h2>'
    + row('Notifications in Windows', 'When a thread is ready, stops or needs a choice from you, and when something in Odysseus needs you. Not when you have that thread open on your screen.', toggle('notify', 'Notifications in Windows'))
    + row('Keep the laptop awake', 'While a thread works and the laptop is plugged in. The screen can still turn off, and closing the lid still puts it to sleep.', toggle('keep_awake', 'Keep the laptop awake'))
    + row('Now', describeNow(state))
    + row('Test notification', sent ? 'Sent. Nothing to see? Check Do not disturb in Windows.' : 'See if Windows shows them. Do not disturb in Windows hides them.',
      `<button type="button" class="ody-update-button small" data-action="test"${state.companion ? '' : ' disabled'}>Send a test</button>`)
    + (problem ? `<p class="ody-update-problem" role="alert">${safe(problem)}</p>` : '');
  if (card.dataset.html === html) return;
  const focused = card.contains(document.activeElement)
    && (document.activeElement.dataset.setting ? `[data-setting="${document.activeElement.dataset.setting}"]` : '[data-action]');
  card.innerHTML = html;
  card.dataset.html = html;
  card.hidden = false;
  if (focused) card.querySelector(focused)?.focus();
}

async function ask(method = 'GET', path = '', body = undefined) {
  clearTimeout(timer);
  let allowed = true;
  try {
    const response = await fetch(API + path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const answer = await response.json().catch(() => ({}));
    if (response.ok) {
      state = answer;
      if (method !== 'GET') problem = '';
      if (path === '/test') sent = true;
    } else {
      // Someone who is not an admin does not see the card.
      allowed = response.status !== 401 && response.status !== 403;
      if (method !== 'GET') problem = answer.detail || 'This did not work';
    }
  } catch {
    if (method !== 'GET') problem = 'Odysseus does not answer';
  }
  if (state) {
    if (problem) delete card.dataset.html;
    render();
  }
  if (visible && allowed) {
    clearTimeout(timer);
    timer = setTimeout(ask, POLL_MS);
  }
}

function start() {
  const panel = document.querySelector('[data-settings-panel="system"]');
  if (!panel) return;
  card = document.createElement('div');
  card.className = 'admin-card';
  card.id = 'laptop-projects-card';
  card.hidden = true;
  card.addEventListener('change', (event) => {
    const { setting } = event.target.dataset;
    if (setting) ask('PUT', '', { [setting]: event.target.checked });
  });
  card.addEventListener('click', (event) => {
    if (event.target.closest('[data-action="test"]')) ask('POST', '/test');
  });
  const updates = document.getElementById('ody-update-card');
  if (updates) updates.after(card);
  else panel.prepend(card);
  new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    if (visible) ask();
    else {
      clearTimeout(timer);
      sent = false;
      problem = '';
    }
  }).observe(panel);
}

if (typeof document !== 'undefined') start();
