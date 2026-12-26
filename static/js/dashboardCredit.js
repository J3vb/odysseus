// The Anthropic API credit, under the Claude subscription on the dashboard. An estimate, never a balance.

import { h } from './projects.js';
import { call } from './dashboardModules.js';
import { CREDIT_SETTINGS_PATH, creditBody, creditLeftPercent, creditViewModel, money } from './claudeCredit.js';

// Anthropic refreshes its cost data every few hours, so a slow poll is enough.
export const CREDIT_SOURCE = { id: 'credit', load: () => call('/claude-credit'), every: 60_000 };

/** What to show, or null when nothing loaded yet or the visitor is not an admin. */
export function readCredit(found, now = new Date()) {
  if (!found || found.hidden || typeof found !== 'object') return null;
  return creditViewModel(found, now);
}

/** The credit as a bar, in the same style as the bars of the Claude subscription above it. */
export function creditParts(vm) {
  const left = creditLeftPercent(vm);
  if (vm.status !== 'ok' || left === null) {
    const parts = [h('h2', {}, 'API credit'), h('p', {}, creditBody(vm))];
    // No key yet: the dashboard has no settings button, so say where the setting lives.
    if (vm.status === 'no_key') parts.push(h('p', { class: 'dash-muted' }, `Add it in ${CREDIT_SETTINGS_PATH}.`));
    return parts;
  }
  const bar = h('span', { class: `dash-meter ${left <= 10 ? 'is-full' : ''}` }, h('span', {}));
  bar.firstChild.style.width = `${left}%`;
  const said = [`estimate`, `${money(vm.used)} used of ${money(vm.monthly)}`];
  if (vm.expires) said.push(`expires ${vm.expires}`);
  if (vm.daysLabel) said.push(vm.daysLabel);
  return [h('h2', {}, 'API credit'),
    h('div', { class: 'dash-reading' }, h('dt', {}, 'This month'),
      h('dd', {}, h('strong', {}, `~${money(vm.remaining)} left`), h('span', { class: 'dash-muted' }, said.join(' · ')), bar))];
}