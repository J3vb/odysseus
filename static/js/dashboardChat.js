// static/js/dashboardChat.js
//
// How the chat on the dashboard looks: Odysseus speaks with an emblem and a name, an answer that
// was passed on, a proposed project and the buttons to a project. The chat itself is in projects.js,
// what the agent can do is in src/project_threads/dashboard.py.

const MOST_BUTTONS = 3;
const STARTS = [
  ['How are my projects doing?', 'How are my projects doing?'],
  ['Think along with me', 'I have an idea: '],
  ['Start a new project', 'Make a project for '],
];
const DAY_MS = 86_400_000;

// ── The emblem: a round shield, as on the side of a Greek ship ──

const SIGNS = {
  ship: '<path d="M-15 4C-10 13 9 13 15 2M-15 4C-10 6 8 6 15 2M0 4V-15M-10-12H10C13-7 12-3 9 0H-9C-6-4-7-8-10-12"/>',
  server: '<rect x="-13" y="-12" width="26" height="7" rx="2"/><rect x="-13" y="-2" width="26" height="7" rx="2"/><rect x="-13" y="8" width="26" height="7" rx="2"/><path d="M-8-8.5h1M-8 1.5h1M-8 11.5h1"/>',
  coin: '<circle r="12"/><path d="M-6-6C-2-1 2-1 6-6M-6 6C-2 1 2 1 6 6"/>',
  mail: '<rect x="-14" y="-10" width="28" height="20" rx="2"/><path d="M-14-8L0 3 14-8"/>',
};
// The first match counts. Any other name gets its first letter.
const KNOWN = [[/unraid|server|homelab|docker/i, 'server'], [/crypto|xrp|bitcoin|coin/i, 'coin'], [/odysseus/i, 'ship']];

// The state gives the color: ask, find, wrong, work or quiet.
export function emblem(name, state = 'work', sign = KNOWN.find(([words]) => words.test(name))?.[1]) {
  const holder = document.createElement('template');
  holder.innerHTML = `<svg class="dash-emblem is-${state}" viewBox="-35 -35 70 70" aria-hidden="true"><circle class="dash-shield" r="32"/><circle class="dash-studs" r="26.5"/>${
    SIGNS[sign] ? `<g>${SIGNS[sign]}</g>` : '<text y="9" text-anchor="middle"></text>'}</svg>`;
  const node = holder.content.firstElementChild;
  if (!SIGNS[sign]) node.querySelector('text').textContent = [...name.trim()][0]?.toUpperCase() || '?';
  return node;
}

// ── The names of projects in a text ──

const escaped = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// The longest name first, so "Unraid-Odysseus" is not also the project "Odysseus".
export function namedProjects(text, projects) {
  const found = [];
  let rest = text;
  for (const project of [...projects].sort((a, b) => b.name.length - a.name.length)) {
    const name = new RegExp(`(?<![\\p{L}\\p{N}_-])${escaped(project.name)}(?![\\p{L}\\p{N}_-])`, 'giu');
    const at = rest.search(name);
    if (at < 0) continue;
    found.push({ project, at });
    rest = rest.replace(name, match => ' '.repeat(match.length));
  }
  return found.sort((a, b) => a.at - b.at).slice(0, MOST_BUTTONS).map(({ project }) => project);
}

export function dayText(seconds, now = new Date()) {
  const day = new Date(seconds * 1000);
  const days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(day).setHours(0, 0, 0, 0)) / DAY_MS);
  if (days < 2) return ['Today', 'Yesterday'][Math.max(0, days)];
  return day.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
}

export function greeting(hour = new Date().getHours()) {
  return hour < 5 ? 'Good evening' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
}

export function dashboardParts({ h, icon, button, api, attempt, markdown, projects, openProject }) {
  const goTo = ({ id, name }) => button(`Go to ${name}`, () => openProject(id));

  // One message of Odysseus, with what belongs to it below the text.
  function says(content, below = []) {
    const buttons = [below].flat().filter(Boolean);
    return h('div', { class: 'dash-says' }, emblem('Odysseus'),
      h('div', { class: 'dash-bubble' }, h('strong', { class: 'dash-name' }, 'Odysseus'), content,
        buttons.length > 0 && h('div', { class: 'dash-buttons' }, buttons)));
  }

  const answer = message => says(markdown(message.content), message.meta.tool_calls ? [] : namedProjects(message.content, projects()).map(goTo));

  // The empty chat. A start only fills the bar, so the user finishes the sentence.
  const welcome = start => h('div', { class: 'dash-welcome' }, emblem('Odysseus'), h('h1', {}, `${greeting()}.`),
    h('p', {}, 'I am Odysseus. I keep an eye on your projects, think along with you and pass on what you decide.'),
    h('div', { class: 'dash-buttons' }, STARTS.map(([label, text]) => button(label, () => start(text)))));

  const day = seconds => h('div', { class: 'dash-day' }, dayText(seconds));

  // What a project sent. Odysseus tells it in its own words below it.
  const heard = ({ content, meta: { project, answer: isAnswer } }) => h('details', { class: 'dash-heard' },
    h('summary', {}, `${isAnswer ? 'Answer from' : 'Message from'} ${project.name}`), markdown(content));

  // The user answered a question of a project, here in the chat or in the window next to it.
  function passed(message) {
    const { project, title, question, answer: said } = message.meta.passed;
    const line = h('div', { class: 'dash-passed' }, icon('check', 16), `Passed on to ${project}`);
    if (message.role !== 'report') return line;
    return h('div', { class: 'dash-exchange' },
      says(h('p', {}, h('b', {}, project), title ? `, thread "${title}", asks: ` : ' asks: ', question)),
      h('div', { class: 'projects-message is-user' }, h('div', { class: 'projects-text projects-plain' }, said)), line);
  }

  // A project that Odysseus proposes. Only the button makes it.
  function proposal(message, changed) {
    const wanted = { ...message.meta.new_project };
    if (wanted.project_id) {
      const made = projects().find(({ id }) => id === wanted.project_id);
      return says(h('p', {}, h('b', {}, made?.name || wanted.name), made ? ' is ready.' : ' was made, and is not here any more.',
        made && wanted.first_task && ' Its main chat starts with the first task.'), made && goTo(made));
    }
    const rows = [['name', 'Name', 80, 1], ['goal', 'Goal', 2000, 3], ['first_task', 'First task', 8000, 4], ['code', 'Code folder', 1000, 1]];
    const holder = h('div', {});
    const create = async event => {
      event?.preventDefault();
      const controls = [...holder.querySelectorAll('button, input, textarea')];
      controls.forEach(item => { item.disabled = true; });
      const done = await attempt(() => api('/dashboard/projects', 'POST', {
        message_id: message.id, name: wanted.name.trim(), goal: wanted.goal, first_task: wanted.first_task, code: wanted.code.trim(),
      }));
      controls.forEach(item => { item.disabled = false; });
      if (done) await changed(done);
    };
    const show = () => holder.replaceChildren(says([h('p', {}, 'Shall I create this one?'),
      h('dl', { class: 'dash-new' }, rows.flatMap(([key, label]) => (key === 'first_task' && !wanted[key] ? [] : [h('dt', {}, label), h('dd', {}, wanted[key] || (key === 'code' ? 'New, empty' : '—'))])))],
    [button('Create project', create, { kind: 'is-main' }), button('Change something', change)]));
    const change = () => {
      const fields = rows.map(([key, label, maxLength, lines]) => h('label', { class: 'projects-field' }, h('span', {}, label),
        h(lines > 1 ? 'textarea' : 'input', {
          class: 'projects-field-input', value: wanted[key], maxLength, required: key === 'name', ...(lines > 1 ? { rows: lines } : { type: 'text' }),
          placeholder: key === 'code' ? 'Folder or GitHub link. Empty means a new folder.' : '', oninput: event => { wanted[key] = event.target.value; },
        })));
      holder.replaceChildren(says(h('form', { class: 'dash-new-form', onsubmit: create }, fields,
        h('div', { class: 'dash-buttons' }, h('button', { type: 'submit', class: 'projects-btn is-main' }, 'Create project'), button('Done changing', show)))));
      holder.querySelector('input').focus();
    };
    show();
    return holder;
  }

  return { says, answer, welcome, day, heard, passed, proposal };
}
