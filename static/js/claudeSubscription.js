// Claude with the user's own subscription: signing in, and the row in Added Models.
// The page of Anthropic gives a code. Claude Code, in its own container, turns that into the login.

import { buildUsageViewModel, renderUsageCardHtml } from './chatgptSubscriptionUsage.js';
import { CREDIT_NOTE, creditBarHtml, creditFormValues, creditSettingsHtml, creditViewModel } from './claudeCredit.js';

const API = '/api/claude-subscription';
const CREDIT_API = '/api/claude-credit';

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

const _ASK_AGAIN_MS = 1500;
const _BUSY = {
  starting: { step: 'Starting...', text: 'Starting Claude Code. This can take a minute.', limit: 3 * 60 * 1000,
    late: 'Claude Code did not start. Look in Settings, System, Updates for what went wrong.' },
  installing: { step: 'Downloading...', text: 'Downloading Claude Code. This happens only once.', limit: 20 * 60 * 1000,
    late: 'Claude Code is still downloading. Try again later.' },
};

/** Asks for the sign-in, and waits while Claude Code is still starting or downloading. Null when canceled. */
async function _askLogin(place, again, onStep) {
  const path = '/login?again=' + again;
  let answer = await _post(path);
  if (!answer.wait) return answer;

  const panel = _make('div', 'adm-copilot-panel');
  const row = _make('div', 'adm-copilot-coderow');
  const text = _make('span', '');
  text.style.cssText = 'flex:1;min-width:0;';
  text.setAttribute('role', 'status');
  const cancel = _make('button', 'admin-btn-sm', 'Cancel');
  cancel.type = 'button';
  row.append(text, cancel);
  const bar = _make('div', 'adm-chatgpt-usage-bar');
  bar.setAttribute('role', 'progressbar');
  bar.setAttribute('aria-label', 'Download of Claude Code');
  const fill = _make('span', 'adm-chatgpt-usage-fill');
  fill.style.background = 'var(--accent, var(--red))';
  bar.append(fill);
  bar.hidden = true;
  panel.append(row, bar);
  place.className = '';
  place.replaceChildren(panel);
  let canceled = false;
  let wake = () => {};
  cancel.addEventListener('click', () => { canceled = true; wake(); });

  let busy = '';
  let since = 0;
  while (answer.wait) {
    if (answer.wait !== busy) {
      busy = answer.wait;
      since = Date.now();
      onStep(_BUSY[busy].step);
    }
    const percent = answer.progress;
    const isKnown = Number.isFinite(percent);
    text.textContent = _BUSY[busy].text + (isKnown ? ` ${percent}%` : '');
    bar.hidden = !isKnown;
    if (isKnown) {
      fill.style.width = `${percent}%`;
      bar.setAttribute('aria-valuenow', percent);
    }
    if (Date.now() - since > _BUSY[busy].limit) throw new Error(_BUSY[busy].late);
    await new Promise(resolve => { wake = resolve; setTimeout(resolve, _ASK_AGAIN_MS); });
    if (canceled) return null;
    answer = await _post(path + '&waiting=true');
  }
  if (canceled) {
    if (answer.url) _post('/login/cancel').catch(() => {});
    return null;
  }
  return answer;
}

/** Shows the steps in `place`. Gives the same kind of result as runProviderDeviceFlow. */
export async function signInToClaude(place, { again = false, onStep = () => {} } = {}) {
  const start = await _askLogin(place, again, onStep);
  if (!start) return { status: 'failed', error: 'canceled' };
  onStep('Signing in...');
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
    <div class="adm-chatgpt-controls" data-claude-version hidden>
      <span class="adm-chatgpt-usage-status" role="status" style="flex:1;min-width:0;"></span>
      <button type="button" class="admin-btn-sm"></button>
    </div>
    <div class="adm-chatgpt-usage-host" data-claude-place hidden></div>
  </div>`;
}

/** The line about the version of Claude Code: what it says, and what the button is for. */
export function versionLine({ version, newest, busy, progress, problem }) {
  const name = version ? `Claude Code ${version}` : 'Claude Code';
  if (busy) {
    const text = Number.isFinite(progress) ? `Downloading a new version, ${progress}%` : 'Looking for a new version...';
    return { text: `${name} · ${text}`, action: '' };
  }
  if (problem) return { text: `${name} · ${problem}`, action: 'Try again' };
  if (newest && newest !== version) return { text: `${name} · Version ${newest} is available`, action: 'Update' };
  return { text: newest ? `${name} · This is the newest version` : name, action: 'Check for update' };
}

async function _wireVersion(box, reload) {
  const line = box.querySelector('[data-claude-version]');
  const text = line.querySelector('span');
  const button = line.querySelector('button');

  async function show() {
    const found = await _call('/version');
    const { text: said, action } = versionLine(found);
    text.textContent = said;
    button.textContent = action || 'Updating...';
    button.disabled = !action;
    line.hidden = false;
    return found;
  }

  async function follow(before) {
    let found = await show();
    while (found.busy) {
      await new Promise(resolve => setTimeout(resolve, _ASK_AGAIN_MS));
      if (!box.isConnected) return;
      found = await show();
    }
    if (found.version === before) return;
    // Signed out, there are no models to ask for. That comes with the next sign-in.
    const isRefreshed = await _post('/models').then(() => true, () => false);
    if (isRefreshed) await reload();
  }

  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const { version } = await _call('/version');
      await _post('/update');
      await follow(version);
    } catch (error) {
      text.textContent = error.message;
      button.disabled = false;
    }
  });
  try {
    const { busy, version } = await show();
    if (busy) await follow(version);
  } catch (_) {
    // Claude Code is not running. The other buttons say so.
  }
}

async function _creditCall(path, options = {}) {
  const response = await fetch(CREDIT_API + path, { credentials: 'same-origin', ...options });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof body.detail === 'string' ? body.detail : 'The credit request failed.');
  }
  return body;
}

/** The block with the API credit below the bars of the subscription: a bar in the same style,
 * a small note, and a settings form the admin can open. It works without the Claude subscription. */
async function showCredit(place) {
  const box = _make('div', 'adm-chatgpt-usage');
  const body = _make('div', '');
  body.setAttribute('role', 'status');
  body.innerHTML = creditBarHtml(creditViewModel({ status: 'error', message: 'loading' }));
  const hint = _make('div', 'adm-chatgpt-usage-meta', '');
  hint.hidden = true;
  const note = _make('div', 'adm-chatgpt-usage-meta', CREDIT_NOTE);
  const toggle = _make('button', 'admin-btn-sm', 'Credit settings');
  toggle.type = 'button';
  // Shown only when there is no key yet: it opens the form right away.
  const openBtn = _make('button', 'admin-btn-sm', 'Open Credit settings');
  openBtn.type = 'button';
  openBtn.hidden = true;
  const formPlace = _make('div', '');
  formPlace.hidden = true;
  box.append(body, hint, note, openBtn, toggle, formPlace);
  place.append(box);

  async function draw() {
    let found;
    try {
      found = creditViewModel(await _creditCall(''));
    } catch (error) {
      found = creditViewModel({ status: 'error', message: error.message });
    }
    body.innerHTML = creditBarHtml(found);
    hint.textContent = found.hint;
    hint.hidden = !found.hint;
    openBtn.hidden = found.status !== 'no_key';
  }

  /** Opens the settings form and fills it once. The toggle and the "Open Credit settings" button share this. */
  async function openForm() {
    if (!formPlace.childElementCount) {
      toggle.disabled = true;
      try {
        formPlace.innerHTML = creditSettingsHtml(await _creditCall('/settings'));
      } catch (error) {
        body.innerHTML = creditBarHtml(creditViewModel({ status: 'error', message: error.message }));
        toggle.disabled = false;
        return;
      }
      toggle.disabled = false;
      // Only for a new form: one that was closed and opened again still has its listener.
      const form = formPlace.querySelector('[data-credit-settings]');
      const save = form.querySelector('[data-credit-save]');
      save.addEventListener('click', async () => {
        const status = form.querySelector('[data-credit-status]');
        status.textContent = 'Saving...';
        save.disabled = true;
        try {
          await _creditCall('/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(creditFormValues(form)) });
          formPlace.hidden = true;
          formPlace.replaceChildren();
          await draw();
        } catch (error) {
          status.textContent = error.message;
          save.disabled = false;
        }
      });
    }
    formPlace.hidden = false;
  }

  toggle.addEventListener('click', async () => {
    if (!formPlace.hidden) {
      formPlace.hidden = true;
      return;
    }
    await openForm();
  });
  openBtn.addEventListener('click', () => openForm());

  await draw();
}

export function wireClaudeControls(box, { esc, reload }) {
  const usage = box.querySelector('[data-claude-usage]');
  const again = box.querySelector('[data-claude-again]');
  const out = box.querySelector('[data-claude-out]');
  const place = box.querySelector('[data-claude-place]');
  box.addEventListener('click', event => event.stopPropagation());
  _wireVersion(box, reload);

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
    // The usage card gets its own place, so the credit block below it stays while this loads.
    const card = _make('div', '');
    place.replaceChildren(card);
    place.hidden = false;
    showCredit(place);
    function say(text, isError = false) {
      card.replaceChildren(_make('div', isError ? 'admin-error' : 'adm-chatgpt-usage-status', text));
    }
    say('Loading usage...');
    try {
      const found = await _call('/usage');
      const view = buildUsageViewModel(found);
      if (found.reason === 'reauth') view.message = 'Claude is signed out. Use "Sign in again".';
      card.innerHTML = renderUsageCardHtml(view, { esc, includeReconnect: false });
      const account = found.account || {};
      const ends = account.login_expires_at ? new Date(account.login_expires_at) : null;
      const lines = [account.name, ends && !Number.isNaN(ends.getTime()) ? `Login valid until ${ends.toLocaleDateString()}` : ''];
      const about = lines.filter(Boolean).join(' · ');
      if (about) card.prepend(_make('div', 'adm-chatgpt-usage-status', about));
      const refresh = card.querySelector('[data-adm-chatgpt-usage-refresh]');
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
