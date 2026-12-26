// static/js/projectCommands.js
//
// Commands of threads in the Projects view: the question if one may run, what it
// gave, and the lists in the project settings. The rules themselves are in
// src/project_threads/commands.py.

const DOUBLE_CLICK_MS = 700;
const LAPTOP = 'laptop';
const MODES = {
  ask: ['Ask for approval', 'Asks before every command that is not in your list'],
  approve: ['Approve for me', 'Only asks when a command can reach something outside its own copy of the code'],
  full: ['Full access', 'Does not ask. Commands can use the internet, and your home network and keys where you opened that'],
};

export function commandParts({ h, icon, button, api, attempt, popMenu, confirmLines, current }) {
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
    const places = asked.home.join(' and ');
    const hasKeys = asked.keys.length > 0;
    const buttons = [];
    const shown = performance.now();
    const answer = (value, sure) => async () => {
      // The second half of a double click belongs to the question before this one.
      if (performance.now() - shown < DOUBLE_CLICK_MS) return;
      if (sure && !await sure()) return;
      for (const item of buttons) item.disabled = true;
      if (!await attempt(() => api(`/chats/${chat.id}/command`, 'POST', { id: asked.id, answer: value }))) {
        for (const item of buttons) item.disabled = false;
      }
      await done();
    };
    if (asked.once) buttons.push(button(asked.internet ? 'Run once with internet' : 'Run once', answer('once'), { kind: 'is-main' }));
    if (asked.access) {
      buttons.push(button('Always in this thread', answer('thread')),
        button('Always in this project', answer('project', () => sureForProject(confirmLines))));
    }
    if (asked.always.length) {
      const always = button('Always allow', answer('always'));
      asked.always.forEach((rule, index) => always.append(index ? ' and ' : '', code(rule)));
      buttons.push(always);
    }
    buttons.push(button("Don't run", answer('no')));
    return h('section', { class: 'projects-command', 'aria-label': 'Question about a command' },
      h('h3', {}, asked.internet ? 'Run this command with internet?'
        : asked.access ? `Let this command use your home network${hasKeys ? ' and keys' : ''}?` : 'Run this command?'),
      h('pre', { tabIndex: 0 }, asked.command),
      asked.internet
        ? h('div', { class: 'projects-command-risk' }, 'With internet, a command can also send your code to someone else.',
          current()?.commands.mode === 'full' && ' Full access still asks this, because the project has a key.')
        : asked.access
          ? h('div', { class: 'projects-command-risk' }, `It can reach ${places}. `,
            hasKeys && ['It gets your ', asked.keys.length > 1 ? 'keys ' : 'key ', ...asked.keys.flatMap((name, index) => [index ? ', ' : '', code(name)]),
              '. A thread can do everything that a key allows. '],
            !chat.after_home && 'After this the thread has no internet any more.',
            !asked.once && ' Odysseus runs this proof again later by itself, so once is not enough.')
          : h('div', { class: 'projects-muted' }, places
            ? `With your home network${hasKeys ? ' and keys' : ''}: ${places}. No internet.`
            : 'In its own copy of the code. No network.'),
      h('div', { class: 'projects-command-buttons' }, buttons));
  }

  const removable = (shown, name, onclick) => h('li', {}, shown, h('button', {
    type: 'button', class: 'projects-icon-btn', title: 'Remove', 'aria-label': `Remove ${name}`, onclick,
  }, '✕'));
  const typed = (placeholder, label, more = {}) => h('input', {
    type: 'text', class: 'projects-field-input', placeholder, 'aria-label': label, maxLength: 200, required: true,
    spellcheck: false, autocapitalize: 'off', autocomplete: 'off', ...more,
  });
  const adding = (inputs, add) => h('form', {
    onsubmit: event => {
      event.preventDefault();
      add(...inputs.map(input => input.value.trim()));
    },
  }, inputs, h('button', { type: 'submit', class: 'projects-btn' }, 'Add'));

  // How the user hears what "always" means for a whole project, also with the question of a thread.
  const sureForProject = ask => ask([
    'Every thread of this project then uses your home network and keys without asking, also new threads and scheduled tasks.',
    'A thread can do everything that a key allows.',
  ], { title: 'Always allow this in the whole project?', confirmText: 'Always allow' });

  // The addresses at home that commands can reach, and the keys of this project.
  function home(project, send) {
    const { addresses, keys } = project.commands;
    const change = (list, focus) => send('/home', 'PUT', { addresses: list }, focus);
    const hasLaptop = addresses.some(item => item.address === LAPTOP);
    const places = h('div', { class: 'projects-rules', 'data-rules': 'home' }, h('strong', {}, 'Can be reached'),
      h('div', { class: 'projects-muted' }, 'This list is the same for all projects, also where you said always. Do not add your router, or a device '
        + 'that looks up names for your network such as Pi-hole. A thread could send a key away through it.'),
      h('ul', {}, addresses.map(item => {
        const shown = item.address === LAPTOP ? 'This laptop' : [item.address, item.name].filter(Boolean).join('  ');
        return removable(item.address === LAPTOP ? h('span', {}, shown) : code(shown), shown,
          () => change(addresses.filter(other => other !== item)));
      })),
      adding([typed('192.168.1.10', 'Address of a device'), typed('Name, optional', 'Name of the device', { required: false })],
        (address, name) => change([...addresses, { address, name }], 'home')),
      hasLaptop ? null : h('div', {}, button('Add this laptop', () => change([...addresses, { address: LAPTOP }]))));
    const secrets = h('div', { class: 'projects-rules', 'data-rules': 'keys' }, h('strong', {}, 'Keys'),
      h('div', { class: 'projects-muted' }, 'For this project only. A command gets them only after you said yes, or where you said always. '
        + 'A script finds the key under its name in the environment. A thread can do everything that the key allows, so use one that can only read.'),
      h('ul', {}, keys.map(name => removable(code(name), name, () => send(`/keys/${name}`, 'DELETE')))),
      adding([typed('UNRAID_API_KEY', 'Name of the key', { autocapitalize: 'characters' }),
        typed('Key', 'The key itself', { type: 'password', maxLength: 4000, autocomplete: 'new-password' })],
      (name, value) => send('/keys', 'POST', { name, value }, 'keys')));
    return [places, secrets];
  }

  function list(title, hint, name, rules, save) {
    const input = h('input', {
      type: 'text', class: 'projects-field-input', placeholder: 'Add a command', 'aria-label': `Add a command to ${title}`,
      maxLength: 200, spellcheck: false, autocapitalize: 'off',
    });
    return h('div', { class: 'projects-rules' }, h('strong', {}, title), h('div', { class: 'projects-muted' }, hint),
      h('ul', {}, rules.map(rule => removable(code(rule), rule, () => save({ [name]: rules.filter(item => item !== rule) })))),
      h('form', {
        onsubmit: event => {
          event.preventDefault();
          if (input.value.trim()) save({ [name]: [...rules, input.value] }, name);
        },
      }, input, h('button', { type: 'submit', class: 'projects-btn' }, 'Add')));
  }

  // Gives the changed project, or nothing when the user said no or it went wrong.
  async function setMode(project, mode) {
    if (mode === project.commands.mode) return null;
    if (mode === 'full' && !await confirmLines([
      'Threads then run every command without asking, also with internet. A command can send your code to someone else. A thread can use your home network and keys without asking, where you opened that.',
      'Your "Never allowed" list still counts. With a key in this project, internet still asks.',
    ], { title: 'Turn on full access for this project?', confirmText: 'Turn on' })) return null;
    return attempt(() => api(`/projects/${project.id}/commands`, 'PATCH', { mode }));
  }

  // The button under the text field. Nothing when the threads of this project run no commands.
  function modeButton(project, changed) {
    const { on, mode } = project.commands;
    if (!on) return null;
    const choose = async value => {
      const fresh = await setMode(project, value);
      if (fresh) changed(fresh);
    };
    return h('button', {
      type: 'button', class: `projects-field-input projects-mode${mode === 'full' ? ' is-full' : ''}`, 'aria-haspopup': 'menu',
      title: 'When a command of a thread asks you first', disabled: project.archived_at > 0,
      onclick: event => popMenu(event, Object.entries(MODES).map(([value, [label, detail]]) => [
        h('span', { class: `projects-mode-option${value === mode ? ' is-chosen' : ''}${value === 'full' ? ' is-full' : ''}` },
          h('span', {}, label, h('small', {}, detail)), value === mode && icon('check', 14)),
        () => choose(value)])),
    }, MODES[mode][0], icon('down', 14));
  }

  // The part "Commands" of the project settings. Every change is saved at once.
  function settings(section, project, changed) {
    const { on, mode, always, never, home: atHome, home_always: atHomeAlways } = project.commands;
    const send = async (path, method, change, focus = '') => {
      const fresh = await attempt(() => api(`/projects/${project.id}${path}`, method, change));
      if (fresh) changed(fresh);
      if (!section.isConnected) return;
      if (fresh) settings(section, fresh, changed);
      // Keep what the user typed when it was wrong, but put a switch back.
      else if (!focus) settings(section, project, changed);
      if (focus && fresh) section.querySelector(`[data-rules="${focus}"] input`)?.focus();
    };
    const save = (change, focus) => send('/commands', 'PATCH', change, focus);
    const choice = (label, hint, checked, name) => h('label', { class: 'projects-choice' },
      h('span', {}, h('strong', {}, label), h('span', { class: 'projects-field' }, hint)),
      h('input', {
        type: 'checkbox', role: 'switch', class: 'projects-switch', checked, 'aria-label': label,
        onchange: event => save({ [name]: event.target.checked }),
      }));
    const ready = h('div', { class: 'is-error', 'aria-live': 'polite', hidden: true });
    const pickMode = async value => {
      const fresh = await setMode(project, value);
      if (fresh) changed(fresh);
      if (!section.isConnected) return;
      settings(section, fresh || project, changed);
      section.querySelector('input[type="radio"]:checked')?.focus();
    };
    const modes = h('fieldset', { class: 'projects-modes' }, h('legend', {}, 'When to ask you'),
      Object.entries(MODES).map(([value, [label, detail]]) => h('label', { class: value === 'full' ? 'is-full' : '' },
        h('input', { type: 'radio', name: 'projects-mode', value, checked: value === mode, onchange: () => pickMode(value) }),
        h('span', {}, h('strong', {}, label), h('span', { class: 'projects-field' }, detail)))));
    const pickAccess = async value => {
      if (value && !await sureForProject(confirmLines)) {
        if (section.isConnected) settings(section, project, changed);
        return;
      }
      await save({ home_always: value });
    };
    const access = h('fieldset', { class: 'projects-modes' }, h('legend', {}, 'Using the home network and keys'),
      [[false, 'Ask me each time', 'You see which devices and which keys. You can also say always for one thread.'],
        [true, 'Always allowed in this project', 'Every thread uses them without asking, also new threads and scheduled tasks.']].map(([value, label, detail]) =>
        h('label', {}, h('input', { type: 'radio', name: 'projects-access', checked: value === atHomeAlways, onchange: () => pickAccess(value) }),
          h('span', {}, h('strong', {}, label), h('span', { class: 'projects-field' }, detail)))));
    const always_ = list('Always allowed', 'Also with more words behind it, such as npm test -- meter. Looking at files in the copy is always allowed.', 'always', always, save);
    const never_ = list('Never allowed', 'The thread hears that it may not do this, and you get no question.', 'never', never, save);
    always_.dataset.rules = 'always';
    never_.dataset.rules = 'never';
    section.replaceChildren(...[
      h('h2', {}, 'Commands'), ready,
      choice('Let threads run commands', "Tests, checks and builds, only in the thread's own copy of the code.", on, 'on'),
      ...(on ? [
        modes,
        h('div', { class: 'projects-muted' }, 'A command that needs internet asks every time. Only with Full access it does not, unless this project has a key.'),
        always_, never_,
        choice('Let commands reach my home network',
          'Only the addresses in the list. A command asks you before it uses them and your keys, unless you said always for its thread or for this project, '
          + 'or chose Full access. After the first one the thread has no internet any more.', atHome, 'home'),
        ...(atHome ? [access, ...home(project, send)] : []),
      ] : []),
    ]);
    if (on) {
      attempt(async () => {
        const state = await api(`/projects/${project.id}/commands`);
        const works = state.ready && (!atHome || state.home_ready);
        ready.hidden = works;
        ready.textContent = works ? '' : 'Commands cannot run yet. The part that runs them starts within half an hour '
          + 'after an update. To start it now, press "Check now" in the settings of Odysseus, under Updates.';
      });
    }
  }

  // The part "Page check" of the project settings: how a thread starts the page of this project to look at it.
  function pageCheck(section, project, saved) {
    const input = (value, placeholder, maxLength) => h('input', {
      type: 'text', class: 'projects-field-input', value, placeholder, maxLength, spellcheck: false, autocapitalize: 'off' });
    const command = input(project.page_command, 'npm run dev', 500);
    const address = input(project.page_address, 'http://localhost:5173/', 300);
    const save = h('button', { type: 'submit', class: 'projects-btn' }, 'Save');
    const field = (label, node) => h('label', { class: 'projects-field' }, h('span', {}, label), node);
    section.replaceChildren(...[
      h('h2', {}, 'Page check'),
      h('div', { class: 'projects-field' }, 'A thread opens the page of this project in a browser, clicks in it, reads the console and looks at a screenshot. '
        + 'That happens in its own copy of the code, without internet and without your keys, so it does not ask you first.'),
      !project.commands.on && h('div', { class: 'projects-muted' }, 'This works when threads can run commands. That is off for this project.'),
      h('form', {
        class: 'projects-page-check',
        onsubmit: async event => {
          event.preventDefault();
          save.disabled = true;
          const fresh = await attempt(() => api(`/projects/${project.id}/page-check`, 'PUT', { command: command.value, address: address.value }));
          save.disabled = false;
          if (!fresh) return;
          saved(fresh);
          if (section.isConnected) pageCheck(section, fresh, saved);
        },
      }, field('Start command', command), field('Address of the page', address),
      h('div', { class: 'projects-muted' }, 'Leave both empty when the page is only files. Odysseus then opens index.html.'),
      h('div', {}, save)),
    ].filter(Boolean));
  }

  return { line, row, question, settings, pageCheck, modeButton, wants: chat => (chat.asked ? sentence('Wants to run', chat.asked.command).text : ['Wants to run a command']) };
}
