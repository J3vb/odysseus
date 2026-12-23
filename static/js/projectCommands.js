// static/js/projectCommands.js
//
// Commands of threads in the Projects view: the question if one may run, what it
// gave, and the lists in the project settings. The rules themselves are in
// src/project_threads/commands.py.

const DOUBLE_CLICK_MS = 700;

export function commandParts({ h, button, api, attempt }) {
  const code = text => h('code', {}, text);

  // "[failed, exit code 1, 14 s]" is the first line that the thread got back.
  function result(message, call) {
    let command = '';
    try {
      command = String(JSON.parse(call?.function.arguments || '{}').command || '').trim();
    } catch { /* the model sent broken arguments, the output says so */ }
    const [first, ...rest] = message.content.split('\n');
    const known = first.match(/^\[(.*), (\d+) s\]$/);
    if (!known) return { command, ran: false, output: message.content.replace(/^Error: |^\[|\]$/g, '') };
    const seconds = Number(known[2]);
    const time = seconds < 90 ? `${seconds} s` : `${Math.round(seconds / 60)} min`;
    return { command, ran: true, failed: !message.meta.ok, state: known[1], time, output: rest.join('\n') };
  }

  const oneLine = text => text.replace(/\s+/g, ' ');
  const sentence = (start, command) => ({ text: [`${start} `, code(oneLine(command))], plain: `${start} ${oneLine(command)}` });

  function line(message, call) {
    const { command, ran, failed, state, time } = result(message, call);
    if (!ran) return { ...sentence('Did not run', command), status: 'todo' };
    return { ...sentence('Ran', command), status: failed ? 'failed' : 'done', note: `${state.replace(/, exit code \d+$/, '')}, ${time}` };
  }

  function row(message, call) {
    const { command, ran, failed, state, time, output } = result(message, call);
    return h('details', { class: failed ? 'is-failed' : '' },
      h('summary', {}, code(oneLine(command)), h('span', { class: 'projects-muted' }, ran ? `${state}, ${time}` : 'did not run')),
      h('pre', {}, output));
  }

  // The question. The answer goes to the thread, which then goes on where it stopped.
  function question(chat, done) {
    const { asked } = chat;
    const buttons = [];
    const shown = performance.now();
    const answer = value => async () => {
      // The second half of a double click belongs to the question before this one.
      if (performance.now() - shown < DOUBLE_CLICK_MS) return;
      for (const item of buttons) item.disabled = true;
      if (!await attempt(() => api(`/chats/${chat.id}/command`, 'POST', { id: asked.id, answer: value }))) {
        for (const item of buttons) item.disabled = false;
      }
      await done();
    };
    buttons.push(button(asked.internet ? 'Run once with internet' : 'Run once', answer('once'), { kind: 'is-main' }));
    if (asked.always.length) {
      const always = button('Always allow', answer('always'));
      asked.always.forEach((rule, index) => always.append(index ? ' and ' : '', code(rule)));
      buttons.push(always);
    }
    buttons.push(button("Don't run", answer('no')));
    return h('section', { class: 'projects-command', 'aria-label': 'Question about a command' },
      h('h3', {}, asked.internet ? 'Run this command with internet?' : 'Run this command?'),
      h('pre', { tabIndex: 0 }, asked.command),
      asked.internet
        ? h('div', { class: 'projects-command-risk' }, 'With internet, a command can also send your code to someone else.')
        : h('div', { class: 'projects-muted' }, 'In its own copy of the code. No internet.'),
      h('div', { class: 'projects-command-buttons' }, buttons));
  }

  function list(title, hint, name, rules, save) {
    const input = h('input', {
      type: 'text', class: 'projects-field-input', placeholder: 'Add a command', 'aria-label': `Add a command to ${title}`,
      maxLength: 200, spellcheck: false, autocapitalize: 'off',
    });
    return h('div', { class: 'projects-rules' }, h('strong', {}, title), h('div', { class: 'projects-muted' }, hint),
      h('ul', {}, rules.map(rule => h('li', {}, code(rule), h('button', {
        type: 'button', class: 'projects-icon-btn', title: 'Remove', 'aria-label': `Remove ${rule}`,
        onclick: () => save({ [name]: rules.filter(item => item !== rule) }),
      }, '✕')))),
      h('form', {
        onsubmit: event => {
          event.preventDefault();
          if (input.value.trim()) save({ [name]: [...rules, input.value] }, name);
        },
      }, input, h('button', { type: 'submit', class: 'projects-btn' }, 'Add')));
  }

  // The part "Commands" of the project settings. Every change is saved at once.
  function settings(section, project, changed) {
    const { on, ask, always, never } = project.commands;
    const save = async (change, focus = '') => {
      const fresh = await attempt(() => api(`/projects/${project.id}/commands`, 'PATCH', change));
      if (fresh) changed(fresh);
      if (!section.isConnected) return;
      if (fresh) settings(section, fresh, changed);
      else if (!('always' in change || 'never' in change)) settings(section, project, changed);
      if (focus && fresh) section.querySelector(`[data-rules="${focus}"] input`)?.focus();
    };
    const choice = (label, hint, checked, name) => h('label', { class: 'projects-choice' },
      h('span', {}, h('strong', {}, label), h('span', { class: 'projects-field' }, hint)),
      h('input', {
        type: 'checkbox', role: 'switch', class: 'projects-switch', checked, 'aria-label': label,
        onchange: event => save({ [name]: event.target.checked }),
      }));
    const ready = h('div', { class: 'is-error', 'aria-live': 'polite', hidden: true });
    const always_ = list('Always allowed', 'Also with more words behind it, such as npm test -- meter. Looking at files in the copy is always allowed.', 'always', always, save);
    const never_ = list('Never allowed', 'The thread hears that it may not do this, and you get no question.', 'never', never, save);
    always_.dataset.rules = 'always';
    never_.dataset.rules = 'never';
    section.replaceChildren(...[
      h('h2', {}, 'Commands'), ready,
      choice('Let threads run commands', "Tests, checks and builds, only in the thread's own copy of the code.", on, 'on'),
      ...(on ? [
        choice('Ask before a command that is not in a list',
          'Off: every command without internet runs by itself, except what you never allow.', ask, 'ask'),
        always_, never_,
        h('div', { class: 'projects-muted' }, 'A command that needs internet always asks you first.'),
      ] : []),
    ]);
    if (on) {
      attempt(async () => {
        const state = await api(`/projects/${project.id}/commands`);
        ready.hidden = state.ready;
        ready.textContent = state.ready ? '' : 'Commands cannot run yet. The part that runs them starts within half an hour '
          + 'after an update. To start it now, press "Check now" in the settings of Odysseus, under Updates.';
      });
    }
  }

  return { line, row, question, settings, wants: chat => (chat.asked ? sentence('Wants to run', chat.asked.command).text : ['Wants to run a command']) };
}
