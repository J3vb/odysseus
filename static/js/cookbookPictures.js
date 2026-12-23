// The picture model in the Laptop tab of the Cookbook. Threads in Projects make pictures
// with it. Odysseus Companion does the work; this page shows its state and passes on clicks.

import uiModule from './ui.js?v=20260916largetoolscroll1';

const API = '/api/laptop-pictures';
const POLL_MS = 1500;
const DISK = '18 GB on disk';

let state = null;
let card = null;
let clicked = '';

async function call(content = null) {
  const options = content
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(content) }
    : {};
  const answer = await fetch(API, { credentials: 'same-origin', ...options });
  const result = await answer.json().catch(() => ({}));
  if (!answer.ok) throw new Error(typeof result.detail === 'string' ? result.detail : `Odysseus gave error ${answer.status}.`);
  return result;
}

const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const esc = (text) => String(text ?? '').replace(/[&<>"]/g, (letter) => escapes[letter]);

export function picturesHtml(now, size, timeLeft, waiting = false) {
  if (!now?.companion) return '';
  const off = waiting ? ' disabled' : '';
  const button = (action, label, extra = '') => `<button type="button" class="cookbook-btn${extra}" data-pictures="${action}"${off}>${label}</button>`;
  const need = now.need ? `needs ${size(now.need)} of free memory` : '';
  let tag = '';
  let actions = button('install', 'Download', ' cookbook-run-btn');
  let parts = ['Black Forest Labs', need, DISK];
  let bar = '';
  if (now.status === 'installing') {
    const { done = 0, total = 0, seconds_left: left } = now.progress || {};
    actions = button('cancel', 'Cancel');
    parts = total ? ['Downloading', `${size(done)} of ${size(total)}`, timeLeft(left)] : ['Getting ready to download'];
    bar = `<div class="lm-bar"><i style="width:${total ? Math.floor((100 * done) / total) : 0}%"></i></div>`;
  } else if (now.status !== 'absent') {
    tag = now.status === 'making' ? '<span class="lm-tag busy">Making pictures</span>' : '<span class="lm-tag good">Ready</span>';
    actions = button('delete', 'Delete');
  }
  const problem = now.error ? `<p class="lm-problem" role="alert">${esc(now.error)}</p>` : '';
  return '<div class="admin-card"><div class="lm-head"><h2>Pictures</h2></div>'
    + '<p class="lm-help">With this model, chats and threads in Projects can make pictures. It starts when a chat needs it and closes afterwards.</p>'
    + `${problem}<ul class="lm-list"><li><span class="lm-name">FLUX.2 klein 4B${tag}</span><span class="lm-actions">${actions}</span>`
    + `<span class="lm-meta">${parts.filter(Boolean).join(' \u00B7 ')}</span>${bar}</li></ul></div>`;
}

export function mountPictures(place, { size, timeLeft }) {
  card = place;
  const render = () => {
    const html = picturesHtml(state, size, timeLeft, !!clicked);
    if (card._shown === html) return;
    const focused = card.contains(document.activeElement);
    card.innerHTML = html;
    card._shown = html;
    if (focused) card.querySelector('button')?.focus();
  };
  const take = (next) => {
    state = next;
    // A click shows as busy until Odysseus Companion has picked it up.
    if (!state.waiting) clicked = '';
    render();
  };
  card.addEventListener('click', async (event) => {
    const action = event.target.closest('[data-pictures]')?.dataset.pictures;
    if (!action || clicked) return;
    if (action === 'delete' && !await uiModule.styledConfirm(
      'Delete the picture model? This removes it from the disk of this laptop. Pictures that are already made stay.',
      { confirmText: 'Delete', danger: true })) return;
    clicked = action;
    render();
    try {
      take(await call({ action }));
    } catch (error) {
      clicked = '';
      render();
      uiModule.showError(error.message);
    }
  });
  const poll = async () => {
    if (card !== place) return;
    if (card.isConnected && card.parentElement.offsetParent !== null && !document.hidden) {
      try {
        take(await call());
      } catch {
        // Odysseus can be restarting; the next round tries again.
      }
    }
    setTimeout(poll, POLL_MS);
  };
  setTimeout(poll, 0);
}
