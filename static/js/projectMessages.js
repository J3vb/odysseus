// static/js/projectMessages.js
//
// Messages between projects in the Projects view: the question before one is
// sent, how it looks in both chats, and the switch in the settings. The rules
// themselves are in src/project_threads/project_messages.py.

const DOUBLE_CLICK_MS = 700;

export function messageParts({ h, api, attempt }) {
  // The question. The answer goes to the chat, which then goes on where it stopped.
  function question(chat, done) {
    const { outgoing: asked } = chat;
    const opened = performance.now();
    const answer = value => async () => {
      // The second half of a double click belongs to the question before this one.
      if (performance.now() - opened < DOUBLE_CLICK_MS) return;
      const buttons = [...node.querySelectorAll('.projects-ask-option')];
      for (const item of buttons) item.disabled = true;
      if (!await attempt(() => api(`/chats/${chat.id}/outgoing`, 'POST', { id: asked.id, answer: value }))) {
        for (const item of buttons) item.disabled = false;
      }
      await done();
    };
    const option = (label, value, advised) => h('button', {
      type: 'button', class: `projects-ask-option ${advised ? 'is-advised' : ''}`, onclick: answer(value),
    }, h('span', {}, label));
    const node = h('section', { class: 'projects-ask', 'aria-label': 'Question about a message' },
      h('div', { class: 'projects-ask-text' }, `Send this to the project ${asked.project}?`),
      h('div', { class: 'projects-ask-what projects-plain', tabIndex: 0 }, asked.text),
      option('Send once', 'once', true),
      option(`Always allow messages to ${asked.project}`, 'always'),
      option('Do not send', 'no'));
    return node;
  }

  const from = ({ from: source, project, answer }) => (source !== 'project' ? '' : project.is_dashboard ? 'From the dashboard'
    : `${answer ? 'Answer from' : 'From'} the project ${project.name}`);

  // What stands in the chat that sent it.
  function sent(message, call) {
    let text = '';
    try {
      text = JSON.parse(call.function.arguments).message;
    } catch {
      return null; // without its text there is nothing to show
    }
    return h('details', { class: 'projects-from' }, h('summary', {}, `Sent to the project ${message.meta.sent_to}`),
      h('div', { class: 'projects-plain' }, text));
  }

  // The part "Other projects" of the project settings.
  function settings(section, projectId) {
    const path = `/projects/${projectId}/messages`;
    const show = ({ on, always }) => {
      const input = h('input', {
        type: 'checkbox', role: 'switch', class: 'projects-switch', checked: on,
        onchange: async () => {
          input.disabled = true;
          if (!await attempt(async () => show(await api(path, 'PUT', { on: input.checked })))) {
            input.checked = !input.checked;
            input.disabled = false;
          }
        },
      });
      section.replaceChildren(h('h2', {}, 'Other projects'),
        h('label', { class: 'projects-choice' }, h('span', {}, h('strong', {}, 'Let this project and other projects message each other'),
          h('div', { class: 'projects-muted' }, 'The main chat shows you a message before it goes. The answer comes back by itself.')), input),
        ...(always.length ? [h('div', { class: 'projects-rules' }, h('strong', {}, 'Always allowed'),
          h('div', { class: 'projects-muted' }, 'Messages to these projects go without a question.'),
          h('ul', {}, always.map(({ id, name }) => h('li', {}, name, h('button', {
            type: 'button', class: 'projects-icon-btn', title: 'Remove', 'aria-label': `Remove ${name}`,
            onclick: () => attempt(async () => show(await api(`${path}/${id}`, 'DELETE'))),
          }, '✕')))))] : []));
      return true;
    };
    attempt(async () => show(await api(path)));
  }

  return { question, from, sent, settings };
}
