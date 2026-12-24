// Claude with the user's own subscription: signing in, and the row in Added Models.
// The page of Anthropic gives a code. Claude Code, in its own container, turns that into the login.

import { buildUsageViewModel, renderUsageCardHtml } from './chatgptSubscriptionUsage.js';

const API = '/api/claude-subscription';

export function isClaudeSubscription(ep) {
  try {
    return new URL(ep.base_url).hostname === 'claude-code.invalid';
  } catch (_) {
    return false;
  }
}

async function _call(path, options = {}) {
  const response = await fetch(API + path, { credentials: 'same-origin', ...options });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (HTTP ${response.status})`);
  }
  return body;
}

function _post(path, body) {
  const options = { method: 'POST' };
  if (body) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  return _call(path, options);
}

function _make(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text) node.textContent = text;
  return node;
}

/** Shows the steps in `place`. Gives the same kind of result as runProviderDeviceFlow. */
export async function signInToClaude(place, { again = false } = {}) {
  const start = await _post('/login' + (again ? '?again=true' : ''));
  if (start.endpoint) return { status: 'authorized', endpoint: start.endpoint };

  const panel = _make('div', 'adm-copilot-panel');
  const link = _make('a', 'admin-btn-add adm-copilot-auth', '1. Sign in at Anthropic ↗');
  link.href = start.url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  const form = _make('form', 'adm-copilot-coderow');
  const input = _make('input', '');
  input.type = 'text';
  input.placeholder = '2. Paste the code from that page';
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.setAttribute('aria-label', 'Code from the page of Anthropic');
  input.style.cssText = 'flex:1;min-width:0;';
  const send = _make('button', 'admin-btn-sm', 'Connect');
  send.type = 'submit';
  const cancel = _make('button', 'admin-btn-sm', 'Cancel');
  cancel.type = 'button';
  form.append(input, send, cancel);
  const note = _make('div', 'adm-copilot-hint', 'Claude Code keeps the login. Odysseus does not store it.');
  panel.append(link, form, note);
  place.className = '';
  place.replaceChildren(panel);

  return new Promise((resolve) => {
    cancel.addEventListener('click', () => {
      _post('/login/cancel').catch(() => {});
      resolve({ status: 'failed', error: 'canceled' });
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const code = input.value.trim();
      if (!code || send.disabled) return;
      send.disabled = true;
      cancel.disabled = true;
      send.textContent = 'Connecting...';
      try {
        const done = await _post('/login/code', { code });
        resolve({ status: 'authorized', endpoint: done.endpoint });
      } catch (error) {
        resolve({ status: 'failed', error: error.message });
      }
    });
  });
}

export function claudeControlsHtml(ep, esc) {
  return `<div data-claude-controls="${esc(ep.id)}">
    <div class="adm-chatgpt-controls">
      <button type="button" class="admin-btn-sm" data-claude-usage aria-expanded="false">Usage <span aria-hidden="true">▾</span></button>
      <button type="button" class="admin-btn-sm" data-claude-again>Sign in again</button>
      <button type="button" class="admin-btn-sm" data-claude-out>Sign out</button>
    </div>
    <div class="adm-chatgpt-usage-host" data-claude-place hidden></div>
  </div>`;
}

export function wireClaudeControls(box, { esc, reload }) {
  const usage = box.querySelector('[data-claude-usage]');
  const again = box.querySelector('[data-claude-again]');
  const out = box.querySelector('[data-claude-out]');
  const place = box.querySelector('[data-claude-place]');
  box.addEventListener('click', event => event.stopPropagation());

  function say(text, isError = false) {
    place.hidden = false;
    place.replaceChildren(_make('div', isError ? 'admin-error' : 'adm-chatgpt-usage-status', text));
  }

  function setOpen(open) {
    place.hidden = !open;
    usage.setAttribute('aria-expanded', String(open));
    usage.querySelector('span').textContent = open ? '▴' : '▾';
  }

  async function showUsage() {
    setOpen(true);
    say('Loading usage...');
    try {
      const found = await _call('/usage');
      const view = buildUsageViewModel(found);
      if (found.reason === 'reauth') view.message = 'Claude is signed out. Use "Sign in again".';
      place.innerHTML = renderUsageCardHtml(view, { esc, includeReconnect: false });
      const account = found.account || {};
      const ends = account.login_expires_at ? new Date(account.login_expires_at) : null;
      const lines = [account.name, ends && !Number.isNaN(ends.getTime()) ? `Login valid until ${ends.toLocaleDateString()}` : ''];
      const about = lines.filter(Boolean).join(' · ');
      if (about) place.prepend(_make('div', 'adm-chatgpt-usage-status', about));
      const refresh = place.querySelector('[data-adm-chatgpt-usage-refresh]');
      if (refresh) refresh.addEventListener('click', showUsage);
    } catch (error) {
      say(error.message, true);
    }
  }

  usage.addEventListener('click', () => {
    if (usage.getAttribute('aria-expanded') === 'true') setOpen(false);
    else showUsage();
  });
  again.addEventListener('click', async () => {
    again.disabled = true;
    setOpen(false);
    say('Starting Claude sign-in...');
    try {
      const result = await signInToClaude(place, { again: true });
      if (result.status === 'authorized') {
        await reload();
        return;
      }
      if (result.error === 'canceled') place.hidden = true;
      else say(result.error, true);
    } catch (error) {
      say(error.message, true);
    }
    again.disabled = false;
  });
  out.addEventListener('click', async () => {
    out.disabled = true;
    try {
      await _post('/logout');
      setOpen(false);
      say('Signed out. The models stay in the list and work again after you sign in.');
    } catch (error) {
      say(error.message, true);
    }
    out.disabled = false;
  });
}
