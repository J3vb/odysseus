// static/js/projectTime.js
//
// Where the time of a thread went, in the Projects view. What is measured, and what a full re-read is, stands in
// src/project_threads/timing.py.

const PARTS = [
  ['wait', 'Waiting', 'For the model server or for another chat'],
  ['read', 'Reading', 'The model reads the chat'],
  ['think', 'Thinking', 'The model thinks'],
  ['write', 'Writing', 'Texts, code and calls of tools'],
  ['tools', 'Tools', 'Files, commands and web pages'],
  ['check', 'Checker', 'The list "Done when" and the check of the work'],
  ['recap', 'Recaps', 'A short text in the place of older steps'],
];
const WHY = {
  trimmed: 'older steps were removed',
  lost: 'the model server did not have the chat any more',
};
const REFRESH_MS = 10_000;
const TOOLS_SHOWN = 5;

export function timeText(seconds) {
  if (seconds > 0 && seconds < 1) return 'under 1 s';
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole} s`;
  if (whole < 3600) return `${Math.floor(whole / 60)} min${whole % 60 && whole < 600 ? ` ${whole % 60} s` : ''}`;
  const minutes = Math.round(whole / 60);
  return `${Math.floor(minutes / 60)} h${minutes % 60 ? ` ${minutes % 60} min` : ''}`;
}

export const countOf = tokens => (tokens < 1000 ? String(tokens) : tokens < 1e6 ? `${Math.round(tokens / 1000)}k` : `${(tokens / 1e6).toFixed(1)}M`);

export const rereadText = count => (count === 1 ? '1 full re-read' : `${count} full re-reads`);

// The parts that took time, with their share of the whole.
export function sharesOf(parts) {
  const total = PARTS.reduce((sum, [key]) => sum + (parts[key] || 0), 0);
  return {
    total,
    shares: PARTS.filter(([key]) => parts[key] > 0).map(([key, name, about]) => ({ key, name, about, seconds: parts[key], percent: 100 * parts[key] / total })),
  };
}

export function factsOf({ steps, tokens, speeds }) {
  const seen = tokens.tokens_read + tokens.reused;
  return [
    `${steps} ${steps === 1 ? 'answer' : 'answers'} of the model`,
    seen > 0 && `Read ${countOf(tokens.tokens_read)} tokens${speeds.read ? ` at ${Math.round(speeds.read)} per second` : ''}. Another ${countOf(tokens.reused)} were still in memory (${Math.round(100 * tokens.reused / seen)}%).`,
    tokens.out > 0 && `Wrote ${countOf(tokens.out)} tokens${speeds.write ? ` at ${Math.round(speeds.write)} per second` : ''}, about ${countOf(tokens.thoughts)} of them thoughts.`,
  ].filter(Boolean);
}

export function timeParts({ h, api, attempt }) {
  let shown = null;

  function draw(data) {
    const { total, shares } = sharesOf(data.parts);
    const percent = share => (share.percent < 1 ? 'under 1%' : `${Math.round(share.percent)}%`);
    const swatch = key => h('i', { class: `projects-time-swatch is-${key}`, 'aria-hidden': 'true' });
    const tools = data.tools.slice(0, TOOLS_SHOWN);
    return [
      h('div', { class: 'projects-time-bar', 'aria-hidden': 'true' }, shares.map(share => {
        const part = h('i', { class: `is-${share.key}`, title: `${share.name}: ${timeText(share.seconds)}, ${percent(share)}` });
        part.style.flexGrow = share.percent;
        return part;
      })),
      h('table', { class: 'projects-time-table' }, h('tbody', {}, shares.map(share => h('tr', { title: share.about },
        h('th', { scope: 'row' }, swatch(share.key), share.name), h('td', {}, timeText(share.seconds)), h('td', {}, percent(share)))))),
      h('div', { class: 'projects-time-facts' }, factsOf(data).map(text => h('p', {}, text)),
        h('p', {}, h('strong', {}, rereadText(data.rereads.length)), data.rereads.length ? ': the model read most of the chat again.' : '.'),
        data.rereads.length > 0 && h('ul', {}, data.rereads.map(item => h('li', {},
          `Step ${item.step}: ${countOf(item.tokens)} tokens in ${timeText(item.seconds)}, because ${WHY[item.why]}`))),
        tools.length > 0 && h('p', {}, `Tools: ${tools.map(tool => `${tool.name} ${tool.count}x (${timeText(tool.seconds)})`).join(', ')}`),
        h('p', { class: 'projects-muted' }, 'With the screen of the laptop off, Windows makes the model a lot slower. Only compare times with the screen on.')),
    ];
  }

  async function load(view) {
    if (view.loading || Date.now() - view.at < 1000) return;
    view.loading = true;
    try {
      const data = await api(`/chats/${view.id}/timing`);
      view.at = Date.now();
      const { total } = sharesOf(data.parts);
      view.node.hidden = !total;
      if (!total) return;
      view.short.textContent = `${timeText(total)}, ${rereadText(data.rereads.length)}`;
      view.body.replaceChildren(...draw(data));
    } finally {
      view.loading = false;
    }
  }

  // The same element stays, so it does not close or blink when the head of the thread changes.
  function panel(chat) {
    if (shown?.id !== chat.id) {
      const body = h('section', {});
      const short = h('span', { class: 'projects-muted' });
      const view = { id: chat.id, body, short, at: 0, loading: false };
      view.node = h('details', { class: 'projects-done projects-time', hidden: true, ontoggle: () => { if (view.node.open) attempt(() => load(view)); } },
        h('summary', {}, h('strong', {}, 'Where the time went'), short), body);
      shown = view;
      attempt(() => load(view));
    }
    return shown.node;
  }

  function refresh(chat, isBusy) {
    if (shown?.id !== chat.id) return;
    const ended = shown.busy && !isBusy;
    shown.busy = isBusy;
    if (ended || isBusy && (shown.node.open || shown.node.hidden) && Date.now() - shown.at > REFRESH_MS) attempt(() => load(shown));
  }

  return { panel, refresh };
}
