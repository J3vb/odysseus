// The card in a project chat for what was added to the second brain, with Undo and Open.

const UNDONE_KEY = 'odysseus-second-brain-undone';
const MOST = 200;

function undone() {
  try {
    return JSON.parse(localStorage.getItem(UNDONE_KEY)) || [];
  } catch {
    return [];
  }
}

// Two parts on one page are one row, because they can only be undone together.
function rows(saved) {
  const pages = new Map();
  for (const item of saved) {
    const row = pages.get(item.page);
    if (row) Object.assign(row, { after: item.after, parts: [...new Set([...row.parts, item.part])] });
    else pages.set(item.page, { page: item.page, before: item.before, after: item.after, parts: [item.part] });
  }
  return [...pages.values()];
}

export function brainParts({ h, button, attempt }) {
  const name = row => `${row.page}/${row.after}`;

  async function undo(row, draw) {
    await attempt(async () => {
      const response = await fetch(`${window.location.origin}/api/second-brain/undo`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ page: row.page, before: row.before, after: row.after }),
      });
      if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        throw new Error(typeof detail === 'string' ? detail : `The server answered with ${response.status}`);
      }
      localStorage.setItem(UNDONE_KEY, JSON.stringify([...undone(), name(row)].slice(-MOST)));
      draw();
    });
  }

  function card(saved) {
    const box = h('div', { class: 'projects-changed is-brain' });
    const draw = () => box.replaceChildren(...rows(saved).map(row => {
      const gone = undone().includes(name(row));
      return h('div', { class: `projects-changed-row ${gone ? 'is-undone' : ''}` },
        h('div', {}, h('strong', {}, gone ? 'Taken out of Second brain' : 'Added to Second brain'), h('small', {}, `${row.page} › ${row.parts.join(', ')}`)),
        !gone && h('div', { class: 'projects-changed-buttons' }, button('Undo', () => undo(row, draw)),
          button('Open', () => document.dispatchEvent(new CustomEvent('open-brain-page', { detail: row.page })))));
    }));
    draw();
    return box;
  }

  return { card };
}
