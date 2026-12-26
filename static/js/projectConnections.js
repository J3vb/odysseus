// static/js/projectConnections.js
//
// Connections (MCP servers) in the Projects view: the menu behind the + of a
// chat, the question before a change, and what is always allowed. The rules
// themselves are in src/project_threads/connections.py.

const DOUBLE_CLICK_MS = 700;

const capital = text => text.charAt(0).toUpperCase() + text.slice(1);

export function connectionParts({ h, api, attempt, bindMenuDismiss, openSettings }) {
  const what = ({ tool, server }) => `${capital(tool)} in ${server}`;

  function row({ id, name, tools, connected, on }, chatId, leave) {
    const input = h('input', {
      type: 'checkbox', role: 'switch', class: 'projects-switch', checked: on, 'aria-label': name,
      onchange: async () => {
        input.disabled = true;
        const wanted = input.checked;
        if (!await attempt(() => api(`/chats/${chatId}/connections`, 'PUT', { id, on: wanted }))) input.checked = !wanted;
        input.disabled = false;
      },
    });
    return h('div', { class: 'projects-plus-row' },
      h('span', {}, name, connected
        ? h('small', {}, `${tools} ${tools === 1 ? 'tool' : 'tools'}`)
        : h('small', {}, 'Not connected. ', h('button', { type: 'button', onclick: () => leave(openSettings) }, 'Open the settings'), ' to sign in.')),
      input);
  }

  // The menu stands above the text field of the chat.
  function menu(anchor, holder, chatId, isThread, addFile) {
    const open = holder.querySelector('.projects-plus');
    if (open) {
      open._dismiss();
      return;
    }
    let dismiss = null;
    const leave = action => {
      dismiss();
      action();
    };
    const list = h('div', { class: 'projects-plus-list', 'aria-live': 'polite' }, h('small', {}, 'Looking for connections'));
    const node = h('div', { class: 'projects-plus', role: 'dialog', 'aria-label': 'Add' },
      h('button', { type: 'button', class: 'projects-plus-file', onclick: () => leave(addFile) }, 'Add a picture or a text file'),
      h('h4', {}, isThread ? 'Connections in this thread' : 'Connections for new threads'), list);
    holder.append(node);
    anchor.setAttribute('aria-expanded', 'true');
    dismiss = bindMenuDismiss(node, () => {
      const inside = node.contains(document.activeElement);
      node.remove();
      anchor.setAttribute('aria-expanded', 'false');
      if (inside) anchor.focus();
    }, event => !node.contains(event.target) && !anchor.contains(event.target));
    node.querySelector('button').focus();
    api(`/chats/${chatId}/connections`).then(({ connections }) => list.replaceChildren(...(connections.length
      ? connections.map(item => row(item, chatId, leave))
      : [h('small', {}, 'There are none yet. ', h('button', { type: 'button', onclick: () => leave(openSettings) }, 'Open the settings'), ' to add one, such as Home Assistant.')])),
    error => list.replaceChildren(h('small', { class: 'is-error', role: 'alert' }, error.message)));
  }

  const isPlain = value => typeof value !== 'object' && !/[,\n]/.test(value);
  const shown = value => (typeof value === 'string' ? value
    : Array.isArray(value) && value.length && value.every(isPlain) ? value.join(', ') : JSON.stringify(value, null, 2));

  // The question. The answer goes to the thread, which then goes on where it stopped.
  function question(chat, done) {
    const { connection: asked } = chat;
    const opened = performance.now();
    const answer = value => async () => {
      // The second half of a double click belongs to the question before this one.
      if (performance.now() - opened < DOUBLE_CLICK_MS) return;
      const buttons = [...node.querySelectorAll('.projects-ask-option')];
      for (const item of buttons) item.disabled = true;
      if (!await attempt(() => api(`/chats/${chat.id}/connection`, 'POST', { id: asked.id, answer: value }))) {
        for (const item of buttons) item.disabled = false;
      }
      await done();
    };
    const option = (label, value, advised) => h('button', {
      type: 'button', class: `projects-ask-option ${advised ? 'is-advised' : ''}`, onclick: answer(value),
    }, h('span', {}, label));
    const values = Object.entries(asked.arguments);
    const node = h('section', { class: 'projects-ask', 'aria-label': 'Question about a connection' },
      h('div', { class: 'projects-ask-text' }, asked.reads
        ? chat.after_home ? `May this thread ask something of ${asked.server}?` : `May this thread send a web address to ${asked.server}?` : `May this thread change something in ${asked.server}?`),
      h('div', { class: 'projects-ask-what', tabIndex: 0 }, h('strong', {}, capital(asked.tool)),
        values.length > 0 && h('dl', {}, values.flatMap(([name, value]) => [h('dt', {}, name), h('dd', {}, shown(value))]))),
      chat.after_home && h('div', { class: 'projects-command-risk' }, 'This thread used your home network and keys. Look at what it sends.'),
      option('Allow once', 'once', true),
      !chat.after_home && option(`Always allow "${capital(asked.tool)}" in this project`, 'always'),
      option('Do not allow', 'no'));
    return node;
  }

  // The part "Connections" of the project settings, only there when something is always allowed.
  function settings(section, projectId) {
    const show = ({ always }) => {
      section.hidden = !always.length;
      section.replaceChildren(h('h2', {}, 'Connections'), h('div', { class: 'projects-rules' }, h('strong', {}, 'Always allowed'),
        h('div', { class: 'projects-muted' }, 'Threads do this without a question. Every other change asks you first.'),
        h('ul', {}, always.map(({ server, tool, name, what: action }) => h('li', {}, `${capital(action)} in ${name}`, h('button', {
          type: 'button', class: 'projects-icon-btn', title: 'Remove', 'aria-label': `Remove ${action} in ${name}`,
          onclick: () => attempt(async () => show(await api(`/projects/${projectId}/connections?${new URLSearchParams({ server, tool })}`, 'DELETE'))),
        }, '✕'))))));
    };
    section.hidden = true;
    attempt(async () => show(await api(`/projects/${projectId}/connections`)));
  }

  return { menu, question, settings, what };
}
