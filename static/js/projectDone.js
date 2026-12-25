// static/js/projectDone.js
//
// When a thread is done, in the Projects view: the list with the proof of each point, what the checker said, and the
// choice of the checker in the project settings. The rules themselves are in src/project_threads/done_check.py.

const OFF = 'off';

export const countText = done => (done && !done.finishing ? `${done.proven} of ${done.points.length} proven` : '');

// Rounds that all went back, one after the other, are one line once the thread got stuck.
export function roundLines({ rounds, by, stuck, wrong, points }, worker) {
  const lines = rounds.map((round, index) => {
    if (round.wrong.length) return { state: 'back', text: `Round ${index + 1}: sent back to ${worker}`, notes: round.wrong };
    const minutes = index && Math.max(1, Math.round((round.began - rounds[index - 1].at) / 60));
    return { state: 'done', text: `Round ${index + 1}: everything is right`, small: index ? `Repaired by ${worker} in ${minutes} min, without you.` : '' };
  });
  if (!stuck) return lines;
  const count = rounds.length;
  const back = count > 0 && {
    state: 'back', text: `${count > 1 ? `Rounds 1 to ${count}` : 'Round 1'}: sent back to ${worker}`,
    folded: `What ${by} said`, notes: [...new Set(rounds.flatMap(round => round.wrong))],
  };
  const open = points.some(point => point.how !== 'read' && !point.ok && !point.refused);
  return [back, { state: 'failed', text: open || !count ? 'Still not proven' : `Still not right after ${count} ${count > 1 ? 'rounds' : 'round'}`, notes: wrong }].filter(Boolean);
}

export function pointText({ how, ok, why, refused }, { by, checked, finishing, alone }, worker, busy) {
  if (refused) return `Not right yet, says ${by}.`;
  if (how === 'read') return ok ? `Read by ${by} in the changes.` : finishing || alone ? 'Not read by anyone else.' : checked ? '' : `${by} reads this at the end.`;
  if (ok) return how === 'kept' ? 'The tests that were there pass now.' : 'Test fails on the old code, passes now.';
  if (!why) return 'Not run yet.';
  const reason = why.split('. ')[0].replace('your work', 'the work').replace('your code', 'the code of now');
  return `Not proven: ${reason}.${busy ? ` ${worker} goes on by itself.` : ''}`;
}

export function doneParts({ h, icon, button, api, attempt, effort, answer }) {
  const mark = state => h('span', { class: `projects-done-mark is-${state}`, 'aria-hidden': 'true' },
    icon({ done: 'check', failed: 'cross', back: 'sentBack', open: 'open' }[state], 20));

  function proof(chat, number, label) {
    const box = h('div', { class: 'projects-done-proof', hidden: true });
    const link = h('button', {
      type: 'button', class: 'projects-done-link', 'aria-expanded': 'false', onclick: () => attempt(async () => {
        if (box.hidden) {
          const { command, output, before } = await api(`/chats/${chat.id}/proof/${number}`);
          box.replaceChildren(h('code', {}, command), h('small', {}, 'On the code of now'), h('pre', {}, output),
            before && h('small', {}, 'On the code from before the work'), before && h('pre', {}, before));
        }
        box.hidden = !box.hidden;
        link.setAttribute('aria-expanded', String(!box.hidden));
      }),
    }, label);
    return [link, box];
  }

  function pointRow(chat, point, number, worker, busy) {
    const state = point.ok ? 'done' : point.why || point.refused ? 'failed' : 'open';
    const [link, box] = point.why ? proof(chat, number, point.how === 'kept' ? 'Output' : 'Test') : [];
    return h('li', {}, mark(state), h('div', {}, h('span', {}, point.text),
      h('small', {}, pointText(point, chat.done_check, worker, busy), link && ' ', link), box));
  }

  function roundRow({ state, text, small, notes = [], folded }) {
    const list = notes.map(note => h('p', {}, note));
    return h('li', {}, mark(state), h('div', {}, h('span', {}, text), small && h('small', {}, small),
      folded ? h('details', {}, h('summary', {}, folded), list) : list));
  }

  // On a phone the list is closed at first, because the chat needs the room.
  function panel(chat, worker, { busy, readOnly, open, onToggle }) {
    const done = chat.done_check;
    if (!done) return null;
    const { question } = chat;
    const lines = roundLines(done, worker);
    if (done.accepted) lines.push({ state: 'open', text: 'You took it as it is', notes: done.wrong });
    if (done.alone && done.checked) lines.push({ state: 'open', text: 'Only the tests looked at this', small: `${worker} wrote the list itself. Nobody compared the result with your task.` });
    if (done.finishing) lines.push({ state: 'open', text: `${done.by} ${busy ? 'finishes' : 'finished'} it itself`, small: 'Nobody else checked that part.' });
    const buttons = !readOnly && done.stuck && question?.check && h('div', { class: 'projects-pull-actions' }, question.options.map((option, index) =>
      button(option.label, () => answer(chat.id, question.message_id, index), { kind: option.recommended ? 'is-main' : '', title: option.detail })));
    const sections = [
      h('section', {}, h('small', {}, `Written by ${done.by} before the work began.`),
        h('ul', {}, done.points.map((point, index) => pointRow(chat, point, index + 1, worker, busy)))),
      lines.length > 0 && h('section', {}, h('h3', {}, done.alone ? (done.checked ? 'Checked by nobody' : 'Proof') : `Checked by ${done.by}`), h('ul', {}, lines.map(roundRow)), buttons),
    ];
    return h('details', { class: 'projects-done', open: open || Boolean(buttons) },
      h('summary', { onclick: event => onToggle(!event.currentTarget.parentElement.open) }, h('strong', {}, 'Done when'), h('span', { class: 'projects-muted' }, countText(done))),
      ...(buttons ? sections.reverse() : sections));
  }

  function settings(section, project, { name: found, model: finder }, modelSelect, readModel, save) {
    const select = modelSelect(project.checker_endpoint_id, project.checker_model === OFF ? '' : project.checker_model,
      found ? `${found} (subscription)` : 'Claude (no subscription is connected)', { 'aria-label': 'Checked by' });
    const off = JSON.stringify(['', OFF]);
    select.append(h('option', { value: off, selected: project.checker_model === OFF }, 'Nobody'));
    const note = h('small', { role: 'status' });
    const look = () => {
      const isOff = select.value === off;
      note.textContent = isOff ? 'Then only tests decide. The thread writes the list itself and proves each point. Nobody compares the result with your task.'
        : !select.value && !found ? 'Now only tests decide. For someone who also reads the result, connect your Claude subscription in the settings of Odysseus, under the models.'
          : `${select.value ? 'This model' : found} reads the task, the changes and the test results. When it is not available, the thread waits and says so.`;
    };
    select.addEventListener('change', () => attempt(async () => {
      look();
      const [checker_endpoint_id, checker_model] = readModel(select);
      await save({ checker_endpoint_id, checker_model });
    }));
    look();
    // Without a choice a local checker answers at once, as before.
    const { row } = effort.beside(select, project.checker_thinking, {
      label: 'Effort of the checker', changed: checker_thinking => attempt(() => save({ checker_thinking })),
      modelOf: () => (select.value ? readModel(select) : [finder?.endpoint_id, finder?.model]),
      unset: levels => (levels.levels.includes('off') ? 'off' : levels.default),
    });
    section.replaceChildren(h('h2', {}, 'Finished work'),
      h('div', { class: 'projects-field' }, 'A thread is only done when every point is proven.'),
      h('div', { class: 'projects-field' }, 'Checked by', row), note);
  }

  return { panel, settings };
}
