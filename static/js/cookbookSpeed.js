// The speed test in the Laptop tab of the Cookbook: how fast the loaded model reads and
// writes, with one answer and with two at once. Odysseus runs the test; this page shows it.

import uiModule from './ui.js?v=20260916largetoolscroll1';

const API = '/api/laptop-speed';
const POLL_MS = 1500;
const READY = ['loaded', 'sleeping'];
const NAMES = { short: 'Short', medium: 'Medium', long: 'Long' };
const MISSING = { too_long: 'Too long for the context', one_slot: 'One answer at a time' };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
// Two at once has to give this much more in total, else one at a time is the advice.
const WORTH_IT = 1.15;

let state = null;
let card = null;
let shown = '';
let clicked = false;
// Every look at Odysseus gets a number, so one that comes back late never replaces what a click just gave.
let asked = 0;
let taken = 0;

const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const esc = (text) => String(text ?? '').replace(/[&<>"]/g, (letter) => escapes[letter]);
const whole = (value) => Math.round(value).toLocaleString('en-US');
const speed = (value) => (value < 10 ? value.toFixed(1) : whole(value));
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const together = (row) => row.two.write.reduce((sum, value) => sum + value, 0);

async function call(content = null) {
  const options = content
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(content) }
    : {};
  const answer = await fetch(API, { credentials: 'same-origin', ...options });
  const result = await answer.json().catch(() => ({}));
  if (!answer.ok) throw new Error(typeof result.detail === 'string' ? result.detail : `Odysseus gave error ${answer.status}.`);
  return result;
}

// "today 07:12", "yesterday 07:12" or "24 Dec 07:12", in the time of this computer.
export function when(seconds, now = Date.now()) {
  const at = new Date(seconds * 1000);
  const time = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
  const day = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((day(new Date(now)) - day(at)) / 86400000);
  if (days === 0) return `today ${time}`;
  if (days === 1) return `yesterday ${time}`;
  return `${at.getDate()} ${MONTHS[at.getMonth()]} ${time}`;
}

// Two models can have the same version name. Then the whole name is needed to tell them apart.
function namer(tests) {
  const models = new Map();
  for (const test of tests) models.set(test.quant, (models.get(test.quant) || new Set()).add(test.model));
  const same = [...models.values()].some((found) => found.size > 1);
  return (test) => (same || !test.quant ? test.model : test.quant);
}

export function warningOf(test) {
  if (test.counts !== false) return '';
  const what = test.screen === 'off'
    ? `The screen ${test.broke ? 'went off' : 'was off'}`
    : `The laptop ${test.broke ? 'went on battery' : 'ran on battery'}`;
  return `${what} during this test. The GPU is slow then, so these numbers do not count.`;
}

// What two answers at once give, and which choice of Answers fits that.
export function verdictOf(test, answers = 0) {
  if (test.counts === false) return '';
  const rows = (test.rows || []).filter((row) => row.write && row.two?.write?.length);
  if (!rows.length) {
    return (test.rows || []).some((row) => row.two_note === 'one_slot')
      ? 'This model makes one answer at a time, so two at once is not tested.' : '';
  }
  const gain = (row) => together(row) / row.write;
  const say = (row) => {
    const times = gain(row);
    const much = times >= 1.05 ? `${times.toFixed(1)} times more` : times <= 0.95 ? 'less' : 'the same';
    return `${much} with ${esc(row.length)} chats`;
  };
  const last = rows[rows.length - 1];
  const parts = rows.length > 1 ? [say(rows[0]), say(last)] : [say(last)];
  const advised = gain(last) >= WORTH_IT ? 2 : 1;
  const advice = !answers ? `Answers at ${advised}` : answers === advised ? `keep Answers at ${advised}` : `set Answers to ${advised}`;
  const shared = advised > 1 && test.context && test.shared !== false ? ` Two chats then share the context of ${Math.floor(test.context / 1000)}k.` : '';
  return `Two at once: ${parts.join(', ')}. Advice: ${advice}.${shared}`;
}

// The two models that were tested last, by how fast they write in a short chat.
export function compareOf(tests) {
  const name = namer(tests);
  const found = new Map();
  for (const test of tests) {
    const write = test.counts !== false && test.rows?.find((row) => row.length === 'short')?.write;
    if (write && !found.has(test.model)) found.set(test.model, { name: name(test), write });
    if (found.size === 2) break;
  }
  if (found.size < 2) return '';
  const [fast, slow] = [...found.values()].sort((one, other) => other.write - one.write);
  const times = fast.write / slow.write;
  return times < 1.05
    ? `${esc(fast.name)} and ${esc(slow.name)} write about as fast.`
    : `${esc(fast.name)} writes ${times.toFixed(1)} times faster than ${esc(slow.name)}.`;
}

const number = (value, unit = 'tok/s', extra = '') =>
  `<span class="sp-number${extra}">${speed(value)}</span> <span class="lm-soft">${unit}</span>`;
const missing = (note) => `<span class="lm-soft">${MISSING[note] || '\u2014'}</span>`;

function rowHtml(row) {
  let two = missing(row.two_note);
  if (row.two?.write?.length) {
    const [one, other] = row.two.write.map(speed);
    const worse = row.write && together(row) < row.write ? ' sp-worse' : '';
    two = `${number(together(row), 'tok/s together', worse)}<small>${one === other ? `${one} each` : `${one} and ${other}`}</small>`;
  }
  const read = row.tokens ? ` title="${whole(row.tokens)} tokens read"` : '';
  return `<tr><th scope="row"${read}>${NAMES[row.length] || esc(row.length)}<small>${whole(row.target)} tokens</small></th>`
    + `<td>${row.read ? number(row.read) : missing(row.one_note)}</td>`
    + `<td>${row.write ? number(row.write) : missing(row.one_note)}</td><td>${two}</td></tr>`;
}

function aboutTest(test, now) {
  const parts = [when(test.time, now), esc(test.quant || test.model)];
  if (test.build) parts.push(`llama.cpp ${esc(test.build)}`);
  if (test.screen) parts.push(`screen ${esc(test.screen)}`);
  if (test.power) parts.push(test.power === 'mains' ? 'on mains power' : 'on battery');
  return parts.join(' \u00B7 ');
}

function testHtml(test, isLast, answers, now) {
  const warning = warningOf(test);
  const verdict = verdictOf(test, answers);
  return (warning ? `<p class="sp-warning" role="status"><i aria-hidden="true"></i><span>${warning}</span></p>` : '')
    + `<p class="lm-help sp-about">${isLast ? 'Last test' : 'Test of'}${isLast ? ':' : ''} ${aboutTest(test, now)}</p>`
    + '<table class="sp-table"><thead><tr><th scope="col">Chat length</th><th scope="col">Reading</th>'
    + '<th scope="col">Writing, 1 answer</th><th scope="col">Writing, 2 at once</th></tr></thead>'
    + `<tbody>${(test.rows || []).map(rowHtml).join('')}</tbody></table>`
    + (verdict ? `<p class="sp-verdict">${verdict}</p>` : '');
}

function runHtml(run) {
  const waiting = run.status === 'waiting';
  const many = run.answers === 1 ? '1 answer' : `${run.answers} at once`;
  const step = waiting ? 'Waiting for the answer that is busy now'
    : run.step ? `Step ${run.step} of ${run.steps} \u00B7 ${esc(run.length)} chat, ${many}` : 'Getting ready';
  const doing = waiting ? 'The test starts when the model is free.'
    : !run.step ? 'Looking how this model counts its tokens.'
    : run.phase === 'writing' ? 'Writing the answer.'
    : `Reading ${whole(run.read)} of ${whole(run.total)} tokens.`;
  return '<div class="admin-card"><div class="lm-head"><h2>Speed test</h2><span class="lm-space"></span>'
    + '<button type="button" class="cookbook-btn" data-speed="stop">Stop</button></div>'
    + `<div class="lm-bar sp-bar" role="progressbar" aria-label="Speed test" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(100 * run.part)}"><i style="width:${Math.round(100 * run.part)}%"></i></div>`
    + `<p class="sp-step">${step}</p><p class="lm-help">${doing} Chats and threads wait until the test is done.</p></div>`;
}

function earlierHtml(tests, chosen, now) {
  if (tests.length < 2) return '';
  const name = namer(tests);
  const write = (test, length) => {
    const found = test.rows?.find((row) => row.length === length)?.write;
    return `<td class="sp-number">${found ? speed(found) : '\u2014'}</td>`;
  };
  const tag = (test) => (test.counts === false ? `<span class="lm-tag warn">${test.screen === 'off' ? 'screen off' : 'on battery'}</span>` : '');
  const rows = tests.map((test) => `<tr data-speed="show" data-test="${esc(test.id)}"${test.id === chosen.id ? ' class="is-shown"' : ''}>`
    + `<th scope="row"><button type="button" data-speed="show" data-test="${esc(test.id)}" aria-pressed="${test.id === chosen.id}">${capital(when(test.time, now))}</button></th>`
    + `<td>${esc(name(test))}${tag(test)}</td>${write(test, 'short')}${write(test, 'long')}</tr>`).join('');
  const compared = compareOf(tests);
  return '<div class="admin-card"><div class="lm-head"><h2>Earlier tests</h2></div>'
    + '<table class="sp-table sp-earlier"><thead><tr><th scope="col">When</th><th scope="col">Model</th>'
    + `<th scope="col">Short chat</th><th scope="col">Long chat</th></tr></thead><tbody>${rows}</tbody></table>`
    + `<p class="lm-help">Writing with 1 answer, in tok/s.${compared ? ` ${compared}` : ''} Click a row for all numbers.</p></div>`;
}

// `now` is what Odysseus says about the test, `laptop` what it says about the models.
export function speedHtml(now, laptop, chosenId = '', waiting = false, clock = Date.now()) {
  if (!now || !laptop?.companion) return '';
  const tests = now.tests || [];
  const chosen = tests.find((test) => test.id === chosenId) || tests[0];
  if (now.run) return runHtml(now.run) + (chosen ? earlierHtml(tests, chosen, clock) : '');
  const ready = (laptop.models || []).filter((model) => READY.includes(model.status));
  const model = ready[0];
  const answers = (laptop.models || []).find((item) => item.id === chosen?.model)?.answers || 0;
  const again = tests[0] && tests[0].counts === false;
  const help = !model ? 'Load a model to test it. The test takes about 6 minutes, and chats and threads wait.'
    : `Tests ${ready.length > 1 ? `${esc(model.id)}, the first model that is loaded` : 'the loaded model'}. Takes about 6 minutes. Chats and threads wait.`;
  const button = `<button type="button" class="cookbook-btn cookbook-run-btn" data-speed="start" data-model="${esc(model?.id || '')}"${model && !waiting ? '' : ' disabled'}>${again ? 'Run again' : 'Run test'}</button>`;
  const problem = now.error ? `<p class="lm-problem" role="alert">${esc(now.error)}</p>` : '';
  return `<div class="admin-card"><div class="lm-head"><h2>Speed test</h2><span class="lm-space"></span>${button}</div>`
    + `<p class="lm-help">${help}</p>${problem}${chosen ? testHtml(chosen, chosen === tests[0], answers, clock) : ''}</div>`
    + (chosen ? earlierHtml(tests, chosen, clock) : '');
}

export function mountSpeed(place, { laptop }) {
  card = place;
  const render = () => {
    const html = speedHtml(state, laptop(), shown, clicked);
    if (card._shown === html) return;
    const { speed: action, test } = (card.contains(document.activeElement) ? document.activeElement : null)?.dataset || {};
    card.innerHTML = html;
    card._shown = html;
    if (action) {
      [...card.querySelectorAll('button[data-speed]')].find((item) => item.dataset.speed === action && item.dataset.test === test)?.focus();
    }
  };
  const take = (next, order) => {
    if (order <= taken) return;
    taken = order;
    state = next;
    render();
  };
  card.addEventListener('click', async (event) => {
    const target = event.target.closest('[data-speed]');
    if (!target || target.disabled) return;
    const { speed: action, test, model } = target.dataset;
    if (action === 'show') {
      shown = test;
      return render();
    }
    if (clicked) return;
    clicked = true;
    if (action === 'start') shown = '';
    render();
    try {
      state = await call(action === 'start' ? { action, model } : { action });
      taken = asked;
      clicked = false;
      render();
    } catch (error) {
      clicked = false;
      render();
      uiModule.showError(error.message);
    }
  });
  const poll = async () => {
    if (card !== place) return;
    if (card.isConnected && card.parentElement.offsetParent !== null && !document.hidden) {
      const order = ++asked;
      try {
        take(await call(), order);
      } catch {
        // Odysseus can be restarting; the next round tries again.
      }
    }
    setTimeout(poll, POLL_MS);
  };
  setTimeout(poll, 0);
}
