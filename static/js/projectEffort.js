// How hard a model thinks, chosen next to the model. The levels come from src/model_effort.py.

export const LEVELS = {
  off: ['Off', 'Answers at once'],
  on: ['On', 'Thinks first'],
  minimal: ['Minimal', 'Thinks very briefly'],
  low: ['Low', 'Thinks briefly, fast'],
  medium: ['Medium', 'For most work'],
  high: ['High', 'For harder work'],
  xhigh: ['Extra high', 'For hard work, slower'],
  max: ['Max', 'As deep as it can, slowest'],
  ultra: ['Ultra', 'As deep as it can, slowest'],
};

export const nameOf = level => LEVELS[level]?.[0] || level;

// "on" and a level that this model does not know are what the model does by itself.
export const levelOf = (known, value) => (known.levels.includes(value) ? value : known.default);

export const detailOf = (known, level, usual = 'Default of this model') => [LEVELS[level]?.[1], level === known.default && usual].filter(Boolean).join('. ');

export function effortParts({ h, icon, popMenu, find }) {
  const known = (endpointId, model) => find(endpointId, model)?.effort || null;

  // inherited is the level of the project, for a thread that can follow it.
  function button(levels, value, choose, { inherited = '', label = 'Effort', disabled = false } = {}) {
    const follows = Boolean(inherited) && !value;
    const now = follows ? inherited : levelOf(levels, value);
    const row = (text, detail, chosen, pick) => [
      h('span', { class: `projects-mode-option${chosen ? ' is-chosen' : ''}` },
        h('span', {}, text, detail && h('small', {}, detail)), chosen && icon('check', 14)), pick];
    return h('button', {
      type: 'button', class: 'projects-field-input projects-effort', disabled, 'aria-haspopup': 'menu', 'aria-label': `${label}: ${nameOf(now)}`,
      onclick: event => popMenu(event, [
        inherited && row('From the project', `Now ${nameOf(inherited)}`, follows, () => choose('')),
        ...levels.levels.map(level => row(nameOf(level), detailOf(levels, level), !follows && level === now, () => choose(level))),
      ]),
    }, h('span', { class: 'projects-effort-word' }, 'Effort'), h('span', {}, nameOf(now)), icon('down', 14));
  }

  // Next to the list with models in the settings. It follows the model that is chosen there.
  function beside(select, value, { label, modelOf, changed = () => {}, unset = levels => levels.default }) {
    const place = h('span', { class: 'projects-effort-place' });
    const row = h('div', { class: 'projects-model-row' }, select, place);
    const draw = () => {
      const levels = known(...modelOf());
      place.replaceChildren(...(levels ? [button(levels, value || unset(levels), level => {
        value = level;
        draw();
        place.querySelector('button').focus();
        changed(level);
      }, { label })] : []));
      place.hidden = !levels;
    };
    select.addEventListener('change', draw);
    draw();
    return { row, value: () => value };
  }

  return { known, button, beside };
}
