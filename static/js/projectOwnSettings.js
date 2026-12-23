// static/js/projectOwnSettings.js
//
// Settings and scheduled tasks that a chat of a project changed because the
// user asked for it: what changed, a way back, and the question before a change
// that lets the project do more. The rules themselves are in
// src/project_threads/own_settings.py.

const DOUBLE_CLICK_MS = 700;
export const CHANGES = ['change_setting', 'schedule_task', 'cancel_schedule'];

export function ownSettingParts({ h, icon, button, api, attempt, openSchedules }) {
  // The question. The answer goes to the chat, which then goes on where it stopped.
  function question(chat, done) {
    const { setting: asked } = chat;
    const opened = performance.now();
    const answer = value => async () => {
      // The second half of a double click belongs to the question before this one.
      if (performance.now() - opened < DOUBLE_CLICK_MS) return;
      const buttons = [...node.querySelectorAll('.projects-ask-option')];
      for (const item of buttons) item.disabled = true;
      if (!await attempt(() => api(`/chats/${chat.id}/setting`, 'POST', { id: asked.id, answer: value }))) {
        for (const item of buttons) item.disabled = false;
      }
      await done();
    };
    const option = (label, value) => h('button', { type: 'button', class: 'projects-ask-option', onclick: answer(value) }, h('span', {}, label));
    const node = h('section', { class: 'projects-ask', 'aria-label': 'Question about a setting' },
      h('div', { class: 'projects-ask-text' }, asked.title),
      h('div', { class: 'projects-ask-what projects-plain', tabIndex: 0 }, asked.text),
      option(asked.yes, 'yes'),
      option(asked.no, 'no'));
    return node;
  }

  function row(message, chatId, done) {
    const { label, text, undone, undo } = message.meta.changed;
    const back = button('Undo', async () => {
      back.disabled = true;
      const changed = await attempt(() => api(`/chats/${chatId}/messages/${message.id}/undo`, 'POST'));
      back.disabled = false;
      if (!changed) return;
      Object.assign(message, changed);
      await done();
    });
    back.setAttribute('aria-label', `Undo: ${label}`);
    return h('div', { class: `projects-changed-row ${undone ? 'is-undone' : 'is-done'}` },
      h('span', { class: 'projects-steps-mark', role: 'img', 'aria-label': undone ? 'undone' : 'changed' }, icon(undone ? 'open' : 'check', 18)),
      h('div', {}, h('strong', {}, label), h('small', {}, undone ? 'Undone. It is as it was before.' : text)),
      !undone && h('span', { class: 'projects-changed-buttons' },
        undo.kind === 'schedule' && undo.id > 0 && button('Open', openSchedules), back));
  }

  // Changes that follow each other stand in one box.
  const box = (messages, chatId, done) => h('div', { class: 'projects-changed' }, messages.map(message => row(message, chatId, done)));

  return { question, box };
}
