// How much of the Claude subscription is left, at the bottom of the column of the dashboard.

import settingsModule from './settings.js?v=20260912writingstyle3';
import { buildUsageViewModel } from './chatgptSubscriptionUsage.js';
import { h, button } from './projects.js';
import { call } from './dashboardModules.js';

const ALMOST_EMPTY = 10;
const DAY_MS = 86_400_000;

// Every look starts Claude Code for a moment, so not too often.
export const CLAUDE_SOURCE = { id: 'claude', load: () => call('/claude-subscription/usage?recent=true'), every: 5 * 60_000 };

export function fullAgain(resetsAt, now = new Date()) {
  if (!resetsAt) return '';
  const at = new Date(resetsAt * 1000);
  if (at <= now) return 'full again now';
  if (at.toDateString() === now.toDateString()) return `full again at ${at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}`;
  if (at - now < 6 * DAY_MS) return `full again on ${at.toLocaleDateString('en-GB', { weekday: 'long' })}`;
  return `full again on ${at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' })}`;
}

/** What to show, or null when there is no Claude subscription or nothing is known about it. */
export function readClaude(found, now = new Date()) {
  if (!found?.connected) return null;
  if (found.reason === 'reauth') return { isSignedOut: true };
  const windows = buildUsageViewModel(found).limits.flatMap(limit => limit.windows).filter(({ remainingPercent }) => remainingPercent !== null);
  if (!windows.length) return null;
  return {
    left: windows.map(({ name, remainingPercent, resetsAt }) => ({
      name: name.replace(/^Week/, 'This week'), percent: Math.floor(remainingPercent), when: remainingPercent < 100 ? fullAgain(resetsAt, now) : '',
    })),
  };
}

function reading({ name, percent, when }) {
  const bar = h('span', { class: `dash-meter ${percent < ALMOST_EMPTY ? 'is-full' : ''}` }, h('span', {}));
  bar.firstChild.style.width = `${percent}%`;
  return h('div', { class: 'dash-reading' }, h('dt', {}, name),
    h('dd', {}, h('strong', {}, `${percent}% left`), when && h('span', { class: 'dash-muted' }, when), bar));
}

export function claudeParts({ isSignedOut, left }) {
  return [h('h2', {}, 'Claude subscription'), isSignedOut
    ? h('div', { class: 'dash-notice' }, h('p', {}, 'Claude is signed out.'), button('Sign in again', () => settingsModule.open('added-models')))
    : h('dl', { class: 'dash-readings' }, left.map(reading))];
}
