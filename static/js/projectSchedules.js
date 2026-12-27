// static/js/projectSchedules.js
//
// The Scheduled tab of the Projects view: tasks that start by themselves at a
// fixed time. The clock itself is in src/project_threads/schedules.py.

const WEEK = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const THREAD = 'chat:'; // with the id of a thread behind it: go on with that thread
const INTERVALS = [
  ['every 15m', 'Every 15 minutes'],
  ['every 30m', 'Every 30 minutes'],
  ['every 1h', 'Every hour'],
  ['every 2h', 'Every 2 hours'],
  ['every 4h', 'Every 4 hours'],
  ['every 6h', 'Every 6 hours'],
  ['every 12h', 'Every 12 hours'],
];
const REPEATS = [...INTERVALS, ['daily', 'Every day'], ['weekdays', 'Every weekday'], ...WEEK.map((name, index) => [String(index), `Every ${name}`]), ['once', 'Once']];

const dateText = (seconds, options) => new Date(seconds * 1000).toLocaleDateString('en-GB', options);
const timeText = seconds => new Date(seconds * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });

function intervalLabel(repeat) {
  const match = /^every (\d+)([mh])$/.exec(repeat || '');
  if (!match) return null;
  const count = Number(match[1]);
  if (match[2] === 'h') return count === 1 ? 'Every hour' : `Every ${count} hours`;
  return `Every ${count} minutes`;
}

export function whenText({ repeat, at, day }) {
  const interval = intervalLabel(repeat);
  if (interval) return interval;
  if (repeat !== 'once') {
    const found = REPEATS.find(([key]) => key === repeat);
    return `${found ? found[1] : repeat} at ${at}`;
  }
  return `Once, on ${new Date(`${day}T12:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'long' })} at ${at}`;
}

export function scheduleParts({ h, icon, button, api, attempt, popMenu, confirmLines, toggle, stateOf, titleOf, openChat }) {
  let editing = null; // a schedule, or {} for a new one

  function stateText(item) {
    if (item.note) return item.note;
    if (item.target.startsWith(THREAD) && item.is_on) return `in the thread ${titleOf(item.target.slice(THREAD.length))}`;
    const last = item.target === 'thread' && stateOf(item.last_chat_id);
    if (last) return `last time: ${last}`;
    if (!item.is_on) return item.last_at && item.repeat === 'once' ? `started on ${dateText(item.last_at, { day: 'numeric', month: 'long' })}` : 'switched off';
    if (intervalLabel(item.repeat)) return `next: ${timeText(item.next_at)}`;
    return `next: ${dateText(item.next_at, { weekday: 'long', day: 'numeric', month: 'long' })}`;
  }

  function editor(projectId, changed, close) {
    const item = editing;
    const input = (props, ...children) => h(props.tag || 'input', { class: 'projects-field-input', ...props, tag: undefined }, ...children);
    const choice = (label, value, options) => input({ tag: 'select', 'aria-label': label },
      options.map(([key, text]) => h('option', { value: key, selected: key === value }, text)));
    const task = input({ tag: 'textarea', rows: 3, required: true, value: item.task || '', placeholder: 'What has to be done?', 'aria-label': 'Task' });
    const customInterval = item.repeat && intervalLabel(item.repeat) && !REPEATS.some(([key]) => key === item.repeat)
      ? [[item.repeat, intervalLabel(item.repeat)]] : [];
    const repeat = choice('How often', item.repeat || 'weekdays', [...customInterval, ...REPEATS]);
    const at = input({ type: 'time', required: true, value: intervalLabel(item.repeat) ? '08:00' : (item.at || '08:00'), 'aria-label': 'Time' });
    const now = new Date();
    const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    const day = input({ type: 'date', value: item.day || today, min: today, 'aria-label': 'Day' });
    const target = choice('Where', item.target || 'thread', [['thread', 'New thread'], ['main', 'Main chat'],
      ...(item.target?.startsWith(THREAD) ? [[item.target, `The thread ${titleOf(item.target.slice(THREAD.length))}`]] : [])]);
    const fit = () => {
      const isInterval = Boolean(intervalLabel(repeat.value));
      day.hidden = repeat.value !== 'once';
      at.hidden = isInterval;
      at.required = !isInterval;
    };
    repeat.addEventListener('change', fit);
    fit();
    const save = h('button', { type: 'submit', class: 'projects-btn is-main' }, 'Save');
    const node = h('form', {
      class: 'projects-plan-form',
      onsubmit: async event => {
        event.preventDefault();
        save.disabled = true;
        const isInterval = Boolean(intervalLabel(repeat.value));
        const body = {
          task: task.value, repeat: repeat.value, at: isInterval ? '00:00' : at.value.slice(0, 5), day: repeat.value === 'once' ? day.value : '',
          zone: Intl.DateTimeFormat().resolvedOptions().timeZone, target: target.value,
        };
        const done = await attempt(() => (item.id ? api(`/schedules/${item.id}`, 'PUT', body) : api(`/projects/${projectId}/schedules`, 'POST', body)));
        save.disabled = false;
        if (!done) return;
        editing = null;
        await changed();
        close();
      },
    }, task, h('div', { class: 'projects-plan-row' }, repeat, day, at, target),
    h('div', { class: 'projects-plan-row is-end' }, button('Cancel', () => {
      editing = null;
      close();
    }), save));
    setTimeout(() => task.isConnected && task.focus());
    return node;
  }

  function row(item, changed, edit) {
    const title = item.task.trim().split('\n')[0];
    const waits = item.is_on && item.next_at * 1000 <= Date.now(); // for the model server
    const act = (path, method, body) => attempt(async () => {
      try {
        return await api(`/schedules/${item.id}${path}`, method, body);
      } finally {
        await changed();
      }
    });
    const remove = async () => {
      if (await confirmLines(['The task does not start any more. Threads that it started stay.'],
        { title: 'Delete this scheduled task?', confirmText: 'Delete', danger: true })) await act('', 'DELETE');
    };
    return h('div', { class: 'projects-memory-row' },
      h('div', {}, h('span', { class: 'projects-plan-title', title: item.task }, title),
        h('small', { class: item.note && !waits ? 'is-error' : '' }, `${whenText(item)}, ${stateText(item)}`)),
      toggle(`Start "${title}" by itself`, Boolean(item.is_on), event => act('', 'PATCH', { on: event.target.checked })),
      h('button', {
        type: 'button', class: 'projects-more', title: 'Actions', 'aria-label': `Actions for ${title}`, 'aria-haspopup': 'menu',
        onclick: event => popMenu(event, [
          item.target === 'thread' && stateOf(item.last_chat_id) && ['Open the last thread', () => openChat(item.last_chat_id)],
          item.target.startsWith(THREAD) && ['Open the thread', () => openChat(item.target.slice(THREAD.length))],
          ['Start now', async () => {
            const started = await act('/run', 'POST');
            if (started && item.target !== 'main') openChat(started.chat_id);
          }],
          ['Change', () => edit(item)],
          ['Delete', remove, true],
        ]),
      }, icon('more', 16)));
  }

  function render(body, projectId, items, changed, onlyWhenNew = false) {
    const key = JSON.stringify([projectId, items, items.map(item => [stateOf(item.last_chat_id), titleOf(item.target.slice(THREAD.length))])]);
    if (onlyWhenNew && body.dataset.plans === key) return;
    if (editing && editing.projectId !== projectId) editing = null;
    const redraw = () => render(body, projectId, body._plans, changed);
    const edit = item => {
      editing = { ...item, projectId };
      redraw();
    };
    const open = onlyWhenNew && editing && body.querySelector('.projects-plan-form');
    body.dataset.plans = key;
    body._plans = items;
    const list = h('section', {},
      h('div', { class: 'projects-files-head' }, h('h3', {}, `Scheduled, ${items.length}`), !editing && button('New task', () => edit({}))),
      items.map(item => row(item, changed, edit)),
      h('p', { class: 'projects-muted' }, `${items.length ? '' : 'A task starts by itself at the time that you choose, for example a check of the tests every morning. '}`
        + 'Runs while the laptop is on. A missed time runs once, as soon as Odysseus and the model are back.'));
    if (open) open.nextElementSibling.replaceWith(list);
    else body.replaceChildren(...[editing && editor(projectId, changed, () => body.isConnected && redraw()), list].filter(Boolean));
  }

  return { render };
}
