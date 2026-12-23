// static/js/parameters.js
//
// The card Parameters in Settings, Integrations: names with a value, for code of Odysseus
// that needs an address or a key. See src/parameters.py.

import uiModule from './ui.js?v=20260916largetoolscroll1';

const API = '/api/parameters';
const card = document.getElementById('parameters-card');
const list = document.getElementById('parameters-list');
const form = document.getElementById('parameters-form');
const problem = document.getElementById('parameters-problem');

async function call(path = '', options = {}) {
  const response = await fetch(API + path, { credentials: 'same-origin', ...options });
  const answer = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof answer?.detail === 'string' ? answer.detail : 'This did not work. Try again.');
  return answer;
}

function element(tag, className, text) {
  const made = document.createElement(tag);
  made.className = className;
  made.textContent = text;
  return made;
}

function show(parameters) {
  problem.textContent = '';
  list.replaceChildren(...parameters.map(({ name, value }) => {
    const row = element('li', '', '');
    const edit = element('button', 'parameters-name', name);
    edit.type = 'button';
    edit.title = 'Change the value';
    edit.addEventListener('click', () => {
      form.elements.name.value = name;
      form.elements.value.value = value ?? '';
      form.elements.value.focus();
    });
    const remove = element('button', 'admin-btn-sm', 'Remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', `Remove ${name}`);
    remove.addEventListener('click', async () => {
      if (!await uiModule.styledConfirm(`Remove ${name}? What uses it stops working.`, { confirmText: 'Remove', danger: true })) return;
      await change(`/${name}`, { method: 'DELETE' });
    });
    row.append(edit, element('span', 'parameters-value', value ?? '••••••••'), remove);
    return row;
  }));
}

async function change(path, options) {
  try {
    show(await call(path, options));
    return true;
  } catch (error) {
    problem.textContent = error.message;
    return false;
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const { name, value } = form.elements;
  const body = JSON.stringify({ name: name.value, value: value.value });
  if (await change('', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body })) {
    form.reset();
    name.focus();
  }
});

const stylesheet = document.createElement('link');
stylesheet.rel = 'stylesheet';
stylesheet.href = '/static/css/parameters.css';
document.head.append(stylesheet);

// Only an admin gets the list, so for anyone else the card stays hidden.
call().then((parameters) => {
  show(parameters);
  card.hidden = false;
}).catch(() => {});
