// The Anthropic API credit: what is left of this month's credit. An estimate, never a balance:
// Odysseus counts the API costs from the moment the user last filled in a starting balance.
// The backend (/api/claude-credit) does the counting; this file only shapes it. Never invents numbers.

function _num(value) {
  const n = typeof value === 'number' && Number.isFinite(value) ? value : null;
  if (n !== null) return n;
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value);
  return null;
}

/** "$8.19", or "" when there is no number. Never a made-up zero. */
export function money(value) {
  const n = _num(value);
  return n === null ? '' : `$${n.toFixed(2)}`;
}

/** "Jan 17" for an ISO date, or "" when there is none. */
export function shortDate(value) {
  if (!value) return '';
  const at = new Date(value);
  return Number.isNaN(at.getTime()) ? '' : at.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/** Calendar days from `now` to an ISO date, in the time zone of the browser, like shortDate.
 * 0 on the day itself, whatever the hour. null when there is no date. */
export function daysUntil(value, now = new Date()) {
  const at = new Date(value || NaN);
  if (Number.isNaN(at.getTime())) return null;
  const day = date => Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
  return Math.max(0, Math.round((day(at) - day(now)) / 86_400_000));
}

/** Defensive view of the answer of /api/claude-credit. `now` is injected so tests stay still. */
export function creditViewModel(payload, now = new Date()) {
  const p = payload && typeof payload === 'object' ? payload : {};
  const days = daysUntil(p.expires_at, now);
  const expires = shortDate(p.expires_at);
  return {
    status: ['ok', 'no_key', 'error'].includes(p.status) ? p.status : 'error',
    message: typeof p.message === 'string' ? p.message : '',
    monthly: _num(p.monthly),
    used: _num(p.used),
    remaining: _num(p.remaining),
    currency: typeof p.currency === 'string' && p.currency ? p.currency : 'USD',
    estimated: p.estimated !== false,
    renewed: p.renewed === true,
    hint: typeof p.hint === 'string' ? p.hint : '',
    expires,
    daysLabel: days === null ? '' : days <= 0 ? 'due today' : `${days} ${days === 1 ? 'day' : 'days'} left`,
  };
}

/** The short line for the Usage panel and the dashboard. One sentence, in simple English. */
export function creditLine(vm) {
  if (!vm) return '';
  if (vm.status !== 'ok') {
    const said = vm.message || 'not available right now';
    return `API credit: ${said}`;
  }
  const pieces = [`API credit: ${money(vm.used)} used of ${money(vm.monthly)}`];
  if (vm.remaining !== null) pieces.push(`~${money(vm.remaining)} left${vm.estimated ? ' (estimate)' : ''}`);
  if (vm.expires) pieces.push(`expires ${vm.expires}${vm.daysLabel ? ` · ${vm.daysLabel}` : ''}`);
  return pieces.join(' · ');
}

/** The same line without the words "API credit" in front, for places that have their own title. */
export function creditBody(vm) {
  return creditLine(vm).replace(/^API credit: /, '');
}

function _esc(text) {
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/** How much of the credit is left, 0..100, or null when that cannot be worked out. */
export function creditLeftPercent(vm) {
  if (!vm || vm.remaining === null || !(vm.monthly > 0)) return null;
  return Math.max(0, Math.min(100, Math.round((100 * vm.remaining) / vm.monthly)));
}

/**
 * The credit with a bar, in the style of the subscription bars (adm-chatgpt-usage-*).
 * A plain HTML string; without a number or with an error it is just the calm line.
 */
export function creditBarHtml(vm, esc = _esc) {
  if (!vm) return '';
  const left = creditLeftPercent(vm);
  if (vm.status !== 'ok' || left === null) {
    return `<div class="adm-chatgpt-usage-status">${esc(creditLine(vm) || 'API credit: not available right now')}</div>`;
  }
  const tone = left <= 10 ? 'critical' : left <= 30 ? 'warn' : 'ok';
  const expiry = vm.expires ? `expires ${vm.expires}${vm.daysLabel ? ` · ${vm.daysLabel}` : ''}` : '';
  return (
    `<div class="adm-chatgpt-usage-row" data-credit-bar>` +
      `<div class="adm-chatgpt-usage-head">` +
        `<span class="adm-chatgpt-usage-name">API credit</span>` +
        `<span class="adm-chatgpt-usage-remaining">${esc(`~${money(vm.remaining)} left${vm.estimated ? ' (estimate)' : ''}`)}</span>` +
      `</div>` +
      `<div class="adm-chatgpt-usage-bar adm-chatgpt-usage-${tone}" role="progressbar" aria-valuemin="0" aria-valuemax="100"` +
        ` aria-valuenow="${left}" aria-label="API credit, ${left}% left">` +
        `<span class="adm-chatgpt-usage-fill" style="width:${left}%;${tone === 'ok' ? 'background:var(--accent, var(--red))' : ''}"></span>` +
      `</div>` +
      `<div class="adm-chatgpt-usage-meta">` +
        `<span>${esc(`${money(vm.used)} used of ${money(vm.monthly)}`)}</span>` +
        (expiry ? `<span>${esc(expiry)}</span>` : '') +
      `</div>` +
    `</div>`
  );
}

/** The small note under the line: why this is an estimate. Costs of the API arrive late. */
export const CREDIT_NOTE = 'Estimate from API usage. Costs can be a day late.';

/** Where the key and the numbers live. Short and plain, for the dashboard that has no settings button. */
export const CREDIT_SETTINGS_PATH = 'Settings → Added Models → Claude Subscription → Usage';

/** ISO to what a datetime-local field shows ("2027-01-17T06:47"), or "". */
export function toField(value) {
  if (!value) return '';
  const at = new Date(value);
  if (Number.isNaN(at.getTime())) return '';
  const pad = n => String(n).padStart(2, '0');
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/** The settings form of the credit. Values come from GET /api/claude-credit/settings; the key never does. */
export function creditSettingsHtml(settings = {}) {
  const s = settings || {};
  const value = (name, shown, type = 'text', extra = '') =>
    `<input type="${type}" data-credit-field="${name}" value="${shown ?? ''}" ${extra}>`;
  return `
    <div class="adm-chatgpt-usage-row" data-credit-settings>
      <label>Admin key<input type="password" data-credit-field="admin_key" placeholder="${s.key_set ? 'Leave empty to keep' : 'Console Admin key, or service account key with admin role'}" autocomplete="off"></label>
      <label>Monthly ($)<input type="number" step="0.01" min="0" data-credit-field="monthly" value="${_num(s.monthly) ?? ''}"></label>
      <label>Renewal day<input type="number" step="1" min="1" max="28" data-credit-field="day" value="${_num(s.day) ?? ''}"></label>
      <label>Starting balance ($)<input type="number" step="0.01" min="0" data-credit-field="start_balance" value="${_num(s.start_balance) ?? ''}"></label>
      <label>Reference date<input type="datetime-local" data-credit-field="since" value="${toField(s.since)}"></label>
      <label>Expires<input type="datetime-local" data-credit-field="expires" value="${toField(s.expires)}"></label>
      <div class="adm-chatgpt-usage-actions">
        <button type="button" class="admin-btn-sm" data-credit-save>Save</button>
        <span class="adm-chatgpt-usage-status" data-credit-status role="status"></span>
      </div>
    </div>`.trim();
}

/** What the form holds, in the shape POST /api/claude-credit/settings takes. Empty fields are left out,
 * except the key: an emptied key field means "keep", an empty reference or expiry means "clear". */
export function creditFormValues(form) {
  const field = name => form.querySelector(`[data-credit-field="${name}"]`);
  const text = name => (field(name)?.value ?? '').trim();
  const number = name => (text(name) === '' ? null : Number(text(name)));
  const body = {};
  const key = text('admin_key');
  if (key) body.admin_key = key;
  if (number('monthly') !== null) body.monthly = number('monthly');
  if (number('day') !== null) body.day = number('day');
  if (number('start_balance') !== null) body.start_balance = number('start_balance');
  if (field('since')) body.since = field('since').value ? new Date(field('since').value).toISOString() : '';
  if (field('expires')) body.expires = field('expires').value ? new Date(field('expires').value).toISOString() : '';
  return body;
}