// static/js/projects.js
//
// Projects view next to the sidebar: the main chat of a project on the left,
// its threads, files, log and settings on the right. The chat on the dashboard
// is the main chat of a hidden project and runs here too, see openHome. Talks
// only to /api/project-threads (routes/project_thread_routes.py).

import uiModule from './ui.js?v=20260916largetoolscroll1';
import markdownModule from './markdown.js';
import settingsModule from './settings.js?v=20260912writingstyle3';
import { commandParts } from './projectCommands.js';
import { countText, doneParts } from './projectDone.js';
import { timeParts } from './projectTime.js';
import { effortParts, levelOf } from './projectEffort.js';
import { connectionParts } from './projectConnections.js';
import { messageParts } from './projectMessages.js';
import { initProjectMove } from './projectMove.js';
import { CHANGES, ownSettingParts } from './projectOwnSettings.js';
import { bindMenuDismiss } from './escMenuStack.js';
import { ProjectVoice } from './projectVoice.js';
import { dashboardParts } from './dashboardChat.js';
import { brainParts } from './projectBrain.js';
import { fileParts } from './projectFiles.js';
import { scheduleParts } from './projectSchedules.js';

const API = `${window.location.origin}/api/project-threads`;
const LAST_PROJECT_KEY = 'odysseus-last-project';
const NAV_FOLDED_KEY = 'odysseus-projects-folded';
const ARCHIVE_OPEN_KEY = 'odysseus-projects-archive-open';
const GROUPS_FOLDED_KEY = 'odysseus-projects-groups-folded';
const SPLIT_KEY = 'odysseus-projects-split';
const READ_KEY = 'odysseus-projects-read';
const NAV_LIMIT = 5;
const SPLIT_DEFAULT = 0.55;
const MIN_SIDE = 280;
const AT_END = 60;
const MAX_TEXT_FILE = 60_000;
const MAX_PICTURES = 4;
const PICTURE_SIDE = 1920;
const PICTURE_BYTES = 3_000_000;
const STATUS_LABELS = {
  idle: 'ready for your message', queued: 'waiting for a free place', running: 'working', done: 'done',
  stopped: 'stopped', error: 'stopped with an error', merged: 'merged', asking: 'has a question for you', waiting: 'waits for you',
};
const LOG_LABELS = {
  message: 'Message', recap: 'Summary', model: 'Model', tool: 'Tool', copy: 'Copy made', commit: 'Saved', merge: 'Merge',
  done: 'Done', asking: 'Question', idle: 'Answered', stopped: 'Stopped', error: 'Error', moved: 'Moved from your chats', 'pull request': 'Pull request', github: 'GitHub',
  command: 'Command', connection: 'Connection', waiting: 'Waits for you', schedule: 'Scheduled', archive: 'Archive', project: 'Other project',
  'second brain': 'Second brain',
};
const TABS = [['threads', 'Threads'], ['files', 'Files'], ['schedules', 'Scheduled'], ['memory', 'Memory'], ['log', 'Log'], ['settings', 'Settings']];
// What the state of a pull request means: in a sentence (now), in a few words (words), why it waits for the user, and the button
// that tries again, with a short form for the list.
const PULLS = {
  testing: { dot: 'running', now: 'Tests are running on GitHub', words: 'tests are running on GitHub' },
  landing: { dot: 'done', now: 'Tests are green. Merges by itself.', words: 'merges by itself' },
  green: { dot: 'done', now: 'Tests are green', words: 'ready to merge', why: 'tests are green, ready to merge' },
  held: { dot: 'done', now: 'Look at this before it merges', words: 'ready to merge', why: 'look before it merges' },
  failed: { dot: 'error', now: 'The tests stay red', words: 'tests stay red', why: 'its tests stay red', retry: 'Let the thread try again', short: 'Try again' },
  conflict: { dot: 'error', now: 'In conflict with newer code', words: 'conflict', why: 'it conflicts with newer code', retry: 'Let the thread solve it', short: 'Solve' },
  blocked: { dot: 'error', now: 'Could not be sent to GitHub', words: 'not sent to GitHub', why: 'its work could not be sent to GitHub', retry: 'Send it again', short: 'Send again' },
  // Not sent, because the thread used the home network and the keys of the user. See src/project_threads/pulls.py.
  home: { dot: 'done', now: 'Waits for you before it goes to GitHub', words: 'waits for you before GitHub', why: 'look before it goes to GitHub', retry: 'Send to GitHub' },
  red: { dot: 'running', now: 'The thread is repairing the tests', words: 'repairing the tests' },
  closed: { dot: 'stopped', now: 'Pull request closed. The work is kept.', words: 'pull request closed', why: 'its pull request was closed', retry: 'Open a new pull request' },
  merged: { dot: 'merged', now: 'Merged', words: 'merged' },
};
const pullWords = pull => PULLS[pull?.problem === 'home' ? 'home' : pull?.state];
const STEP_MARKS = { done: ['check', 'done'], doing: ['busy', 'working on it'], todo: ['open', 'not done'], failed: ['cross', 'failed'] };
const ACTIONS = {
  prove_point: [number => `Proved point ${number}`, count => `Proved ${count} points`],
  list_files: [name => (name ? `Looked in ${name}` : 'Looked at the files'), count => `Looked in ${count} folders`],
  read_file: [name => `Read ${name}`, count => `Read ${count} files`],
  search_files: [text => `Searched the code for "${text}"`, count => `Searched the code for ${count} words`],
  write_file: [name => `Wrote ${name}`, count => `Wrote ${count} files`],
  edit_file: [name => `Changed ${name}`, count => `Changed ${count} files`],
  delete_file: [name => `Deleted ${name}`, count => `Deleted ${count} files`],
  web_search: [text => `Searched the web for "${text}"`, count => `Searched the web for ${count} questions`],
  read_page: [url => `Read ${siteName(url)}`, count => `Read ${count} web pages`],
  read_project_file: [name => `Read ${name}`, count => `Read ${count} project files`],
  search_project_files: [text => `Searched the project files for "${text}"`, count => `Searched the project files for ${count} words`],
  save_picture: [name => `Put ${name} in the code`, count => `Put ${count} pictures in the code`],
  look_at_picture: [name => `Looked at ${name}`, count => `Looked at ${count} pictures`],
  copy_project_file: [name => `Copied ${name} into the code`, count => `Copied ${count} files into the code`],
  list_threads: [() => 'Looked at the threads', () => 'Looked at the threads'],
  read_skill: [name => `Read the skill ${name}`, count => `Read ${count} skills`],
  stop_thread: [() => 'Stopped a thread', count => `Stopped ${count} threads`],
  message_thread: [() => 'Sent a message to a thread', count => `Sent ${count} messages to threads`],
  read_thread: [() => 'Read the work of a thread', count => `Read the work of ${count} threads`],
  list_projects: [() => 'Looked at your projects', () => 'Looked at your projects'],
  list_problems: [() => 'Looked at what went wrong', () => 'Looked at what went wrong'],
  read_project: [name => `Looked at the project ${name}`, count => `Looked at ${count} projects`],
  search_brain: [text => `Looked in Second brain for "${text}"`, count => `Looked in Second brain for ${count} things`],
  read_brain: [name => `Read ${name} in Second brain`, count => `Read ${count} pages in Second brain`],
  search_chat: [text => `Looked for "${text}" in this chat`, count => `Looked for ${count} things in this chat`],
};
// These show something in the chat themselves, so they need no line in the list.
const OWN_PLACE = ['start_thread', 'suggest_threads', 'update_overview', 'show_file', 'update_steps', 'ask_user', 'remember', 'save_brain', 'message_thread', 'message_project', 'read_settings', 'answer_question', 'propose_project', 'check_page', ...CHANGES];
const FROM = { main: 'From the main chat', schedule: 'Scheduled', problem: 'From the tab Problems' };
const sentBy = meta => FROM[meta.from] || projectMessages.from(meta);
const CHECK_MARKS = { ok: ['✓', 'is-green'], skip: ['✓', 'is-green'], red: ['✕', 'is-red'], wait: ['·', 'is-wait'] };
const IDLE = 'Idle';
const FINISHED = 'Finished';
const GROUPS = [
  ['Needs you', chat => isAsking(chat) || isWaiting(chat) || isReady(chat) || chat.status === 'error'],
  ['Working', chat => isAtWork(chat)],
  [IDLE, chat => chat.status !== 'merged'],
  [FINISHED, () => true],
];
// What an open thread can show in the place of its chat.
const VIEWS = { chat: 'Chat', done: 'Done when', changes: 'Changes', tests: 'Tests', time: 'Time' };
const IMAGE_TYPES = {
  svg: 'image/svg+xml', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp',
};
// A small preview of a page stands still. An opened page comes from its own address, see show_page in the routes.
const PAGE_RULES = "default-src 'none'; img-src data:; style-src 'unsafe-inline'";
const ICONS = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  back: '<path d="m15 6-6 6 6 6"/>',
  send: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  start: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  voice: '<path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/>',
  play: '<path d="M8 5l11 7-11 7z"/>',
  laptop: '<rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M2 19h20"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4M5 5l3 3M16 16l3 3M19 5l-3 3M8 16l-3 3"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  pencil: '<path d="M4 20h4L19 9l-4-4L4 16zM13 7l4 4"/>',
  check: '<circle cx="12" cy="12" r="11" fill="currentColor" stroke="none"/><path class="projects-tick" d="m7 12.5 3.5 3.5L17 9"/>',
  cross: '<circle cx="12" cy="12" r="11" fill="currentColor" stroke="none"/><path class="projects-tick" d="m8 8 8 8M16 8l-8 8"/>',
  open: '<circle cx="12" cy="12" r="9.5"/>',
  sentBack: '<circle cx="12" cy="12" r="11" fill="currentColor" stroke="none"/><path class="projects-tick" d="M9.5 7 6 10.5 9.5 14M6.5 10.5h8a3 3 0 0 1 0 6H12"/>',
  busy: '<circle cx="12" cy="12" r="9.5" stroke-width="3" stroke-dasharray="3 4.46"/>',
  ask: '<circle cx="12" cy="12" r="11" fill="currentColor" stroke="none"/><path class="projects-tick" d="M9 9.3a3 3 0 1 1 4.3 2.7c-.9.5-1.3 1-1.3 2M12 17.2v.1"/>',
  alert: '<circle cx="12" cy="12" r="11" fill="currentColor" stroke="none"/><path class="projects-tick" d="M12 6.5v7M12 17.2v.1"/>',
  turn: '<circle cx="12" cy="12" r="9.5" stroke-width="3" opacity="0.25"/><path d="M12 2.5a9.5 9.5 0 0 1 9.5 9.5" stroke-width="3"/>',
  dots: '<circle cx="12" cy="12" r="9.5" stroke-width="2.6" stroke-dasharray="1 5"/>',
  tick: '<circle cx="12" cy="12" r="9.5"/><path d="m8 12.3 2.8 2.8L16 9.5"/>',
  search: '<circle cx="10.5" cy="10.5" r="7"/><path d="m21 21-5.4-5.4"/>',
  merge: '<circle cx="6" cy="5" r="2.5"/><circle cx="6" cy="19" r="2.5"/><circle cx="18" cy="12" r="2.5"/><path d="M6 7.5v9M8 6c1 4 4 6 7.5 6"/>',
};

let _view = null;
// Whether _view is the dashboard. It has a chat, and none of the other parts.
let _isHome = false;
let _dragging = false;
let _timer = null;
let _tick = 0;
let _models = [];
let _checker = ''; // who checks finished work when a project does not choose
const PLACES = {
  local: { group: 'On your own computer', short: 'local' },
  subscription: { group: 'Cloud, with your subscription', short: 'subscription', note: 'Runs in the cloud. What the chat reads goes there, and it counts for the limits of your subscription.' },
  api: { group: 'Cloud, paid per use', short: 'paid per use', note: 'Runs in the cloud. What the chat reads goes there. You pay for every step, and Odysseus has no spending limit.' },
};
let _projects = [];
let _project = null;
let _chats = [];
let _files = [];
let _documents = [];
let _schedules = [];
const _openFolders = new Set();
let _mainPane = null;
let _voice = null;
let _threadPane = null;
let _tab = 'threads';
let _search = '';
let _listTop = 0; // how far the list of threads was scrolled when another screen took its place
let _settings = 0; // the part of the settings that is open
let _rows = new Map();
let _content = new Map();
let _opening = 0;
let _navAll = false;
let _read = { seen: {}, cleared: {} };
const _drafts = {};
const _draftPictures = {};

// ── Helpers ──

// These cannot be set as a property: `list` and `form` are read-only in every browser.
const ATTRIBUTES = ['role', 'list', 'form'];

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && !ATTRIBUTES.includes(key)) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter(child => child !== null && child !== undefined && child !== false && child !== ''));
  return node;
}

export function icon(name, size = 16) {
  const holder = document.createElement('template');
  holder.innerHTML = `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return holder.content.firstElementChild;
}

// Words between backticks get the letters of code.
export function withCode(text) {
  const pieces = text.split('`');
  return pieces.length % 2 ? pieces.map((piece, index) => (index % 2 ? h('code', {}, piece) : piece)) : text;
}

export function button(label, onclick, options = {}) {
  const { kind = '', symbol = '', ...props } = options;
  return h('button', { type: 'button', class: `projects-btn ${kind}`, onclick, ...props }, symbol && icon(symbol, 14), label);
}

export function iconButton(label, symbol, onclick, props = {}) {
  return h('button', { type: 'button', class: 'projects-icon-btn', title: label, 'aria-label': label, onclick, ...props }, icon(symbol, 18));
}

async function request(path, method = 'GET', body = undefined) {
  const isFile = body instanceof Blob;
  const response = await fetch(API + path, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': isFile ? 'application/octet-stream' : 'application/json' } : {},
    body: body && !isFile ? JSON.stringify(body) : body,
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    const text = Array.isArray(detail) ? detail.map(item => item.msg).join('. ') : detail;
    throw new Error(text || `The server answered with ${response.status}`);
  }
  return response;
}

const api = async (...args) => (await request(...args)).json();

async function attempt(work) {
  try {
    return await work();
  } catch (error) {
    uiModule.showError(error.message);
    return null;
  }
}

const commands = commandParts({ h, icon, button, api, attempt, popMenu, confirmLines, current: () => _project });
const effort = effortParts({ h, icon, popMenu, find: (endpointId, model) => findModel(endpointId, model) });
const doneCheck = doneParts({ h, icon, withCode, api, attempt, effort });
const timeView = timeParts({ h, api, attempt, copy: uiModule.copyToClipboard });
const projectMessages = messageParts({ h, api, attempt });
const ownSettings = ownSettingParts({ h, icon, button, api, attempt, openSchedules: () => show('schedules') });
const brain = brainParts({ h, button, attempt });
const connections = connectionParts({ h, api, attempt, bindMenuDismiss, openSettings: () => settingsModule.open('integrations') });

const home = dashboardParts({
  h, icon, button, api, attempt, markdown, projects: () => activeProjects(), openProject: id => openProjects(id),
});

const part = name => _view?.querySelector(`[data-part="${name}"]`);
const chatById = id => _chats.find(chat => chat.id === id);
const isBusy = chat => chat && (chat.status === 'running' || chat.status === 'queued');
const isAsking = chat => chat?.status === 'asking';
// The thread stopped halfway with a question about a command.
const isWaiting = chat => chat?.status === 'waiting';
const waitsFor = chat => (chat.memory ? 'waits for free memory' : chat.connection ? `wants to use ${chat.connection.server}`
  : chat.outgoing || chat.setting ? 'waits for your answer' : 'wants to run a command');
const isArchived = () => Boolean(_project?.archived_at);
const isOpen = chat => isBusy(chat) || isAsking(chat) || isWaiting(chat);
// A picture that you sent, or that a model looked at itself, is not something that a chat made to show.
const isMade = file => !['sent', 'seen'].includes(file.kind);
const madeFiles = () => _files.filter(isMade);
const threads = () => _chats.filter(chat => chat.kind === 'thread');
const isOnGithub = chat => !isOpen(chat) && ['testing', 'landing'].includes(chat.pull?.state);
const isReady = chat => chat.status === 'done' && chat.has_changes && !['testing', 'landing', 'red', 'closed'].includes(chat.pull?.state);
// Also while GitHub tests it, or between two tries to get the tests green.
const isAtWork = chat => isBusy(chat) || isOnGithub(chat) || (chat.status === 'done' && chat.pull?.state === 'red');
// Stopped by the user or by an error, and nothing goes on without the user.
const hasStopped = chat => chat.status === 'error' || (chat.status === 'stopped' && !isOnGithub(chat));
const isDone = chat => !isReady(chat) && !isAtWork(chat) && (chat.status === 'done' || chat.status === 'idle');
// The code folder that a thread works in. The first one belongs to the project itself.
const codeOf = chat => _project.folders.find(code => code.id === chat?.folder) || _project.folders[0];
const openFolders = () => _project.folders.filter(code => !code.removed);
const needsPull = chat => Boolean(codeOf(chat).github_repo) && !chat.pull && chat.has_changes && !isOpen(chat);

function stored(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    return fallback;
  }
}

// ── What still needs the user ──
// Kept in this browser: the time stamp of the last result of a thread that was opened or cleared.

function loadRead() {
  const known = stored(READ_KEY, {})[_project.id];
  _read = { seen: {}, cleared: {}, ...known };
  if (!known) markSeen(...threads().filter(chat => !isBusy(chat)));
}

function saveRead() {
  const all = stored(READ_KEY, {});
  const keep = marks => Object.fromEntries(Object.entries(marks).filter(([id]) => chatById(id)));
  const existing = Object.entries(all).filter(([id]) => _projects.some(project => project.id === id));
  localStorage.setItem(READ_KEY, JSON.stringify({
    ...Object.fromEntries(existing), [_project.id]: { seen: keep(_read.seen), cleared: keep(_read.cleared) },
  }));
}

function markSeen(...chats) {
  for (const chat of chats) _read.seen[chat.id] = chat.updated_at;
  saveRead();
}

const isSeen = chat => _read.seen[chat.id] === chat.updated_at;
// Before threads could be resolved, clearing was only kept in this browser.
const isResolved = chat => chat.resolved || (isDone(chat) && _read.cleared[chat.id] === chat.updated_at);

function needsUser(chat) {
  if (!chat || isArchived() || isBusy(chat) || isResolved(chat)) return '';
  if (isAsking(chat)) return `question ${chat.question?.message_id}`;
  if (isWaiting(chat)) return waitsFor(chat);
  if (isReady(chat)) return pullWords(chat.pull)?.why || (needsPull(chat) ? 'it has no pull request yet' : 'ready to merge');
  if (isSeen(chat) || isAtWork(chat) || chat.status === 'merged') return '';
  if (chat.pull?.state === 'closed') return PULLS.closed.why;
  if (chat.status === 'error') return 'it stopped with an error';
  return chat.status === 'stopped' ? 'it has stopped' : 'read its answer';
}

export function ago(seconds) {
  const minutes = Math.floor((Date.now() / 1000 - seconds) / 60);
  if (minutes < 1) return 'now';
  if (minutes < 60) return `${minutes}m`;
  return minutes < 1440 ? `${Math.floor(minutes / 60)}h` : `${Math.floor(minutes / 1440)}d`;
}

function changeText(chat) {
  if (!chat.change_count) return '';
  const [files, added, removed] = chat.change_count.split(' ');
  return `${files} ${files === '1' ? 'file' : 'files'}, +${added} -${removed}`;
}

function statusDot(status) {
  return h('span', { class: `projects-dot is-${status}` });
}

// The sign in front of a thread. Its shape says what is going on, so the colour does not have to.
function markKind(chat) {
  if (isResolved(chat) || chat.status === 'merged') return ['tick', 'quiet'];
  if (isAsking(chat)) return ['ask', 'ask'];
  if (isWaiting(chat)) return ['ask', 'wait'];
  if (chat.status === 'error') return ['alert', 'bad'];
  if (chat.status === 'queued') return ['dots', 'busy'];
  if (isAtWork(chat)) return ['turn', 'busy'];
  if (isReady(chat)) return pullWords(chat.pull)?.dot === 'error' ? ['alert', 'bad'] : ['check', 'ready'];
  return ['dots', 'quiet'];
}

const markNode = ([symbol, kind], size) => h('span', { class: `projects-mark is-${kind}${symbol === 'turn' ? ' is-turning' : ''}`, 'aria-hidden': 'true' }, icon(symbol, size));
const stateMark = (chat, size = 16) => markNode(markKind(chat), size);

// The small dot in the search of Odysseus. Blue is only for work that can be merged and for a question.
function dotKind(chat) {
  if (isAsking(chat)) return 'done';
  if (chat.pull && !isOpen(chat) && (isReady(chat) || isAtWork(chat))) return pullWords(chat.pull).dot;
  return isDone(chat) ? 'stopped' : chat.status;
}

// What a thread does or waits for, in a few words.
function stateText(chat) {
  if (chat.pull && !isOpen(chat) && !hasStopped(chat)) return pullWords(chat.pull).words;
  if (chat.memory) return 'waits for memory';
  if (!isReady(chat)) return STATUS_LABELS[chat.status];
  return needsPull(chat) ? 'not on GitHub yet' : 'ready to merge';
}

// The model writes this text. Nothing in it may make the browser fetch an address by itself, because such an address can
// carry a key to someone else without a click. So everything that can load something goes out. A link stays a link.
const LOADS = 'input, video, audio, source, track, picture, embed, object, portal, fencedframe, model, link, meta, base, '
  + 'form, frame, frameset, applet, bgsound, style, script';
const ADDRESSES = new Set(['src', 'srcset', 'poster', 'background', 'ping', 'lowsrc', 'dynsrc', 'data', 'action',
  'formaction', 'manifest', 'icon', 'imagesrcset', 'xlink:href']);
// Styles as markdown.js writes them itself: plain words and numbers. No address fits in these, also not in pieces.
const PLAIN_STYLE = /^(?:\s*[a-z-]+\s*:(?:[\w\s.,%#-]|var\(--[\w-]+\))*(?:;|$))*\s*$/i;
const EMOJI_STYLE = /^--em:url\('\/api\/emoji\/[0-9a-f-]+\.svg'\)$/;
// The drawing that markdown.js makes of an svg. It brings rules of its own that let nothing load.
const OWN_DRAWING = 'iframe.chat-svg-preview[sandbox=""]:not([src])';
const DRAWING_RULES = "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src 'none';";

export function withoutLoading(root) {
  for (const image of root.querySelectorAll('img')) {
    image.replaceWith(h('a', { href: image.getAttribute('src'), target: '_blank', rel: 'noopener noreferrer' },
      image.alt || image.getAttribute('src')));
  }
  for (const node of root.querySelectorAll(LOADS)) node.remove();
  for (const node of root.querySelectorAll('*')) {
    const isDrawing = node.matches(OWN_DRAWING) && (node.getAttribute('srcdoc') || '').split('<body>')[0].includes(DRAWING_RULES);
    if (node.tagName === 'IFRAME' && !isDrawing) {
      node.remove();
      continue;
    }
    for (const { name, value } of [...node.attributes]) {
      const key = name.toLowerCase();
      if (ADDRESSES.has(key) || key.startsWith('on') || (key === 'srcdoc' && !isDrawing) || (key === 'href' && node.tagName !== 'A')
        || (key === 'style' && !PLAIN_STYLE.test(value) && !EMOJI_STYLE.test(value))) node.removeAttribute(name);
    }
  }
  return root;
}

export function markdown(text) {
  const holder = document.createElement('template');
  holder.innerHTML = markdownModule.mdToHtml(text);
  return h('div', { class: 'projects-text' }, withoutLoading(holder.content));
}

// ── Pictures that the user sends ──

// Local models work with small tiles, so a larger picture only costs time. This also makes one of two known formats of it.
async function readPicture(file) {
  const image = await createImageBitmap(file).catch(() => null);
  if (!image) throw new Error(`${file.name} is not a picture that this browser can read.`);
  const scale = Math.min(1, PICTURE_SIDE / Math.max(image.width, image.height));
  const canvas = h('canvas', { width: Math.max(1, Math.round(image.width * scale)), height: Math.max(1, Math.round(image.height * scale)) });
  const paper = canvas.getContext('2d');
  const draw = () => paper.drawImage(image, 0, 0, canvas.width, canvas.height);
  const made = (type, quality) => new Promise(done => canvas.toBlob(done, type, quality));
  draw();
  let blob = await made('image/png');
  if (blob.size > PICTURE_BYTES) {
    paper.fillStyle = '#fff';
    paper.fillRect(0, 0, canvas.width, canvas.height);
    draw();
    blob = await made('image/jpeg', 0.88);
  }
  const url = await new Promise((done, fail) => {
    const reader = new FileReader();
    reader.onload = () => done(reader.result);
    reader.onerror = () => fail(new Error(`Could not read ${file.name}`));
    reader.readAsDataURL(blob);
  });
  return { name: file.name || 'picture', url, data: url.slice(url.indexOf(',') + 1) };
}

class PictureTray {
  constructor(pictures = []) {
    this.pictures = pictures;
    this.node = h('div', { class: 'projects-tray' });
    this.draw();
  }

  async add(files) {
    for (const file of files) {
      if (this.pictures.length >= MAX_PICTURES) throw new Error(`One message can have ${MAX_PICTURES} pictures.`);
      this.pictures.push(await readPicture(file));
      this.draw();
    }
  }

  // Pasting text keeps working: only a paste with nothing but a picture is taken over.
  listen(node, dropped = files => this.add(files)) {
    node.addEventListener('paste', event => {
      const files = [...(event.clipboardData?.files || [])].filter(file => file.type.startsWith('image/'));
      if (!files.length || event.clipboardData.types.includes('text/plain')) return;
      event.preventDefault();
      attempt(() => this.add(files));
    });
    const hasFiles = event => event.dataTransfer.types.includes('Files');
    node.addEventListener('dragover', event => hasFiles(event) && event.preventDefault());
    node.addEventListener('drop', event => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      attempt(() => dropped([...event.dataTransfer.files]));
    });
  }

  draw() {
    this.node.replaceChildren(...this.pictures.map(picture => h('span', { class: 'projects-tray-item' },
      h('img', { src: picture.url, alt: picture.name }),
      h('button', {
        type: 'button', title: 'Remove', 'aria-label': `Remove ${picture.name}`,
        onclick: () => {
          this.pictures.splice(this.pictures.indexOf(picture), 1);
          this.draw();
        },
      }, icon('close', 12)))));
  }

  sent() {
    return this.pictures.map(({ name, data }) => ({ name, data }));
  }

  clear() {
    this.pictures.length = 0;
    this.draw();
  }
}

// ── A chat: used for the main chat and for an open thread ──

class ChatPane {
  constructor(chatId, placeholder) {
    this.chatId = chatId;
    this.between = () => []; // what stands after a message, such as a voice conversation
    this.messages = [];
    this.nodes = new Map();
    this.unfolded = new Set();
    this.view = 'chat'; // or another one of VIEWS, only for a thread
    this.liveText = '';
    this.following = true;
    this.position = 0;
    this.gone = true;
    this.box = h('div', { class: 'projects-messages', 'aria-live': 'polite' });
    this.scroller = h('div', { class: 'projects-scroll', onscroll: () => this.scrolled() }, this.box);
    this.toNewest = button('Newest', () => this.follow(), {
      symbol: 'down', kind: 'projects-newest', title: 'Go to the newest message', hidden: true,
    });
    this.activity = h('div', { class: 'projects-activity' });
    this.question = h('div', { hidden: true });
    this.placeholder = placeholder;
    this.input = h('textarea', {
      class: 'projects-input', rows: 1, value: _drafts[chatId] || '', placeholder, 'aria-label': placeholder,
      oninput: () => {
        _drafts[chatId] = this.input.value;
        this.fitInput();
      },
      onkeydown: event => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          this.send();
        }
      },
    });
    this.tray = new PictureTray(_draftPictures[chatId] ||= []);
    this.picker = h('input', { type: 'file', hidden: true, multiple: true, onchange: () => attempt(() => this.addPicked()) });
    this.sendButton = h('button', { type: 'button', class: 'projects-send', title: 'Send', 'aria-label': 'Send', onclick: () => this.send() }, icon('send'));
    this.stopButton = button('Stop', () => this.stop(), { symbol: 'stop', hidden: true });
    this.plus = _isHome ? iconButton('Add files or photos', 'plus', () => this.picker.click()) : iconButton('Add a file or a connection', 'plus', () => connections.menu(
      this.plus, this.composer, chatId, chatById(chatId).kind === 'thread', () => this.picker.click()), { 'aria-haspopup': 'dialog', 'aria-expanded': 'false' });
    this.archived = h('div', { class: 'projects-ask projects-archived', hidden: true }, h('div', { class: 'projects-ask-text' }, 'This project is archived'),
      h('small', {}, 'You can still read everything. Threads and scheduled tasks do not run.'),
      button('Unarchive', () => archiveProject(_project, false), { kind: 'is-main' }));
    this.other = h('div', { class: 'projects-thread-view', hidden: true });
    this.node = h('div', { class: 'projects-pane' }, this.scroller, this.other,
      this.foot = h('div', { class: 'projects-foot' }, this.toNewest, this.activity, this.question, this.next = h('div', { hidden: true }),
        this.composer = h('div', { class: 'projects-composer' }, this.tray.node,
          this.plus, this.picker, this.input, this.stopButton, this.sendButton),
        this.archived, this.modeLine = h('div', { class: 'projects-mode-line' })));
    this.tray.listen(this.node, files => this.addFiles(files));
    // Text that is still growing, a picture that loads late and a chat that comes back on the screen all change a size.
    const sizes = new ResizeObserver(() => this.keepPlace());
    sizes.observe(this.box);
    sizes.observe(this.scroller);
  }

  // Only the user scrolls up, so that is what stops the following.
  scrolled() {
    const { scrollTop, scrollHeight, clientHeight } = this.scroller;
    if (!clientHeight) return;
    if (scrollHeight - scrollTop - clientHeight < AT_END) this.following = true;
    else if (scrollTop < this.position) this.following = false;
    this.position = scrollTop;
    this.toNewest.hidden = this.following;
  }

  keepPlace() {
    const wasGone = this.gone;
    this.gone = !this.scroller.clientHeight;
    if (this.gone) return;
    if (this.following) this.scroller.scrollTop = this.scroller.scrollHeight;
    else if (wasGone) this.scroller.scrollTop = this.position;
    this.toNewest.hidden = this.following;
  }

  follow() {
    this.following = true;
    this.keepPlace();
  }

  fitInput() {
    this.input.style.height = 'auto';
    this.input.style.height = `${Math.min(this.input.scrollHeight, 180)}px`;
  }

  fill(text) {
    this.input.value = _drafts[this.chatId] = text;
    this.fitInput();
    this.input.focus();
  }

  addPicked() {
    const files = [...this.picker.files];
    this.picker.value = '';
    return this.addFiles(files);
  }

  async addFiles(files) {
    const isPicture = file => file.type.startsWith('image/') && file.type !== 'image/svg+xml';
    await this.tray.add(files.filter(isPicture));
    for (const file of files.filter(item => !isPicture(item))) {
      const text = file.size <= MAX_TEXT_FILE ? await file.text() : '';
      if (!text || text.includes('\0')) {
        throw new Error(`${file.name} cannot be added. Only pictures and text files up to ${MAX_TEXT_FILE / 1000} KB work here.`);
      }
      this.input.value = `${this.input.value.trimEnd()}\n\n${file.name}:\n\`\`\`\n${text.trimEnd()}\n\`\`\`\n`.trimStart();
    }
    _drafts[this.chatId] = this.input.value;
    this.fitInput();
    this.input.focus();
  }

  async load(scroll = false) {
    const after = this.messages.length ? this.messages[this.messages.length - 1].id : 0;
    const data = await api(`/chats/${this.chatId}/messages?after=${after}`);
    const fresh = data.messages.filter(message => message.id > (this.messages[this.messages.length - 1]?.id || 0));
    const changed = fresh.length > 0 || data.text !== this.liveText;
    this.messages.push(...fresh);
    this.liveText = data.text;
    _chats = _chats.map(chat => (chat.id === this.chatId ? data.chat : chat));
    if (changed || scroll || this.needs !== this.needsKey()) this.render(scroll);
    this.renderActivity();
  }

  needsKey() {
    return JSON.stringify([threads().map(chat => [needsUser(chat), stateText(chat)]), isArchived(), _files.length, chatById(this.chatId)?.inbox, _isHome && activeProjects().map(project => [project.id, project.name])]);
  }

  render(forceScroll = false) {
    this.needs = this.needsKey();
    const calls = new Map(this.messages.flatMap(message => (message.meta.tool_calls || []).map(call => [call.id, call])));
    const reports = this.reports = new Map(this.messages.filter(message => message.role === 'report')
      .map(message => [message.meta.chat_id, message.id]));
    const turns = splitTurns(this.messages);
    // Messages do not change, so a node is only made again when the files or threads it shows did.
    const nodeOf = message => {
      if (message.role === 'tool') return this.toolNodes(message, calls, turns);
      const thread = message.role === 'report' && reports.get(message.meta.chat_id) === message.id
        ? chatById(message.meta.chat_id) : null;
      const why = needsUser(thread);
      const shows = message.role === 'report'
        ? [why, why && thread.title, why && countText(thread.done_check), why && madeFiles().filter(file => file.chat_id === thread.id).map(file => file.id)]
        : (message.meta.pictures || []).map(picture => _files.some(file => file.id === picture.id));
      const key = JSON.stringify([shows, _isHome && message.role === 'assistant' && activeProjects().map(project => project.name)]);
      const known = this.nodes.get(message.id);
      if (known?.key === key) return known.node;
      const node = message.meta.gathered ? brain.card(message.meta.brain_saved)
        : message.meta.passed ? home.passed(message)
        : message.role === 'report' ? needsLine(thread, why)
          : _isHome && message.role === 'assistant' ? message.content && home.answer(message) : messageNode(message, message === this.messages[0]);
      this.nodes.set(message.id, { key, node });
      return node;
    };
    let day = '';
    const dayOf = message => {
      const date = new Date(message.created_at * 1000).toDateString();
      if (!_isHome || date === day) return null;
      day = date;
      return this.keep(`day-${message.id}`, [new Date().toDateString()], () => home.day(message.created_at));
    };
    const nodes = [...this.between(0), ...this.messages.flatMap(message => {
      const shown = [nodeOf(message), this.between(message.id)].flat().filter(Boolean);
      return shown.length ? [dayOf(message), ...shown] : [];
    })].filter(Boolean);
    if (this.liveText) nodes.push(_isHome ? home.says(markdown(this.liveText)) : h('div', { class: 'projects-message is-assistant' }, markdown(this.liveText)));
    for (const item of chatById(this.chatId)?.inbox || []) {
      nodes.push(h('div', { class: 'projects-message is-user is-waiting' },
        h('div', { class: 'projects-from-main' }, sentBy(item) ? `${sentBy(item)}, read ${item.project ? 'after this' : 'at the next step'}` : 'Read at the next step'),
        h('div', { class: 'projects-text projects-plain' }, [item.text, ...item.pictures].filter(Boolean).join('\n'))));
    }
    if (!nodes.length) {
      nodes.push(_isHome ? this.keep('welcome', [], () => home.welcome(text => this.fill(text))) : h('div', { class: 'projects-empty' }, 'Ask a question about the project, or describe what has to change. The main chat starts threads for work on files.'));
    }
    // Moving a frame loads it again, so nodes that are already in place stay there.
    nodes.forEach((node, index) => {
      if (this.box.children[index] !== node) this.box.insertBefore(node, this.box.children[index] || null);
    });
    while (this.box.children.length > nodes.length) this.box.lastElementChild.remove();
    if (forceScroll) this.following = true;
    if (this.following) this.keepPlace();
  }

  // The tools of one turn become one list of steps, at the place of the first tool.
  toolNodes(message, calls, turns) {
    const turn = turns.find(item => item.tools.includes(message));
    const result = [];
    if (turn.tools[0] === message) {
      const chat = chatById(this.chatId);
      const busy = turn === turns[turns.length - 1] && (chat?.memory ? 'Making pictures' : isWaiting(chat) ? capital(waitsFor(chat)) : isBusy(chat) && 'Working');
      const card = this.keep(`steps-${message.id}`, [turn.tools.length, busy, !!chat?.memory, turn.answered, this.unfolded.has(message.id)],
        () => this.stepsNode(turn, calls, busy));
      if (card) result.push(card);
    }
    const thread = startedThread(message);
    const file = shownBy(message, calls.get(message.meta.call_id), this.chatId);
    const made = message.meta.name === 'make_pictures'
      ? (message.meta.pictures || []).map(picture => _files.find(item => item.id === picture.id)).filter(Boolean) : [];
    const seen = seenBy(message);
    const checked = checkedPage(message);
    const isBelow = Boolean(thread) && this.reports.get(thread.id) > message.id && Boolean(needsUser(thread));
    const shown = this.keep(message.id, [file?.id, made.map(item => item.id), seen.map(item => item.file.id), checked && [checked.file?.id], thread && [thread.title, stateText(thread), markKind(thread), isBelow]], () => {
      if (thread) return isBelow ? startedLine(thread) : startedRow(thread);
      if (file) return file.kind === 'page' ? fileCard(file) : shownFile(file);
      if (made.length) return h('div', { class: `projects-made ${made.length > 1 ? 'is-many' : ''}` }, made.map(madeCard));
      if (seen.length) return h('div', { class: 'projects-strip' }, seen.map(seenCard));
      if (checked) return pageCard(checked);
      if (message.meta.passed) return home.passed(message);
      if (message.meta.sent_to) return projectMessages.sent(message, calls.get(message.meta.call_id));
      if (message.meta.ok && message.meta.name === 'remember') {
        return h('div', { class: 'projects-aside' }, `Saved to the memory: ${message.content.replace(/^.*?: /, '')}`);
      }
      return message.meta.ok && message.meta.name === 'update_overview' ? h('div', { class: 'projects-aside' }, 'Project overview updated') : null;
    });
    if (shown) result.push(shown);
    if (message.meta.changed) {
      const changes = turn.tools.filter(item => item.meta.changed);
      if (changes[0] === message) {
        result.push(this.keep(`changed-${message.id}`, changes.map(item => [item.id, item.meta.changed.undone]),
          () => ownSettings.box(changes, this.chatId, async () => {
            await attempt(refresh);
            this.render();
          })));
      }
    }
    if (message.meta.new_project) {
      result.push(this.keep(`new-${message.id}`, [message.meta.new_project, activeProjects().some(project => project.id === message.meta.new_project.project_id)],
        () => home.proposal(message, async changed => {
          Object.assign(message, changed);
          await attempt(loadProjects);
          await attempt(refresh);
          this.render();
        })));
    }
    if (message.meta.brain_saved) result.push(this.keep(`brain-${message.id}`, [], () => brain.card(message.meta.brain_saved)));
    const { suggested } = message.meta;
    if (suggested) {
      const started = suggested.map(item => chatById(item.chat_id)).map(chat => chat && [chat.title, stateText(chat), markKind(chat)]);
      result.push(this.keep(`suggested-${message.id}`, [suggested, started, isArchived()], () => suggestedNode(this, message)));
    }
    if (message.meta.ask) {
      const reply = this.messages.find(item => item.id > message.id && item.role === 'user');
      result.push(this.keep(`ask-${message.id}`, [reply?.id], () => (reply
        ? answeredNode(message.meta.ask, reply.meta.answer_to === message.id && reply.content)
        : askNode(this.chatId, { message_id: message.id, ...message.meta.ask }))));
    }
    return result;
  }

  keep(id, shows, make) {
    const key = JSON.stringify(shows);
    if (this.nodes.get(id)?.key !== key) this.nodes.set(id, { key, node: make() });
    return this.nodes.get(id).node;
  }

  stepsNode(turn, calls, busy) {
    const first = turn.tools[0].id;
    const unfolded = this.unfolded.has(first);
    const { steps, actions } = turnSteps(turn, busy);
    const done = turn.tools.filter(message => message.meta.name !== 'update_steps');
    if (!steps.length && !actions.length && !done.length) return null;
    const quiet = done.every(message => message.meta.ok && OWN_PLACE.includes(message.meta.name));
    if (!steps.length && quiet) return null;
    const raw = messages => unfolded && messages.length > 0 && h('div', { class: 'projects-steps-raw' },
      messages.map(message => this.keep(`raw-${message.id}`, [], () => toolRow(message, calls.get(message.meta.call_id)))));
    const rows = steps.length
      ? steps.map(step => stepRow(step, raw(step.tools)))
      : [...actions.map(action => stepRow(action)), busy && stepRow({ text: busy, status: 'doing', note: chatById(this.chatId)?.memory && 'waiting for memory' }), raw(done)];
    return h('div', { class: `projects-steps ${steps.length ? '' : 'is-auto'}`, 'data-steps': first },
      h('div', { role: 'list' }, rows),
      done.length > 0 && h('button', {
        type: 'button', class: 'projects-steps-more', 'aria-expanded': String(unfolded),
        onclick: () => {
          this.unfolded[unfolded ? 'delete' : 'add'](first);
          this.render();
          this.box.querySelector(`[data-steps="${first}"] .projects-steps-more`)?.focus();
        },
      }, unfolded ? 'Hide details' : 'Show details'));
  }

  renderActivity() {
    const chat = chatById(this.chatId);
    if (!chat) return;
    const busy = isBusy(chat);
    const seconds = chat.live ? Math.max(0, Math.round(Date.now() / 1000 - chat.live.since)) : 0;
    const doing = chat.status === 'queued' ? STATUS_LABELS.queued : chat.live?.activity || 'working';
    this.activity.textContent = busy ? `${doing}, ${seconds}s` : this.next.hidden ? chat.error : ''; // the block below it says it too
    this.activity.classList.toggle('is-error', !busy && chat.status === 'error');
    this.renderQuestion(chat);
    this.stopButton.hidden = !busy;
    this.foot.classList.toggle('is-archived', isArchived());
    this.archived.hidden = !isArchived();
  }

  renderQuestion(chat) {
    const id = isWaiting(chat) ? (chat.asked || chat.memory || chat.connection || chat.outgoing || chat.setting)?.id || '' : '';
    if ((this.question.dataset.id || '') === id) {
      if (id && chat.memory) this.question.querySelector('small').textContent = memoryText(chat.memory);
      return;
    }
    this.question.dataset.id = id;
    this.question.hidden = !id;
    const done = () => attempt(refresh);
    this.question.replaceChildren(...(id ? [chat.memory ? memoryNode(chat)
      : chat.connection ? connections.question(chat, done)
        : chat.setting ? ownSettings.question(chat, done)
          : chat.outgoing ? projectMessages.question(chat, done) : commands.question(chat, done)] : []));
    this.input.placeholder = id ? (chat.outgoing || chat.setting ? 'Or say what has to change' : 'Or tell this thread what to do instead') : this.placeholder;
    this.input.setAttribute('aria-label', this.input.placeholder);
  }

  async send() {
    await attempt(async () => this.dictation?.finish());
    const text = this.input.value.trim();
    const pictures = this.tray.sent();
    if ((!text && !pictures.length) || this.sending) return;
    this.sending = true;
    const done = await attempt(() => api(`/chats/${this.chatId}/messages`, 'POST', {
      text, pictures, zone: Intl.DateTimeFormat().resolvedOptions().timeZone || '',
    }));
    this.sending = false;
    if (!done) return;
    _drafts[this.chatId] = '';
    this.input.value = '';
    this.tray.clear();
    this.fitInput();
    await attempt(refresh);
    this.render(true);
  }

  async stop() {
    this.stopButton.disabled = true;
    await attempt(() => api(`/chats/${this.chatId}/stop`, 'POST'));
    this.stopButton.disabled = false;
    await attempt(refresh);
  }
}

// ── What a chat did, as a list of steps ──

function splitTurns(messages) {
  const turns = [];
  for (const message of messages) {
    if ((message.role === 'user' && !message.meta.during) || !turns.length) turns.push({ tools: [], calls: new Map() });
    const turn = turns[turns.length - 1];
    if (message.role === 'tool') turn.tools.push(message);
    for (const call of message.meta.tool_calls || []) turn.calls.set(call.id, call);
    if (message.role === 'assistant') turn.answered = !message.meta.tool_calls && !message.meta.stopped;
  }
  return turns;
}

// The plan of the model. Without one the actions that really happened, in plain words.
function turnSteps(turn, busy) {
  const plan = turn.tools.filter(message => message.meta.steps).pop()?.meta.steps;
  if (!plan) return { steps: [], actions: actionLines(turn.tools, turn.calls) };
  const steps = plan.map(step => ({ ...step, tools: [] }));
  let now = 0;
  for (const message of turn.tools) {
    const sent = message.meta.steps;
    if (sent) {
      const doing = sent.findIndex(step => step.status === 'doing');
      const open = doing >= 0 ? doing : sent.findIndex(step => step.status === 'todo');
      now = open >= 0 ? open : sent.length - 1;
    } else if (message.meta.name !== 'update_steps') steps[Math.min(now, steps.length - 1)].tools.push(message);
  }
  for (const step of steps.filter(item => item.status === 'doing')) {
    // The answer itself is often the last step, and a model does not tick it off after that.
    if (!busy) step.status = turn.answered ? 'done' : 'todo';
    else {
      const last = actionLines(step.tools, turn.calls).pop();
      step.note = busy === 'Working' ? last && [last.plain || last.text, last.note].filter(Boolean).join(', ') : busy;
    }
  }
  return { steps, actions: [] };
}

function actionLines(tools, calls) {
  const groups = [];
  for (const message of tools) {
    const { name, ok } = message.meta;
    if (name === 'run_command') {
      groups.push({ line: commands.line(message, calls.get(message.meta.call_id)) });
      continue;
    }
    if (name === 'make_pictures' && ok) {
      const count = message.meta.pictures.length;
      groups.push({ line: { text: count === 1 ? 'Made a picture' : `Made ${count} pictures`, status: 'done', note: `${message.meta.seconds} s` } });
      continue;
    }
    if (message.meta.connection) {
      const text = connections.what(message.meta.connection);
      if (groups[groups.length - 1]?.line?.text !== text) groups.push({ line: { text, status: ok ? 'done' : 'failed' } });
      continue;
    }
    if (CHANGES.includes(name) && !ok) {
      const refused = message.content.includes('does not want this change');
      groups.push({ line: { text: refused ? 'Not changed, because you said no' : 'A change in the settings did not work', status: 'failed' } });
      continue;
    }
    if (name === 'message_project' && !ok) {
      groups.push({ line: { text: 'The message to another project was not sent', status: 'failed' } });
      continue;
    }
    if (name === 'check_page' && !ok) {
      groups.push({ line: { text: 'Could not check the page', status: 'failed' } });
      continue;
    }
    if (!ok || OWN_PLACE.includes(name)) continue;
    const detail = toolDetail(calls.get(message.meta.call_id));
    const last = groups[groups.length - 1];
    if (last?.name === name) last.details.add(detail);
    else groups.push({ name, details: new Set([detail]) });
  }
  return groups.map(({ name, details, line }) => {
    if (line) return line;
    const [one, many] = ACTIONS[name] || [() => `Used ${name}`, () => `Used ${name}`];
    return { text: details.size === 1 ? one([...details][0]) : many(details.size), status: 'done' };
  });
}

function stepRow({ text, status, note }, raw) {
  const mark = h('span', { class: 'projects-steps-mark', role: 'img', 'aria-label': STEP_MARKS[status][1] }, icon(STEP_MARKS[status][0], 18));
  return h('div', { class: `projects-step is-${status}`, role: 'listitem' }, mark,
    h('div', {}, h('span', { class: 'projects-step-text' }, text), note && h('small', {}, note), raw));
}

function startedThread(message) {
  if (!['start_thread', 'message_thread'].includes(message.meta.name) || !message.meta.ok) return null;
  return chatById(message.content.match(/ with id (\w+)/)?.[1]);
}

function startedRow(chat) {
  return h('button', { type: 'button', class: 'projects-needs-open is-started', onclick: () => attempt(() => openThread(chat.id)) },
    stateMark(chat), h('span', {}, h('strong', {}, chat.title)),
    h('small', {}, stateText(chat)), icon('right', 14));
}

// Further down in the chat this thread needs the user, so here only its name.
function startedLine(chat) {
  return h('button', { type: 'button', class: 'projects-started-line', onclick: () => attempt(() => openThread(chat.id)) }, 'Started ', h('span', {}, chat.title));
}

// Threads that the main chat proposes. Nothing starts before the user presses a button.
function suggestedNode(pane, message) {
  const { suggested } = message.meta;
  const open = suggested.filter(item => !item.chat_id).length;
  const start = index => attempt(async () => {
    const buttons = [...node.querySelectorAll('.projects-suggested-start, footer button')];
    buttons.forEach(item => { item.disabled = true; });
    try {
      await api(`/projects/${_project.id}/suggestions`, 'POST', { message_id: message.id, index });
    } finally {
      // Also after an error, because a part can have started, here or in another window.
      const { messages } = await api(`/chats/${pane.chatId}/messages?after=${message.id - 1}`);
      Object.assign(message, messages[0]);
      buttons.forEach(item => { item.disabled = false; });
      await refresh();
      pane.render();
    }
  });
  const node = h('section', { class: 'projects-suggested', 'aria-label': 'Suggested threads' }, h('h4', {}, 'Suggested threads'),
    suggested.map((item, index) => {
      const chat = chatById(item.chat_id);
      if (chat) return h('div', {}, startedRow(chat));
      return h('div', {}, h('span', {}, h('strong', {}, item.title), h('small', {}, item.chat_id ? 'This thread is deleted' : [item.why,
        _project.folders.length > 1 && `In ${codeOf(item).name}.`].filter(Boolean).join(' '))),
        !item.chat_id && !isArchived() && h('button', {
          type: 'button', class: 'projects-icon-btn projects-suggested-start', title: 'Start this thread',
          'aria-label': `Start ${item.title}`, onclick: () => start(index),
        }, icon('start', 16)));
    }),
    open > 1 && !isArchived() && h('footer', {}, button(`Start all ${open}`, () => start(null), { kind: 'is-main' })));
  return node;
}

function shownBy(message, call, chatId) {
  if (message.meta.name !== 'show_file' || !message.meta.ok) return null;
  try {
    const name = JSON.parse(call.function.arguments).name.split(/[\\/]/).pop().trim().slice(0, 80);
    return _files.find(item => item.chat_id === chatId && item.name === name && isMade(item));
  } catch {
    return null;
  }
}

function toolDetail(call) {
  try {
    const values = JSON.parse(call?.function.arguments || '{}');
    return String(values.path || values.name || values.title || values.text || values.query || values.page || values.url || values.point || '');
  } catch {
    return ''; // the model sent broken arguments, the output says so
  }
}

function siteName(url) {
  try {
    return new URL(url.includes('://') ? url : `https://${url}`).hostname.replace(/^www\./, '');
  } catch {
    return 'a web page';
  }
}

function toolRow(message, call) {
  if (message.meta.name === 'run_command') return commands.row(message, call);
  return h('details', { class: message.meta.ok ? '' : 'is-failed' },
    h('summary', {}, message.meta.connection ? connections.what(message.meta.connection) : `${message.meta.name} ${toolDetail(call)}`),
    h('pre', {}, call ? `${call.function.arguments}\n\n${message.content}` : message.content));
}

function madeCard(file) {
  return h('button', { type: 'button', class: 'projects-card', title: file.name, onclick: () => openFile(file) },
    filePreview(file, true), h('span', { class: 'projects-card-name' }, h('span', {}, file.name)));
}

// The pictures that the model of a thread looked at itself, as far as they are still kept.
function seenBy(message) {
  if (message.meta.name !== 'look_at_picture' || !message.meta.ok) return [];
  return (message.meta.pictures || []).map(picture => ({ file: _files.find(item => item.id === picture.id), name: picture.name }))
    .filter(item => item.file);
}

// It says what happened, because a list of planned steps has no line for it. The name is that of the file in the code:
// the kept copy can have a number in its name.
function seenCard({ file, name }) {
  return h('button', { type: 'button', class: 'projects-card is-seen', title: `The model looked at ${name}`, onclick: () => openFile(file) },
    filePreview(file, true), h('span', { class: 'projects-card-name' }, h('span', {}, `Looked at ${name.split('/').pop()}`)));
}

// What the model of a thread found when it checked the page of the project. The screenshot is there as long as it is kept.
function checkedPage(message) {
  const { name, page, pictures, seconds } = message.meta;
  if (name !== 'check_page' || !page) return null;
  const [picture] = pictures || [];
  return { ...page, seconds, picture: picture?.name, file: picture && _files.find(item => item.id === picture.id) };
}

function pageCard({ address, clicked, missed, errors, count, seconds, picture, file }) {
  const fact = (label, ...lines) => h('div', {}, h('span', {}, label), ...lines);
  return h('div', { class: 'projects-page' },
    h('div', { class: 'projects-page-head is-done' },
      h('span', { class: 'projects-steps-mark', role: 'img', 'aria-label': 'done' }, icon('check', 18)),
      h('strong', {}, 'Checked the page'), seconds >= 0 && h('small', {}, `${seconds} s`)),
    h('div', { class: 'projects-page-body' },
      h('div', { class: 'projects-page-facts' },
        fact('Address', h('code', {}, address)),
        (clicked.length > 0 || missed) && fact('Clicked', clicked.length > 0 && h('div', {}, clicked.join(', ')),
          missed && h('div', { class: 'is-error' }, `Not found: ${missed}`)),
        fact('Console', h('div', { class: count ? 'is-error' : '' }, count ? `${count} error${count > 1 ? 's' : ''}` : 'No errors'),
          errors.map(error => h('div', { class: 'projects-page-error is-error' }, h('code', {}, error.text), error.place && h('small', {}, error.place))),
          count > errors.length && h('div', { class: 'projects-muted' }, `and ${count - errors.length} more`))),
      file && h('button', { type: 'button', class: 'projects-card is-seen', title: 'The screenshot of the page', onclick: () => openFile(file) },
        filePreview(file, true), h('span', { class: 'projects-card-name' }, h('span', {}, picture)))));
}

const inGb = bytes => `${(bytes / 1024 ** 3).toFixed(bytes < 10 * 1024 ** 3 ? 1 : 0)} GB`;
const memoryText = ({ free, need }) => (need
  ? `${inGb(need)} must be free, now it is ${inGb(free)}. Close a large program, such as a game. The thread goes on by itself when there is room.`
  : 'The laptop does not answer now. The thread goes on by itself when it is back and there is room.');

function memoryNode(chat) {
  const without = h('button', {
    type: 'button', class: 'projects-ask-option', onclick: () => attempt(async () => {
      without.disabled = true;
      try {
        await api(`/chats/${chat.id}/without-pictures`, 'POST', { id: chat.memory.id });
      } catch (error) {
        without.disabled = false;
        throw error;
      } finally {
        await refresh();
      }
    }),
  }, h('span', {}, 'Go on without pictures'));
  return h('section', { class: 'projects-ask', 'aria-label': 'Waiting for memory' },
    h('div', { class: 'projects-ask-text' }, 'Not enough free memory for pictures'), h('small', {}, memoryText(chat.memory)), without);
}

function shownFile(file) {
  return h('button', { type: 'button', class: 'projects-card is-large', title: file.name, onclick: () => openFile(file) }, filePreview(file, true));
}

// ── A question with buttons ──

function askNode(chatId, ask, thread = null) {
  const answer = option => attempt(async () => {
    const buttons = [...node.querySelectorAll('.projects-ask-option')];
    buttons.forEach(item => { item.disabled = true; });
    try {
      await api(`/chats/${chatId}/answer`, 'POST', { message_id: ask.message_id, option });
    } catch (error) {
      buttons.forEach(item => { item.disabled = false; });
      throw error;
    } finally {
      await refresh();
    }
  });
  const node = h('div', { class: 'projects-ask', role: 'group', 'aria-label': ask.question },
    thread && h('button', { type: 'button', class: 'projects-ask-from', onclick: () => attempt(() => openThread(thread.id)) },
      stateMark(thread), h('span', {}, h('strong', {}, thread.title), ' asks'), 'Open thread', icon('right', 14)),
    h('div', { class: 'projects-ask-text' }, withCode(ask.question)),
    ask.options.map((option, index) => h('button', {
      type: 'button', class: `projects-ask-option ${option.recommended ? 'is-advised' : ''}`, onclick: () => answer(index),
    }, h('span', {}, withCode(option.label), option.detail && h('small', {}, withCode(option.detail))), option.recommended && h('em', {}, 'Recommended'))),
    !thread && h('small', {}, 'Or type your own answer below'));
  return node;
}

function answeredNode(ask, label) {
  return h('div', { class: 'projects-ask is-answered' },
    h('span', { class: 'projects-steps-mark', role: 'img', 'aria-label': 'answered' }, icon('check', 18)),
    h('div', {}, label ? withCode(label) : 'Answered in your own words', h('small', {}, withCode(ask.question))));
}

function needsLine(chat, why) {
  if (!why) return null;
  if (chat.question) return askNode(chat.id, chat.question, chat);
  return h('div', { class: 'projects-needs' },
    h('button', { type: 'button', class: 'projects-needs-open', onclick: () => attempt(() => openThread(chat.id)) },
      stateMark(chat), h('span', {}, h('strong', {}, chat.title), h('small', {}, capital(why))), icon('right', 14)));
}

function messageNode(message, first) {
  if (!first || !message.meta.moved) return bubble(message);
  const day = new Date(message.meta.moved * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'long' });
  return h('div', { class: 'projects-moved' }, h('div', { class: 'projects-moved-line' }, `Moved from your chats, ${day}`), bubble(message));
}

function bubble(message) {
  if (message.meta.answer_to || ['start', 'news'].includes(message.meta.from)) return null; // the question shows it, or nobody wrote it
  const pictures = (message.meta.pictures || []).map(({ id, name }) => {
    const file = _files.find(item => item.id === id);
    return file ? h('button', { type: 'button', class: 'projects-sent', title: name, onclick: () => openFile(file) }, filePreview(file, true)) : name;
  });
  const files = message.meta.files || [];
  if (!message.content && !pictures.length && !files.length) return null;
  if (_isHome && message.meta.from === 'project') return home.heard(message);
  if (['github', 'check'].includes(message.meta.from)) {
    return h('details', { class: 'projects-from' }, h('summary', {}, message.meta.title), h('pre', {}, message.content));
  }
  return h('div', { class: `projects-message is-${message.role}` },
    sentBy(message.meta) && h('div', { class: 'projects-from-main' }, sentBy(message.meta)),
    message.meta.spoken && h('div', { class: 'voice-spoken' }, icon('mic', 13), 'Spoken'),
    pictures.length > 0 && h('div', { class: 'projects-sent-row' }, pictures),
    files.length > 0 && h('div', { class: 'projects-from-main' }, `With ${files.join(', ')}`),
    message.role === 'user' && message.meta.from !== 'project' ? message.content && h('div', { class: 'projects-text projects-plain' }, message.content) : markdown(message.content));
}

// ── Loading ──

async function loadModels() {
  const data = await api('/models');
  _models = data.models;
  _checker = data.checker;
}

async function loadProjects() {
  const { projects } = await api('/projects');
  if (JSON.stringify(projects) === JSON.stringify(_projects)) return;
  _projects = projects;
  renderProjectPicker();
  renderNav();
}

function takeProject(data) {
  _project = data.project;
  _chats = data.chats;
  _files = data.files;
  _documents = data.documents;
  _schedules = data.schedules;
}

async function openProject(id) {
  const turn = ++_opening;
  if (!_isHome) localStorage.setItem(LAST_PROJECT_KEY, id);
  const data = await api(`/projects/${id}`);
  if (turn !== _opening || !_view) return;
  takeProject(data);
  loadRead();
  forgetFiles();
  _rows = new Map();
  _threadPane = null;
  _search = '';
  _listTop = 0;
  _tab = _isHome ? 'home' : 'threads';
  _mainPane = new ChatPane(_chats.find(chat => chat.kind === 'main').id, _isHome ? 'Say something to Odysseus' : 'Ask something or give a task');
  part('chat').replaceChildren(_mainPane.node);
  _voice?.close();
  _voice = new ProjectVoice(id, _mainPane, { h, icon, button, attempt, address: _isHome ? '/' : '' });
  if (_isHome) renderHomeModel();
  else {
    renderAll();
    part('body').scrollTop = 0;
  }
  await _mainPane.load(true);
  if (!_isHome || window.innerWidth >= 768) _mainPane.input.focus({ preventScroll: true });
}

async function refresh() {
  if (!_view || !_project) return;
  const id = _project.id;
  const seen = () => JSON.stringify([_chats.map(chat => [chat.id, chat.status, chat.has_changes, chat.pull?.state, chat.resolved]), _files.map(file => file.id), _documents.map(item => item.id)]);
  const before = seen();
  const data = await api(`/projects/${id}`);
  if (_project?.id !== id) return;
  takeProject(data);
  seeOpenThread();
  const changed = before !== seen();
  if (changed) loadProjects().catch(() => {});
  if (_isHome) renderHomeModel();
  else renderModelLine();
  if (_tab === 'threads') renderThreads();
  else if (_tab === 'files' && changed) renderFiles();
  else if (_tab === 'schedules') renderSchedules(true);
  else if (_tab === 'log') await renderLog(true);
  else if (_tab === 'memory') await renderMemory(true);
  else if (_tab === 'thread') renderThreadHead();
  await Promise.all([_mainPane, _tab === 'thread' ? _threadPane : null].filter(Boolean).map(pane => pane.load()));
}

// The dashboard has no settings of its own, so its model is chosen below the chat.
function renderHomeModel() {
  const line = part('home-model');
  const state = JSON.stringify([_project.main_endpoint_id, _project.main_model, _project.main_thinking, _models]);
  if (line.dataset.state === state || line.contains(document.activeElement)) return;
  line.dataset.state = state;
  const select = modelSelect(_project.main_endpoint_id, _project.main_model, 'Choose a model', {
    'aria-label': 'Model of Odysseus',
    onchange: () => attempt(async () => {
      const [main_endpoint_id, main_model] = readModel(select);
      select.blur();
      await api(`/projects/${_project.id}`, 'PATCH', { main_endpoint_id, main_model });
      await refresh();
    }),
  });
  const levels = effort.known(_project.main_endpoint_id, _project.main_model);
  const choose = main_thinking => attempt(async () => {
    await api(`/projects/${_project.id}`, 'PATCH', { main_thinking });
    await refresh();
  });
  const [, note] = withModelNote(select);
  line.replaceChildren(...[noModels() || [h('div', { class: 'projects-model-row' }, select,
    levels && effort.button(levels, _project.main_thinking, choose, { label: 'Effort of Odysseus' })), note]].flat());
}

function seeOpenThread() {
  const chat = _tab === 'thread' && chatById(_threadPane?.chatId);
  if (chat && !isBusy(chat) && !isSeen(chat)) markSeen(chat);
}

function schedule() {
  clearTimeout(_timer);
  if (!_view) return;
  _timer = setTimeout(async () => {
    _tick += 1;
    if (!document.hidden && (_chats.some(isBusy) || _tick % 4 === 0)) await refresh().catch(() => {});
    schedule();
  }, 1000);
}

// ── Right side ──

function show(tab) {
  if (_isHome) return;
  const from = _tab;
  leaveList();
  _tab = tab;
  renderAll();
  if (!_view) return;
  // The list comes back where it was, after a look at one thread or file.
  if (tab !== from) part('body').scrollTop = tab === 'threads' && ['thread', 'file'].includes(from) ? _listTop : 0;
  // On a narrow window this side stands below the chat.
  if (window.matchMedia('(max-width: 900px)').matches) part('body').parentElement.scrollIntoView({ block: 'nearest' });
}

function leaveList() {
  if (_tab === 'threads' && _view) _listTop = part('body').scrollTop;
}

function renderAll() {
  if (!_view || _isHome) return;
  renderNav();
  renderProjectPicker();
  renderTabs();
  renderModelLine();
  _view.classList.toggle('is-empty', !_project);
  _view.classList.toggle('is-archived', isArchived());
  const body = part('body');
  body.className = 'projects-body';
  delete body.dataset.layout;
  if (!_project || _tab === 'new-project') renderNewProject(body);
  else if (_tab === 'new-thread') renderNewThread(body);
  else if (_tab === 'settings') renderSettings(body);
  else if (_tab === 'files') renderFiles();
  else if (_tab === 'schedules') renderSchedules();
  else if (_tab === 'log') attempt(() => renderLog());
  else if (_tab === 'memory') attempt(() => renderMemory());
  else if (_tab === 'thread') renderThread(body);
  else {
    body.replaceChildren();
    renderThreads();
  }
}

function renderProjectPicker() {
  const picker = part('project');
  if (!picker) return;
  picker.replaceChildren(
    ..._projects.filter(project => !project.archived || project.id === _project?.id).map(project => h('option', { value: project.id }, project.active ? `${project.name}, working` : project.name)),
    h('option', { value: '' }, 'New project'));
  picker.value = _tab === 'new-project' || !_project ? '' : _project.id;
}

function renderTabs() {
  const active = _tab === 'thread' ? 'threads' : _tab;
  part('tabs').replaceChildren(...(_project ? TABS : []).map(([tab, label]) => h('button', {
    type: 'button', role: 'tab', class: `projects-tab${tab === active ? ' active' : ''}`,
    'aria-selected': String(tab === active), onclick: () => show(tab),
  }, label)));
  part('new-thread').hidden = !_project || isArchived();
}

function renderModelLine() {
  const line = part('model');
  if (!line) return;
  const model = _project?.main_model;
  const state = JSON.stringify([_project?.id, model, _project?.main_endpoint_id, _models, _project?.commands.on, _project?.commands.mode, isArchived()]);
  if (line.dataset.state !== state) {
    line.dataset.state = state;
    line.replaceChildren(...[statusDot(model ? 'merged' : 'idle'),
      h('span', { class: 'projects-muted' }, model ? [findModel(_project.main_endpoint_id, model)?.shown || model, PLACES[findModel(_project.main_endpoint_id, model)?.where]?.short].filter(Boolean).join(', ') : 'No model chosen. Choose one in Settings.'), modeButton()].filter(Boolean));
  }
  renderNote();
}

const modeButton = () => _project && commands.modeButton(_project, project => {
  if (_project?.id !== project.id) return;
  _project = project;
  renderModelLine();
  if (part('rules')) commandSettings(part('rules'));
  attempt(refresh); // an open question can be answered by this
});

function commandSettings(section) {
  const own = _project.id;
  commands.settings(section, _project, project => {
    if (_project?.id !== own) return;
    const turned = project.commands.on !== _project.commands.on;
    _project = project;
    renderModelLine();
    // The page check says if it can work. What the user typed there stays when nothing changes for it.
    if (turned && part('page-check')) pageCheckSettings(part('page-check'));
  });
}

function pageCheckSettings(section) {
  const own = _project.id;
  commands.pageCheck(section, _project, project => {
    if (_project?.id === own) _project = project;
    uiModule.showToast('Page check saved');
  });
}

function renderNote() {
  const note = part('note');
  const folders = _project ? openFolders() : [];
  const code = folders.find(item => item.github_note);
  const { github_note: text, github_problem: problem } = code || {};
  const shown = _tab === 'thread' && chatById(_threadPane?.chatId);
  const inThread = shown && shown.pull?.problem === problem && codeOf(shown) === code;
  const state = JSON.stringify([_project?.id, code?.id, folders.length, text, problem, inThread, isArchived()]);
  if (note.dataset.state === state) return;
  note.dataset.state = state;
  note.hidden = !text || isArchived();
  note.replaceChildren(...[
    text && h('div', { class: 'projects-note-line is-error' }, h('span', {}, `GitHub${folders.length > 1 ? `, ${code.name}` : ''}: ${text}`),
      problem === 'login' && !inThread && signInButton(),
      problem === 'folder' && !inThread && button('Solve this', event => {
        event.currentTarget.remove();
        note.append(ownWorkPanel(code));
      })),
  ].filter(Boolean));
}

const signInButton = () => button('Sign in again', () => settingsModule.open('integrations'), { kind: 'is-main' });

// The code folder has work that GitHub does not have. The user chooses what happens with it.
function ownWorkPanel(code) {
  const path = `/projects/${_project.id}/own-work?folder=${code.id}`;
  const panel = h('section', { class: 'projects-own', 'aria-label': 'Your code folder and GitHub are out of step' },
    h('div', { class: 'projects-muted' }, 'Looking at your code folder'));
  const choice = (title, text, label, send, kind) => h('div', { class: 'projects-own-choice' },
    h('div', {}, h('strong', {}, title), h('div', { class: 'projects-muted' }, text)),
    button(label, () => solve(send), { kind }));
  const solve = async send => {
    for (const node of panel.querySelectorAll('button')) node.disabled = true;
    const done = await attempt(() => api(path, 'POST', { send }));
    for (const node of panel.querySelectorAll('button')) node.disabled = false;
    if (done) uiModule.showToast(done.branch ? `Kept in the branch ${done.branch}` : 'Your code folder is up to date');
    await attempt(refresh);
  };
  const show = ({ commits, files, changed }) => {
    const waiting = _chats.some(chat => chat.pull?.problem === 'folder' && codeOf(chat).id === code.id);
    const total = commits.length + (changed.length ? 1 : 0);
    if (!total) {
      panel.replaceChildren(h('div', { class: 'projects-own-choice' }, h('div', {}, 'Your code folder has nothing of its own any more.'),
        button(waiting ? 'Send again' : 'Get the newest code', () => solve(false), { kind: 'is-main' })));
      return;
    }
    const rows = [
      ...(changed.length ? [[`Not committed: ${changed.length === 1 ? changed[0] : `${changed.length} files`}`, 'now']] : []),
      ...commits.map(item => [item.title, ago(item.when)]),
    ];
    const list = h('ul', {});
    const fill = all => list.replaceChildren(...rows.slice(0, all ? undefined : 4).map(([title, when]) => h('li', {}, h('span', {}, title), h('span', { class: 'projects-muted' }, when))),
      ...(!all && rows.length > 4 ? [h('li', {}, h('button', { type: 'button', class: 'projects-own-more', onclick: () => fill(true) }, `Show ${rows.length - 4} more`))] : []));
    fill(false);
    panel.replaceChildren(
      h('h3', {}, 'Your code folder and GitHub are out of step'),
      h('p', {}, 'Your folder has work that is not on GitHub. A pull request can only start from code that GitHub knows.'),
      h('div', {}, h('div', { class: 'projects-muted' }, `Only in your folder: ${total} ${total === 1 ? 'change' : 'changes'}, ${files} ${files === 1 ? 'file' : 'files'}`), list),
      choice('Set it aside', `Nothing is lost. It stays on this computer in a branch of its own. Your folder gets the newest code from GitHub${waiting ? ', and the waiting thread is sent' : ''}.`,
        waiting ? 'Set aside and send' : 'Set aside', false, 'is-main'),
      choice('Send it to GitHub too', `Also opens a pull request with this work.${code.github_public ? ' The repository is public, so everyone can see it.' : ''}`,
        'Open a pull request', true, ''));
  };
  api(path).then(show, error => panel.replaceChildren(h('div', { class: 'is-error', role: 'alert' }, error.message)));
  return panel;
}

// What is finished starts folded, also for someone who chose which groups are folded before it existed.
const foldedGroups = () => stored(GROUPS_FOLDED_KEY, []);
const isShown = name => Boolean(_search.trim()) || foldedGroups().includes(name) === (name === FINISHED);

function toggleGroup(name) {
  const folded = foldedGroups();
  localStorage.setItem(GROUPS_FOLDED_KEY, JSON.stringify(
    folded.includes(name) ? folded.filter(item => item !== name) : [...folded, name]));
  renderThreads();
  part('body').querySelector(`[data-group="${name}"]`)?.focus();
}

function groupSection(name, count, shown, content, extra = null) {
  return h('section', {},
    h('div', { class: 'projects-group' },
      h('h3', {}, h('button', {
        type: 'button', class: `projects-group-fold${shown ? '' : ' is-folded'}`, 'aria-expanded': String(shown), 'data-group': name,
        onclick: () => toggleGroup(name),
      }, icon('down', 14), `${name}, ${count}`)), extra),
    shown && content);
}

const canResolve = chat => isDone(chat) && isSeen(chat) && !isResolved(chat);

async function resolveDone() {
  await attempt(() => Promise.all(threads().filter(canResolve).map(chat => api(`/chats/${chat.id}`, 'PATCH', { resolved: true }))));
  await attempt(refresh);
}

function searchField() {
  const input = h('input', {
    type: 'search', class: 'projects-search-input', placeholder: 'Search threads', 'aria-label': 'Search threads', value: _search,
    oninput: () => {
      _search = input.value;
      renderThreads();
    },
  });
  return h('label', { class: 'projects-search' }, icon('search', 15), input);
}

function isFound(chat) {
  const words = [chat.title, chat.summary, chat.pull?.number > 0 && `#${chat.pull.number}`].filter(Boolean).join(' ').toLowerCase();
  return words.includes(_search.trim().toLowerCase());
}

// The threads per group. One that stopped halfway for an answer goes first, then what changed last. The ones that work keep their place.
function groupsOf(list) {
  const groups = GROUPS.map(([name]) => [name, []]);
  for (const chat of list) groups[isResolved(chat) ? GROUPS.length - 1 : GROUPS.findIndex(([, fits]) => fits(chat))][1].push(chat);
  const isHalfway = chat => isAsking(chat) || isWaiting(chat);
  for (const [, chats] of groups) {
    chats.sort((a, b) => isBusy(b) - isBusy(a) || isHalfway(b) - isHalfway(a) || (isBusy(a) ? 0 : b.updated_at - a.updated_at));
  }
  return groups;
}

function renderThreads() {
  const body = part('body');
  const list = threads();
  const groups = groupsOf(list.filter(isFound));
  for (const chat of list) {
    if (!_rows.has(chat.id)) _rows.set(chat.id, threadRow(chat.id));
    _rows.get(chat.id).update(chat);
  }
  const canClear = !isArchived() && list.some(canResolve);
  const layout = JSON.stringify([groups.map(([, chats]) => chats.map(chat => chat.id)), foldedGroups(), canClear, _search]);
  if (body.dataset.layout === layout && body.childElementCount) return;
  body.dataset.layout = layout;
  if (!list.length) {
    body.replaceChildren(h('div', { class: 'projects-empty' }, 'No threads yet. Ask for a change in the chat, or start a thread yourself.'));
    return;
  }
  // The field for searching stays in place, because someone can be typing in it.
  if (!body.querySelector('.projects-search')) body.replaceChildren(searchField(), h('div', { class: 'projects-groups' }));
  const shown = groups.filter(([, chats]) => chats.length);
  body.querySelector('.projects-groups').replaceChildren(
    ...(shown.length ? shown.map(([name, chats]) => groupSection(name, chats.length, isShown(name),
      chats.map(chat => _rows.get(chat.id).node),
      name === IDLE && canClear && h('button', {
        type: 'button', class: 'projects-group-clear', title: 'Move the threads that you have read to Finished', onclick: resolveDone,
      }, 'Clear'))) : [h('div', { class: 'projects-empty' }, `No thread with "${_search.trim()}"`)]));
}

// What the user most likely wants to do with a thread that waits: a button in the list, what it does, and the work.
function nextStep(chat) {
  if (isArchived() || isBusy(chat) || isResolved(chat)) return null;
  if (isAsking(chat)) return ['Answer', 'See the question', () => openThread(chat.id)];
  if (isWaiting(chat)) return ['Decide', 'See what it waits for', () => openThread(chat.id)];
  if (chat.status === 'error') return ['Try again', 'Let the thread go on where it stopped', () => goOn(chat)];
  if (!isReady(chat)) return null;
  const { problem, can_retry: canRetry, state } = chat.pull || {};
  if (problem === 'home') return ['Look', 'Look at the changes before they go to GitHub', () => openThread(chat.id, 'changes')];
  if (problem) return ['Solve', 'See what is wrong', () => openThread(chat.id)];
  if (canRetry) return [PULLS[state].short, PULLS[state].retry, () => pullAction(chat, 'retry')];
  if (needsPull(chat)) return ['Send', 'Open a pull request', () => pullAction(chat, 'retry')];
  return ['Review', 'Look at the changes and merge', () => openThread(chat.id, 'changes')];
}

async function goOn(chat) {
  await api(`/chats/${chat.id}/messages`, 'POST', { text: 'Go on where you stopped.', pictures: [], zone: '' });
  await refresh();
}

// The line behind the title in the list.
function lineText(chat) {
  if (isBusy(chat)) return chat.status === 'queued' ? 'Waiting for a free place' : capital(chat.live?.activity || 'working');
  if (chat.memory) return 'Waits for free memory to make pictures';
  if (isWaiting(chat)) return chat.connection ? `Wants to use a connection: ${connections.what(chat.connection)}` : chat.asked ? commands.wants(chat) : chat.summary;
  if (isAsking(chat)) return withCode(chat.question?.question || chat.summary);
  if (hasStopped(chat)) return chat.error || capital(STATUS_LABELS[chat.status]);
  if (chat.status === 'merged') return sentences('Merged', changeText(chat));
  const { state, note } = chat.pull || {};
  if (state && state !== 'green') return note || pullWords(chat.pull).now;
  if (!isReady(chat)) return chat.summary || capital(STATUS_LABELS[chat.status]);
  return sentences(state ? PULLS.green.now : needsPull(chat) ? 'Ready, but not on GitHub yet' : 'Ready to merge',
    [changeText(chat), countText(chat.done_check)].filter(Boolean).join(', '));
}

const sentences = (...parts) => parts.filter(Boolean).join('. ');

function threadRow(id) {
  const mark = h('span', { class: 'projects-row-mark' });
  const title = h('span', { class: 'projects-row-title' });
  const now = h('div', { class: 'projects-row-now' });
  const picture = h('span', { class: 'projects-row-picture' });
  const step = h('span', { class: 'projects-row-step' });
  const when = h('span', { class: 'projects-row-when' });
  const node = h('div', {
    class: 'projects-row',
    onclick: event => !event.target.closest('.projects-row-picture, .projects-row-step') && attempt(() => openThread(id)),
  }, mark, h('div', { class: 'projects-row-main' }, h('button', { type: 'button', class: 'projects-row-open' }, title), now),
  picture, step, h('div', { class: 'projects-row-end' }, when, threadMenuButton(id)));
  // Only what is new is drawn again, so a click or the keyboard focus is not lost.
  const isNew = (place, key) => {
    const { key: before } = place.dataset;
    place.dataset.key = key;
    return key !== before;
  };
  const stepButton = (label, about) => button(label, async event => {
    const pressed = event.currentTarget;
    pressed.disabled = true;
    await attempt(() => nextStep(chatById(id))?.[2]());
    pressed.disabled = false;
  }, { kind: 'is-small', title: about });
  return {
    node,
    update(chat) {
      const kind = markKind(chat);
      const next = nextStep(chat);
      node.dataset.kind = kind[1];
      node.classList.toggle('is-needed', Boolean(next));
      if (isNew(mark, kind.join())) mark.replaceChildren(markNode(kind, 17));
      title.textContent = title.title = chat.title;
      title.classList.toggle('is-new', !next && Boolean(needsUser(chat)));
      when.textContent = isBusy(chat) ? 'now' : ago(chat.updated_at);
      const line = [lineText(chat)].flat();
      const words = line.map(piece => piece.textContent ?? piece).join('');
      if (isNew(now, words)) now.replaceChildren(...line);
      now.title = words;
      if (isNew(step, next ? `${next[0]}, ${next[1]}` : '')) step.replaceChildren(...(next ? [stepButton(next[0], next[1])] : []));
      const file = next && madeFiles().find(item => item.chat_id === id && item.kind !== 'page');
      if (isNew(picture, file ? file.id : '')) {
        picture.replaceChildren(...(file ? [h('button', { type: 'button', title: file.name, 'aria-label': `Open ${file.name}`, onclick: () => openFile(file) }, filePreview(file, true))] : []));
      }
    },
  };
}

// ── What the user can do with a thread ──

function threadMenuButton(id) {
  return h('button', {
    type: 'button', class: 'projects-more', title: 'Thread actions', 'aria-label': 'Thread actions', 'aria-haspopup': 'menu',
    onclick: event => {
      const chat = chatById(id);
      const canClose = !isOpen(chat) && chat.pull?.number > 0 && !['closed', 'merged'].includes(chat.pull.state);
      popMenu(event, [
        isResolved(chat) ? ['Reopen', () => resolveThread(chat, false)] : !isBusy(chat) && ['Move to Finished', () => resolveThread(chat, true)],
        ['Rename', () => renameThread(chat)],
        _project.commands.on && _project.commands.home && !_project.commands.home_always && !isArchived() && (chat.home_always
          ? ['Ask again for home network and keys', () => attempt(() => allowHome(chat, false))]
          : ['Always allow home network and keys', () => attempt(() => allowHome(chat, true))]),
        canClose && ['Close the pull request', () => closePull(chat)],
        ['Delete', () => deleteThread(chat), true],
      ]);
    },
  }, icon('more', 16));
}

async function resolveThread(chat, resolved) {
  const done = await attempt(() => api(`/chats/${chat.id}`, 'PATCH', { resolved }));
  if (!done) return;
  if (!resolved) {
    delete _read.cleared[chat.id];
    markSeen(done);
  }
  if (_tab === 'thread' && resolved) show('threads');
  await attempt(refresh);
}

async function renameThread(chat) {
  const title = (await uiModule.styledPrompt('', { title: 'Rename thread', defaultValue: chat.title, confirmText: 'Rename' }))?.trim();
  if (!title || title === chat.title) return;
  await attempt(() => api(`/chats/${chat.id}`, 'PATCH', { title }));
  await attempt(refresh);
}

async function deleteThread(chat) {
  const sent = chat.pull?.number > 0;
  const yes = await confirmLines([
    'The thread and its messages disappear from Odysseus. This cannot be undone.',
    isBusy(chat) && 'It is still working. That work stops.',
    chat.has_changes && !sent && `Its work (${changeText(chat)}) is not merged. That work is lost.`,
    sent && !['merged', 'closed'].includes(chat.pull.state) && `Pull request #${chat.pull.number} on GitHub stays open, but Odysseus no longer follows it.`,
    chat.status === 'merged' && `What was merged stays in ${codeOf(chat).base_branch}.`,
  ], { title: `Delete ${chat.title}?`, confirmText: 'Delete thread', danger: true });
  if (!yes || !await attempt(() => api(`/chats/${chat.id}`, 'DELETE'))) return;
  delete _drafts[chat.id];
  delete _draftPictures[chat.id];
  if (_threadPane?.chatId === chat.id) {
    if (_tab === 'thread') _tab = 'threads';
    _threadPane = null;
  }
  await attempt(refresh);
  renderAll();
}

// ── One thread ──

async function openThread(id, view = 'chat') {
  if (!chatById(id)) await refresh();
  if (_threadPane?.chatId !== id) _threadPane = new ChatPane(id, 'Give this thread a new instruction');
  _threadPane.view = view;
  show('thread');
  seeOpenThread();
  _mainPane.render();
  await _threadPane.load(true);
}

function modelSelect(endpointId, model, emptyLabel, props = {}) {
  const value = endpointId ? JSON.stringify([endpointId, model]) : '';
  const option = (key, label) => h('option', { value: key, selected: key === value }, label);
  return h('select', { class: 'projects-field-input', ...props },
    option('', emptyLabel),
    value && !findModel(endpointId, model) && option(value, `${model} (not available now)`),
    Object.entries(PLACES).map(([where, { group }]) => {
      const items = _models.filter(item => item.where === where);
      return items.length > 0 && h('optgroup', { label: group },
        items.map(item => option(JSON.stringify([item.endpoint_id, item.model]), `${item.shown || item.model} (${item.endpoint})`)));
    }));
}

// Says below the choice what a cloud model means.
function withModelNote(select, inherited = ['', '']) {
  const note = h('small', { class: 'projects-model-note', role: 'status' });
  const look = () => {
    const chosen = readModel(select);
    note.textContent = PLACES[findModel(...(chosen[1] ? chosen : inherited))?.where]?.note || '';
    note.hidden = !note.textContent;
  };
  select.addEventListener('change', look);
  look();
  return [select, note];
}

const findModel = (endpointId, model) => _models.find(item => item.endpoint_id === endpointId && item.model === model);
const readModel = select => (select.value ? JSON.parse(select.value) : ['', '']);

function renderThread(body) {
  body.className = 'projects-body is-thread';
  body.replaceChildren(h('div', { 'data-part': 'thread-head' }), h('div', { class: 'projects-thread-body' }, _threadPane.node));
  renderThreadHead();
}

function viewThread(view) {
  _threadPane.view = view;
  renderThreadHead();
}

// The views that have something to show, each with a number where that helps.
function viewsOf(chat, current) {
  const { pull, done_check: done } = chat;
  const numbers = {
    chat: '', done: done && countText(done).replace(' proven', ''), changes: chat.has_changes && (changeText(chat).split(', ')[1] || ''),
    tests: pull?.checks.length > 0 && greenText(pull), time: '',
  };
  return Object.entries(numbers).filter(([name, number]) => typeof number === 'string' || name === current);
}

function headText(chat) {
  const { state, note } = chat.pull || {};
  return sentences(capital([isResolved(chat) && 'finished', stateText(chat)].filter(Boolean).join(', ')),
    !isOpen(chat) && ['testing', 'landing', 'red'].includes(state) && note);
}

// Where the user said that commands always may use the home network and the keys: 'thread', 'project' or nothing.
function homeAlways(chat) {
  const { home, home_always: inProject } = _project.commands;
  return !home ? '' : inProject ? 'project' : chat.home_always ? 'thread' : '';
}

function homeLabels(chat) {
  const always = homeAlways(chat);
  return [
    chat.after_home && h('span', { class: 'projects-home-label', title: 'It could know a key, so it cannot send anything out by itself any more' }, 'Used your home network, no internet any more'),
    always && h('span', { class: 'projects-home-label is-open' }, `Home network always allowed in this ${always}`,
      always === 'thread' && !isArchived() && h('button', { type: 'button', onclick: () => attempt(() => allowHome(chat, false)) }, 'Ask again')),
  ];
}

async function allowHome(chat, always) {
  if (always && !await confirmLines([
    'This thread then uses your home network and keys without asking.', 'A thread can do everything that a key allows.',
  ], { title: `Always allow this for ${chat.title}?`, confirmText: 'Always allow' })) return;
  await api(`/chats/${chat.id}`, 'PATCH', { home_always: always });
  await refresh();
}

function renderThreadHead() {
  const head = part('thread-head');
  const chat = chatById(_threadPane.chatId);
  if (!head || !chat) return;
  timeView.refresh(chat, isBusy(chat));
  renderThreadLine(chat);
  const { view } = _threadPane;
  const state = JSON.stringify([view, isArchived(), isResolved(chat), chat.title, chat.status, chat.error, chat.summary, Boolean(chat.memory), chat.question,
    chat.has_changes, chat.change_count, chat.head_commit, chat.pull, chat.done_check, _project.folders, chat.after_home, homeAlways(chat)]);
  if (head.dataset.state === state) return;
  head.dataset.state = state;
  const focused = head.contains(document.activeElement) && document.activeElement.dataset.view;
  head.replaceChildren(
    h('div', { class: 'projects-thread-title' }, iconButton('Back to all threads', 'back', () => show('threads')),
      h('div', {}, h('h2', { title: chat.title }, chat.title), h('div', { class: 'projects-thread-meta' }, stateMark(chat, 14),
        h('span', {}, headText(chat)),
        chat.pull?.number > 0 && h('a', { href: chat.pull.url, target: '_blank', rel: 'noopener noreferrer', title: `Into ${codeOf(chat).base_branch}` }, `Pull request #${chat.pull.number}`),
        _project.folders.length > 1 && h('span', { title: codeOf(chat).repo_path }, `in ${codeOf(chat).name}`),
        homeLabels(chat))),
      threadMenuButton(chat.id)),
    h('div', { class: 'projects-views', role: 'tablist' }, viewsOf(chat, view).map(([name, number]) => h('button', {
      type: 'button', role: 'tab', class: `projects-view-tab${name === view ? ' is-active' : ''}`, 'aria-selected': String(name === view), 'data-view': name,
      onclick: () => viewThread(name),
    }, VIEWS[name], number && h('small', {}, number)))));
  if (focused) head.querySelector(`[data-view="${focused}"]`)?.focus();
  renderThreadView(chat);
  renderNext(chat);
}

// The views take turns in the same place. The field for a message stays below them.
function renderThreadView(chat) {
  const { view, scroller, other } = _threadPane;
  scroller.hidden = view !== 'chat';
  other.hidden = view === 'chat';
  // Drawn again only when what it shows is new, so nothing jumps while someone reads.
  const shows = JSON.stringify([view, { done: [chat.done_check, isBusy(chat)], changes: chat.head_commit, tests: chat.pull?.checks }[view]]);
  if (other.dataset.shows === shows) return;
  other.dataset.shows = shows;
  if (other.dataset.view !== view) {
    other.dataset.view = view;
    other.replaceChildren();
    other.scrollTop = 0;
  }
  _threadPane.shownCommit = '';
  if (view === 'changes') attempt(() => renderChanges(_threadPane));
  else if (view === 'done') other.replaceChildren(doneCheck.panel(chat, workerName(chat), isBusy(chat)) || '');
  else if (view === 'tests') other.replaceChildren(testList(chat.pull));
  else if (view === 'time') other.replaceChildren(timeView.panel(chat));
}

// One block above the field for a message says what the thread needs from the user. Its first button is what most likely comes next.
function renderNext(chat) {
  const { next: place, view, shownCommit } = _threadPane;
  const { pull } = chat;
  const isFree = !isOpen(chat) && !isArchived();
  const problem = isFree && pull?.problem;
  const canMerge = isFree && chat.has_changes && (pull ? pull.can_merge : !needsPull(chat));
  const retry = isFree && problem !== 'folder' && (pull ? pull.can_retry && pullWords(pull).retry : needsPull(chat) && 'Open a pull request');
  const buttons = [
    isAsking(chat) && view !== 'chat' && button('Answer', () => viewThread('chat')),
    problem === 'login' && signInButton(),
    problem === 'changed' && h('a', { class: 'projects-btn', href: pull.url, target: '_blank', rel: 'noopener noreferrer' }, 'Open on GitHub'),
    isFree && hasStopped(chat) && button(chat.status === 'error' ? 'Try again' : 'Go on', () => attempt(() => goOn(chat))),
    canMerge && (view === 'changes' ? button('Merge', () => attempt(() => mergeThread(chat.id)), { symbol: 'merge', disabled: !shownCommit })
      : button('Look and merge', () => viewThread('changes'))),
    problem === 'home' && view !== 'changes' ? button('Look and send', () => viewThread('changes')) :
      retry && button(retry, () => pullAction(chat, 'retry', shownCommit), { disabled: problem === 'home' && !shownCommit }),
  ].filter(Boolean);
  buttons[0]?.classList.add('is-main');
  place.hidden = !buttons.length && problem !== 'folder';
  place.className = `projects-next is-${markKind(chat)[1]}`;
  place.replaceChildren(...(place.hidden ? [] : [
    h('div', { class: 'projects-next-line' }, stateMark(chat, 18), h('span', {}, lineText(chat)), h('span', { class: 'projects-next-buttons' }, buttons)),
    pull?.state === 'failed' && pull.failure && h('pre', { class: 'projects-diff projects-failure', tabIndex: 0 }, pull.failure),
    problem === 'folder' && ownWorkPanel(codeOf(chat)),
  ].filter(Boolean)));
}

// The model of the thread stands where the model of the main chat stands.
function renderThreadLine(chat) {
  const line = _threadPane.modeLine;
  const { thread_endpoint_id: endpointId, thread_model: model, thread_thinking: thinking } = _project;
  const state = JSON.stringify([chat.endpoint_id, chat.model, chat.thinking, endpointId, model, thinking, _models, isBusy(chat), isArchived(), _project.commands.on, _project.commands.mode]);
  if (line.dataset.state === state) return;
  line.dataset.state = state;
  const select = modelSelect(chat.endpoint_id, chat.model, model ? `${findModel(endpointId, model)?.shown || model}, from the project` : 'No model chosen', {
    disabled: isBusy(chat) || isArchived(), 'aria-label': 'Model of this thread', title: 'Model of this thread',
    onchange: () => attempt(async () => {
      const [endpoint_id, chosen] = readModel(select);
      delete line.dataset.state; // also when it was refused, so the line shows the model that it keeps
      try {
        await api(`/chats/${chat.id}`, 'PATCH', { endpoint_id, model: chosen });
      } finally {
        await refresh();
      }
    }),
  });
  line.replaceChildren(...[select, effortButton(chat), modeButton()].filter(Boolean));
}

function effortButton(chat) {
  const levels = effort.known(chat.endpoint_id || _project.thread_endpoint_id, chat.model || _project.thread_model);
  return levels && effort.button(levels, chat.thinking, thinking => attempt(async () => {
    await api(`/chats/${chat.id}`, 'PATCH', { thinking });
    await refresh();
  }), { inherited: levelOf(levels, _project.thread_thinking), label: 'Effort of this thread', disabled: isBusy(chat) || isArchived() });
}

function workerName(chat) {
  const id = chat.done_check?.finishing ? _project.thread_endpoint_id : chat.endpoint_id || _project.thread_endpoint_id;
  const model = (!chat.done_check?.finishing && chat.model) || _project.thread_model;
  return (findModel(id, model)?.shown || model).split('/').pop().split('-')[0] || 'the thread';
}

const countedTests = pull => pull.checks.filter(check => check.counts);
const greenText = pull => `${countedTests(pull).filter(check => ['ok', 'skip'].includes(check.state)).length} of ${countedTests(pull).length}`;
const TEST_WORDS = { wait: 'running', ok: 'green', skip: 'skipped' };

function testList(pull) {
  const order = check => (check.counts ? { red: 0, wait: 1 }[check.state] ?? 2 : 3);
  return h('ul', { class: 'projects-checks' }, [...pull.checks].sort((a, b) => order(a) - order(b)).map(check => {
    const [mark, kind] = CHECK_MARKS[check.state];
    return h('li', { class: check.counts ? kind : '' },
      h('span', { class: 'projects-check-mark', 'aria-hidden': 'true' }, mark), h('span', {}, check.name),
      h('span', { class: 'projects-muted' }, check.counts ? TEST_WORDS[check.state] || [check.note, 'failed'].filter(Boolean).join(' ') : 'does not count'));
  }));
}

async function pullAction(chat, action, shownCommit = '') {
  await attempt(() => api(`/chats/${chat.id}/pull-request`, 'POST', { action, head_commit: shownCommit }));
  await attempt(refresh);
}

async function closePull(chat) {
  const yes = await uiModule.styledConfirm(`Close pull request #${chat.pull.number}? The work of this thread is kept.`,
    { title: 'Close pull request', confirmText: 'Close' });
  if (yes) await pullAction(chat, 'close');
}

export function diffNode(diff) {
  return h('pre', { class: 'projects-diff' }, diff.split('\n').map(line => {
    let kind = '';
    if (line.startsWith('diff --git')) kind = 'is-file';
    else if (line.startsWith('@@')) kind = 'is-hunk';
    else if (line.startsWith('+') && !line.startsWith('+++ ')) kind = 'is-added';
    else if (line.startsWith('-') && !line.startsWith('--- ')) kind = 'is-removed';
    return h('span', { class: kind }, `${line}\n`);
  }));
}

async function renderChanges(pane) {
  const changes = await api(`/chats/${pane.chatId}/changes`);
  if (pane !== _threadPane || pane.view !== 'changes') return;
  // Merging, and sending after the home network was used, approve exactly the version that is on the screen.
  pane.shownCommit = changes.head_commit;
  renderNext(chatById(pane.chatId));
  if (!changes.files.length) {
    pane.other.replaceChildren(h('div', { class: 'projects-empty' }, 'There are no changes to merge.'));
    return;
  }
  const parts = changes.diff.split(/^(?=diff --git )/m);
  pane.other.replaceChildren(h('div', { class: 'projects-changes' },
    changes.truncated && h('div', { class: 'is-error' }, 'This change is too large to show completely.'),
    changes.files.map((file, index) => changedFile(file, parts[index]))));
}

function changedFile(file, part = '') {
  const start = part.indexOf('\n@@');
  const head = start < 0 ? part : part.slice(0, start);
  const what = head.includes('\nnew file') ? 'new' : head.includes('\ndeleted file') ? 'deleted' : '';
  return h('details', { class: 'projects-file', open: true },
    h('summary', {}, icon('right', 14), h('strong', {}, file.path), what && h('small', {}, what),
      // git gives a dash for a file that is not text
      file.added !== '-' && h('span', {}, h('span', { class: 'is-plus' }, `+${file.added}`), ' ', h('span', { class: 'is-minus' }, `-${file.removed}`))),
    start < 0 ? h('p', { class: 'projects-muted' }, part.includes('\nBinary files') ? 'Not a text file' : part ? 'No text to show' : 'Too large to show')
      : diffNode(part.slice(start + 1).trimEnd()));
}

async function mergeThread(id) {
  const commit = _threadPane.shownCommit;
  if (!commit) return;
  const chat = chatById(id);
  const branch = codeOf(chat).base_branch;
  const yes = await uiModule.styledConfirm(
    `Merge "${chat.title}" (${changeText(chat)}) into ${branch}${_project.folders.length > 1 ? ` of ${codeOf(chat).name}` : ''}${chat.pull ? ' on GitHub' : ''}?`, { title: 'Merge thread', confirmText: 'Merge' });
  if (!yes) return;
  try {
    const done = await api(`/chats/${id}/merge`, 'POST', { head_commit: commit });
    uiModule.showToast(done.commit ? `Merged into ${branch}`
      : `The tests run once more with the newest ${branch}. Then it merges by itself.`);
    if (_threadPane?.chatId === id) _threadPane.view = 'chat';
  } finally {
    await refresh();
    if (_tab === 'thread') renderAll();
  }
}

// ── Pictures and pages ──

function forgetFiles() {
  for (const item of _content.values()) item.then(value => value.url && URL.revokeObjectURL(value.url), () => {});
  _content = new Map();
}

function fileContent(file) {
  if (!_content.has(file.id)) {
    const loading = request(`/files/${file.id}`).then(async response => {
      if (file.kind === 'page') return { text: await response.text() };
      const type = IMAGE_TYPES[file.name.split('.').pop().toLowerCase()];
      return { url: URL.createObjectURL(new Blob([await response.arrayBuffer()], { type })) };
    });
    loading.catch(() => _content.delete(file.id));
    _content.set(file.id, loading);
  }
  return _content.get(file.id);
}

// Only decides if the button is there. Without that button no script runs, whatever is in the page.
const HAS_SCRIPTS = /<script|\son\w+\s*=|javascript:/i;

function pageFrame(file, scripts) {
  const frame = h('iframe', { title: file.name, referrerPolicy: 'no-referrer' });
  frame.setAttribute('sandbox', scripts ? 'allow-scripts' : '');
  frame.src = `${window.location.origin}/api/tools/project-pages/${file.id}/render${scripts ? '?scripts=1' : ''}`;
  return frame;
}

function scriptBar(file, holder) {
  const isClosed = chatById(file.chat_id)?.after_home;
  const bar = h('div', { class: 'projects-page-bar' }, h('span', {}, isClosed
    ? 'Scripts stay off in this page, because its thread used your home network and keys.'
    : 'Scripts are off in this page. With scripts it can send what it shows to the internet.'),
  !isClosed && button('Run scripts', () => {
    holder.replaceChildren(pageFrame(file, true));
    bar.replaceChildren(h('span', {}, 'Scripts are on until you close this page.'));
  }));
  return bar;
}

function filePreview(file, small) {
  const holder = h('span', { class: `projects-preview is-${file.kind === 'page' ? 'page' : 'image'}${small ? ' is-small' : ''}` });
  if (file.kind === 'page' && !small) {
    holder.append(pageFrame(file, false));
    fileContent(file).then(({ text }) => HAS_SCRIPTS.test(text) && holder.before(scriptBar(file, holder)), () => {});
    return holder;
  }
  fileContent(file).then(({ url, text }) => {
    if (url) holder.append(h('img', { src: url, alt: file.name }));
    else {
      const frame = h('iframe', { title: file.name, tabIndex: -1, referrerPolicy: 'no-referrer' });
      frame.setAttribute('sandbox', '');
      frame.srcdoc = `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${PAGE_RULES}">${text}`;
      holder.append(frame);
    }
  }, () => holder.append('Could not load this file'));
  return holder;
}

function fileCard(file) {
  return h('button', { type: 'button', class: 'projects-card', title: file.name, onclick: () => openFile(file) },
    filePreview(file, true),
    h('span', { class: 'projects-card-name' }, h('span', {}, file.name), h('span', { class: 'projects-muted' }, ago(file.created_at))));
}

function renderFiles() {
  const made = madeFiles();
  const sent = _files.filter(file => file.kind === 'sent');
  const group = (title, files) => files.length > 0 && h('section', { class: 'projects-files' },
    h('div', { class: 'projects-files-head' }, h('h3', {}, `${title}, ${files.length}`)),
    h('div', { class: 'projects-strip' }, files.map(file => fileCard(file))));
  part('body').replaceChildren(...[
    added.section(_project.id, _documents, _openFolders, refresh),
    group('Made by threads', made), group('Pictures that you sent', sent),
    !made.length && h('p', { class: 'projects-muted' }, 'Pictures and pages that a thread makes appear here too.'),
  ].filter(Boolean));
}

function renderSchedules(onlyWhenNew = false) {
  plans.render(part('body'), _project.id, _schedules, refresh, onlyWhenNew);
}

// The dashboard has no place next to the chat for a file, so it lies over the page.
function openFileOver(file) {
  const over = h('dialog', { class: 'dash-file', 'aria-label': file.name, onclose: () => over.remove(), onclick: event => event.target === over && over.close() },
    h('header', {}, h('h2', {}, file.name), h('a', { class: 'projects-btn', href: `${API}/files/${file.id}`, download: file.name }, 'Download'),
      iconButton('Close', 'close', () => over.close())),
    filePreview(file, false));
  _view.append(over);
  over.showModal();
}

function openFile(file) {
  if (_isHome) {
    openFileOver(file);
    return;
  }
  const from = _tab;
  leaveList();
  _tab = 'file';
  renderTabs();
  const chat = chatById(file.chat_id);
  part('body').className = 'projects-body is-thread';
  part('body').replaceChildren(
    h('div', { class: 'projects-thread-title' }, iconButton('Back', 'back', () => show(from)), h('h2', {}, file.name),
      h('span', { class: 'projects-actions' },
        chat?.kind === 'thread' && button('Open thread', () => attempt(() => openThread(chat.id))),
        h('a', { class: 'projects-btn', href: `${API}/files/${file.id}`, download: file.name }, 'Download'))),
    filePreview(file, false));
}

// ── Log ──

function logText(event) {
  const data = event.data;
  if (event.kind === 'model') return `step ${data.step}, ${data.seconds}s, ${data.tokens_in ?? '?'} in, ${data.tokens_out ?? '?'} out ${data.error || ''}`;
  if (event.kind === 'tool') return `${data.name} ${data.arguments}`;
  return data.error || data.text || data.reason || [data.note, (data.commit || '').slice(0, 10)].filter(Boolean).join(' ');
}

async function renderMemory(onlyWhenNew = false) {
  const body = part('body');
  const id = _project.id;
  const { notes, skills } = await api(`/projects/${id}/memory`);
  if (_tab !== 'memory' || _project?.id !== id) return;
  const shown = JSON.stringify([id, notes, skills]);
  if (onlyWhenNew && body.dataset.memory === shown) return;
  body.dataset.memory = shown;
  const change = (path, method, data) => attempt(async () => {
    try {
      await api(`/projects/${id}${path}`, method, data);
    } finally {
      await renderMemory();
    }
  });
  const edit = async note => {
    const text = (await uiModule.styledPrompt('', { title: 'Change this note', defaultValue: note.text, confirmText: 'Save' }))?.trim();
    if (text && text !== note.text) await change(`/memory/${note.id}`, 'PUT', { text });
  };
  const add = body.querySelector('.projects-memory-add') || h('form', {
    class: 'projects-memory-add',
    onsubmit: event => {
      event.preventDefault();
      const input = add.querySelector('input');
      const text = input.value.trim();
      if (text) attempt(async () => {
        await api(`/projects/${_project.id}/memory`, 'POST', { text });
        input.value = '';
        await renderMemory();
      });
    },
  }, textInput('', { placeholder: 'Add a note', 'aria-label': 'Add a note', maxLength: 300 }), h('button', { type: 'submit', class: 'projects-btn' }, 'Add'));
  const typing = add.contains(document.activeElement);
  body.replaceChildren(h('div', { class: 'projects-memory' },
    h('section', {}, h('h2', {}, 'Memory'),
      h('p', { class: 'projects-field' }, 'Every chat of this project reads these notes. Threads add to them when they learn something that is still useful later.'),
      notes.map(note => h('div', { class: 'projects-memory-row' },
        h('div', {}, note.text, h('small', {}, `${note.source}, ${new Date(note.created_at * 1000).toLocaleDateString([], { day: 'numeric', month: 'short' })}`)),
        iconButton('Change this note', 'pencil', () => edit(note)),
        iconButton('Delete this note', 'close', () => change(`/memory/${note.id}`, 'DELETE')))), add),
    h('section', {}, h('h2', {}, 'Skills'),
      h('p', { class: 'projects-field' }, 'Choose which skills of Odysseus the chats of this project can use. They read a skill only when it fits the task.'),
      skills.length ? skills.map(skill => h('label', { class: 'projects-memory-row' },
        h('div', {}, skill.name, h('small', {}, skill.description)),
        toggle(skill.name, skill.on, event => change('/skills', 'PUT', { name: skill.name, on: event.target.checked }))))
        : h('div', { class: 'projects-muted' }, 'There are no approved skills yet. Add them under Skills in the sidebar.'))));
  if (typing) add.querySelector('input').focus();
}

async function renderLog(onlyWhenNew = false) {
  const body = part('body');
  const { events } = await api(`/projects/${_project.id}/log`);
  if (_tab !== 'log') return;
  const first = String(events[0]?.id || '');
  if (onlyWhenNew && body.dataset.log === first) return;
  body.dataset.log = first;
  const opened = new Set([...body.querySelectorAll('details[open]')].map(node => node.dataset.id));
  const titles = new Map(_chats.map(item => [item.id, item.title]));
  body.replaceChildren(events.length ? h('div', { class: 'projects-log' }, events.map(event => {
    const row = h('details', { class: event.ok ? '' : 'is-failed' },
      h('summary', {},
        h('time', {}, new Date(event.created_at * 1000).toLocaleTimeString()),
        h('strong', {}, LOG_LABELS[event.kind] || event.kind),
        h('span', { class: 'projects-log-text' }, logText(event)),
        h('span', { class: 'projects-muted' }, titles.get(event.chat_id) || '')),
      h('pre', {}, JSON.stringify(event.data, null, 2)));
    row.dataset.id = String(event.id);
    row.open = opened.has(row.dataset.id);
    return row;
  })) : h('div', { class: 'projects-empty' }, 'Nothing in the log yet.'));
}

// ── Forms ──

const field = (label, input) => h('label', { class: 'projects-field' }, h('span', {}, label), input);
const textInput = (value, options = {}) => h('input', { type: 'text', class: 'projects-field-input', value, ...options });
const textArea = (value, rows, options = {}) => h('textarea', { class: 'projects-field-input', rows, value, ...options });

function form(body, title, fields, buttonText, onsubmit, busyText = () => buttonText) {
  const submit = h('button', { type: 'submit', class: 'projects-btn is-main' }, buttonText);
  body.replaceChildren(h('form', {
    class: 'projects-form',
    onsubmit: async event => {
      event.preventDefault();
      submit.disabled = true;
      submit.textContent = busyText();
      await attempt(onsubmit);
      submit.disabled = false;
      submit.textContent = buttonText;
    },
  }, h('h2', {}, title), fields, h('div', {}, submit)));
}

function noModels() {
  return _models.length ? null : h('div', { class: 'is-error' }, 'No model found. Add one in the settings of Odysseus first, under Add Models.');
}

// A field for a repository, and the choice of its branch as soon as there is one.
function repoWithBranch(value, isRepo, attrs, hint = '') {
  const branch = h('select', { class: 'projects-field-input' });
  const target = h('div', { class: 'projects-muted', 'aria-live': 'polite' });
  const cloning = h('div', { class: 'projects-clone', hidden: true }, field('Branch', branch), target);
  let waiting = null;
  let asked = null;
  const look = async () => {
    const link = repo.value.trim();
    cloning.hidden = !isRepo(link) && !hint;
    if (link === asked) return;
    asked = link;
    branch.replaceChildren();
    branch.disabled = true;
    target.className = 'projects-muted';
    target.textContent = hint;
    if (!isRepo(link)) return;
    target.textContent = 'Looking at GitHub';
    try {
      const found = await api(`/github/branches?repo=${encodeURIComponent(link)}`);
      if (link !== asked) return;
      branch.replaceChildren(...found.branches.map(item => h('option', { value: item, selected: item === found.default }, item)));
      branch.disabled = false;
      target.textContent = found.exists ? `Uses the folder ${found.folder}` : `Odysseus clones ${found.repo} into ${found.folder}`;
    } catch (error) {
      if (link !== asked) return;
      asked = null;
      target.className = 'is-error';
      target.textContent = error.message;
    }
  };
  const repo = textInput(value, {
    ...attrs, spellcheck: false, onchange: look,
    oninput: () => {
      clearTimeout(waiting);
      waiting = setTimeout(look, 600);
    },
  });
  if (value || hint) look();
  return { repo, cloning, chosen: () => (isRepo(repo.value.trim()) ? branch.value : '') };
}

const isLink = text => /^(https?:\/\/|git@)?(www\.)?github\.com[/:]/i.test(text);

function renderNewProject(body) {
  const name = textInput('', { required: true, maxLength: 80 });
  const goal = textArea('', 3, { maxLength: 4000 });
  const { repo, cloning, chosen } = repoWithBranch('', isLink, { placeholder: 'Empty: Odysseus makes a new folder' });
  const model = modelSelect('', '', 'Choose later');
  const own = _models.filter(item => item.where === 'local');
  if (own.length === 1) model.value = JSON.stringify([own[0].endpoint_id, own[0].model]);
  form(body, 'New project', [noModels(), field('Name', name), field('What do you want to work on? (optional)', goal), field('Code folder or GitHub link', repo), cloning, field('Model of the main chat and the threads', withModelNote(model))],
    'Create project', async () => {
      const [endpoint_id, modelName] = readModel(model);
      const project = await api('/projects', 'POST', { name: name.value, goal: goal.value, repo_path: repo.value, branch: chosen(), endpoint_id, model: modelName });
      await loadProjects();
      await openProject(project.id);
    }, () => (isLink(repo.value.trim()) ? 'Cloning…' : 'Create project'));
  name.focus();
}

function renderNewThread(body) {
  const title = textInput('', { required: true, maxLength: 80 });
  const task = textArea('', 8, { required: true });
  const tray = new PictureTray();
  tray.listen(task);
  const model = modelSelect('', '', `${_project.thread_model || 'none chosen'}, from the project`);
  const folders = openFolders();
  const code = h('select', { class: 'projects-field-input' }, folders.map(item => h('option', { value: item.id }, item.name)));
  form(body, 'New thread', [field('Title', title), folders.length > 1 && field('Code', code), field('Task', task), tray.node, field('Model', withModelNote(model, [_project.thread_endpoint_id, _project.thread_model]))], 'Start thread', async () => {
    const [endpoint_id, modelName] = readModel(model);
    const chat = await api(`/projects/${_project.id}/threads`, 'POST',
      { title: title.value, task: task.value, endpoint_id, model: modelName, folder: code.value, pictures: tray.sent() });
    _chats.push(chat);
    await openThread(chat.id);
  });
  title.focus();
}

function renderSettings(body) {
  const name = textInput(_project.name, { required: true, maxLength: 80 });
  const main = modelSelect(_project.main_endpoint_id, _project.main_model, 'None', { 'aria-label': 'Model of the main chat' });
  const thread = modelSelect(_project.thread_endpoint_id, _project.thread_model, 'None', { 'aria-label': 'Model of the threads' });
  const mainEffort = effort.beside(main, _project.main_thinking, { label: 'Effort of the main chat', modelOf: () => readModel(main) });
  const threadEffort = effort.beside(thread, _project.thread_thinking, { label: 'Effort of the threads', modelOf: () => readModel(thread) });
  const withEffort = (label, select, row) => h('div', { class: 'projects-field' }, h('span', {}, label), row, withModelNote(select)[1]);
  const goal = textArea(_project.goal, 3, { maxLength: 4000 });
  const instructions = textArea(_project.instructions, 4, { maxLength: 12000 });
  const overview = textArea(_project.overview, 8, { maxLength: 12000 });
  form(body, 'General', [
    noModels(), field('Name', name), field('Goal', goal),
    withEffort('Model of the main chat', main, mainEffort.row), withEffort('Model of the threads', thread, threadEffort.row),
    h('small', { class: 'projects-muted' }, 'Higher effort thinks longer. With Claude it uses more of your plan, with an API model it costs more. A thread follows this, unless you choose another effort in the thread.'),
    field('Instructions for every chat', instructions), field('Decisions and current state', overview),
  ], 'Save', async () => {
    const [main_endpoint_id, main_model] = readModel(main);
    const [thread_endpoint_id, thread_model] = readModel(thread);
    _project = await api(`/projects/${_project.id}`, 'PATCH', {
      name: name.value, main_endpoint_id, main_model, thread_endpoint_id, thread_model,
      main_thinking: mainEffort.value(), thread_thinking: threadEffort.value(), goal: goal.value,
      instructions: instructions.value, overview: overview.value,
    });
    uiModule.showToast('Project saved');
    renderModelLine();
    await loadProjects();
  });
  const own = _project.id;
  const rules = h('section', { class: 'projects-form projects-github', 'data-part': 'rules' });
  commandSettings(rules);
  const pageCheck = h('section', { class: 'projects-form projects-github', 'data-part': 'page-check' });
  pageCheckSettings(pageCheck);
  const finished = h('section', { class: 'projects-form projects-github' });
  doneCheck.settings(finished, _project, { name: _checker, model: _models.find(item => item.where === 'subscription' && item.shown === _checker) }, modelSelect, readModel, async fields => {
    const project = await api(`/projects/${own}`, 'PATCH', fields);
    if (_project?.id === own) _project = project;
    uiModule.showToast('Project saved');
  });
  const allowed = h('section', { class: 'projects-form projects-github' });
  connections.settings(allowed, own);
  const others = h('section', { class: 'projects-form projects-github' });
  projectMessages.settings(others, own);
  const code = h('section', { class: 'projects-form projects-github', 'data-part': 'folders' });
  const parts = [['General', [body.firstElementChild]], ['Code and GitHub', [code, h('div', { 'data-part': 'github' })]], ['Finished work', [finished]],
    ['Commands', [rules, pageCheck]], ['Connections', [allowed, others]]];
  const page = h('div', { class: 'projects-settings-page' }, parts.map(([, nodes]) => h('div', {}, nodes)));
  const menu = h('nav', { class: 'projects-settings-menu', 'aria-label': 'Settings' }, parts.map(([name], index) => h('button', { type: 'button', onclick: () => open(index) }, name)));
  const open = index => {
    _settings = index;
    [...page.children].forEach((node, at) => { node.hidden = at !== index; });
    [...menu.children].forEach((node, at) => node.setAttribute('aria-current', String(at === index)));
    body.scrollTop = 0;
  };
  body.replaceChildren(h('div', { class: 'projects-settings' }, menu, page));
  open(_settings);
  renderFolders(code);
  renderGithubs();
}

// The code folders of the project. A thread works in one of them.
function renderFolders(section) {
  const id = _project.id;
  const change = async (path, method, body, done) => {
    const project = await attempt(() => api(`/projects/${id}/folders${path}`, method, body));
    if (!project || _project?.id !== id) return;
    _project = project;
    uiModule.showToast(done);
    renderModelLine();
    if (!section.isConnected) return;
    renderFolders(section);
    renderGithubs();
  };
  const remove = async code => {
    const busy = _chats.some(chat => chat.folder === code.id && isOpen(chat));
    const yes = await confirmLines(['The folder itself and everything on GitHub stay. New threads can no longer work in it.',
      busy && 'Threads that already work in it can finish.'], { title: `Remove ${code.name} from this project?`, confirmText: 'Remove' });
    if (yes) change(`/${code.id}`, 'DELETE', undefined, `${code.name} is removed from this project`);
  };
  const { repo, cloning, chosen } = repoWithBranch('', isLink, {
    placeholder: 'Folder or GitHub link', 'aria-label': 'Folder or GitHub link', required: true, maxLength: 1000 });
  const add = h('button', { type: 'submit', class: 'projects-btn' }, 'Add');
  section.replaceChildren(h('h2', {}, 'Code folders'),
    h('div', { class: 'projects-field' }, 'A thread works in one of these folders. The main chat chooses which one fits the task.'),
    h('ul', { class: 'projects-code-folders' }, openFolders().map(code => h('li', {},
      h('div', {}, code.name, h('small', {}, `${code.repo_path}, branch ${code.base_branch}`)),
      code.id ? h('button', { type: 'button', class: 'projects-icon-btn', title: 'Remove', 'aria-label': `Remove ${code.name}`, onclick: () => remove(code) }, '✕')
        : openFolders().length > 1 && h('span', { class: 'projects-muted', title: 'Scheduled tasks work in this folder' }, 'First choice')))),
    h('form', {
      class: 'projects-form',
      onsubmit: async event => {
        event.preventDefault();
        add.disabled = true;
        add.textContent = isLink(repo.value.trim()) ? 'Cloning…' : 'Add';
        await change('', 'POST', { repo_path: repo.value, branch: chosen() }, 'The code folder is added');
        add.disabled = false;
        add.textContent = 'Add';
      },
    }, h('div', { class: 'projects-memory-add' }, repo, add), cloning));
}

function renderGithubs() {
  part('github')?.replaceChildren(...openFolders().map(code => {
    const section = h('section', { class: 'projects-form projects-github' });
    renderGithub(section, code);
    return section;
  }));
}

function toggle(label, checked, onchange) {
  return h('input', { type: 'checkbox', role: 'switch', class: 'projects-switch', checked, 'aria-label': label, onchange });
}

async function changeGithub(section, folder, path, method, body, done = '', onFail = null) {
  const id = _project.id;
  const project = await attempt(() => api(`/projects/${id}${path}?folder=${folder}`, method, body));
  if (_project?.id !== id) return;
  if (project) {
    const moved = project.repo_path !== _project.repo_path;
    _project = project;
    if (moved && part('folders')) renderFolders(part('folders'));
    if (done) uiModule.showToast(done);
  }
  renderModelLine();
  if (!project && onFail) onFail();
  else if (section.isConnected) renderGithub(section, codeOf({ folder }));
}

function renderGithub(section, code) {
  section.replaceChildren(h('h2', {}, openFolders().length > 1 ? `GitHub for ${code.name}` : 'GitHub'));
  if (!code.github_repo) {
    attempt(() => renderGithubChoice(section, code));
    return;
  }
  const names = code.known_checks;
  const flip = (name, counts) => changeGithub(section, code.id, '/merging', 'PATCH', {
    ignored_checks: counts ? code.ignored_checks.filter(item => item !== name) : [...code.ignored_checks, name],
  });
  section.append(...[
    h('div', {}, h('a', { href: `https://github.com/${code.github_repo}`, target: '_blank', rel: 'noopener noreferrer' }, code.github_repo),
      h('div', { class: 'projects-muted' }, `Pull requests go into ${code.base_branch}`)),
    code.github_public && h('div', { class: 'projects-field' },
      'This repository is public. Everyone can see what a thread sends to GitHub.'),
    h('label', { class: 'projects-choice' },
      h('span', {}, h('strong', {}, 'Auto merge'),
        h('span', { class: 'projects-field' }, 'A pull request merges by itself when its tests are green. Off: you press Merge.')),
      toggle('Auto merge', code.auto_merge, event => changeGithub(section, code.id, '/merging', 'PATCH', { auto_merge: event.target.checked }))),
    h('fieldset', { class: 'projects-needed' }, h('legend', {}, 'Tests that must be green'),
      names.length ? names.map(({ name, was_red }) => {
        const counts = !code.ignored_checks.includes(name);
        return h('label', {}, h('input', { type: 'checkbox', checked: counts, onchange: event => flip(name, event.target.checked) }),
          h('span', {}, name), was_red && h('span', { class: 'projects-muted' }, 'was already red before'));
      }) : h('div', { class: 'projects-muted' }, 'The list fills itself after the first pull request.')),
    h('div', {}, button('Disconnect', async () => {
      const yes = await uiModule.styledConfirm(`Stop using GitHub for ${openFolders().length > 1 ? code.name : 'this project'}? Open pull requests stay open on GitHub.`,
        { title: 'Disconnect GitHub', confirmText: 'Disconnect' });
      if (yes) changeGithub(section, code.id, '/github', 'DELETE', undefined, 'GitHub is disconnected');
    })),
  ].filter(Boolean));
}

async function renderGithubChoice(section, code) {
  const intro = h('div', { class: 'projects-field' }, 'Finished threads open a pull request, and the tests run on GitHub.');
  section.append(intro);
  const [{ login }, own] = await Promise.all([
    api('/github'), api(`/projects/${_project.id}/github?folder=${code.id}`).catch(() => ({ repositories: [] }))]);
  if (!section.contains(intro)) return;
  if (!login) {
    section.append(h('div', {}, button('Sign in with GitHub in the settings', () => settingsModule.open('integrations'))));
    return;
  }
  const names = h('datalist', { id: `projects-repositories-${code.id}` });
  // Only a project without code can still get the folder and the branch of the repository.
  const { repo, cloning, chosen } = repoWithBranch(own.repositories[0] || '', text => own.no_code && /[^\s/]\/[^\s/]/.test(text),
    { placeholder: 'owner/repository', list: `projects-repositories-${code.id}`, required: true },
    own.no_code ? 'Fill in the repository to see its branches' : '');
  const connect = h('button', { type: 'submit', class: 'projects-btn' }, 'Connect');
  section.append(h('form', {
    class: 'projects-form',
    onsubmit: event => {
      event.preventDefault();
      connect.disabled = true;
      changeGithub(section, code.id, '/github', 'POST', { repo: repo.value, branch: chosen() }, 'GitHub is connected', () => { connect.disabled = false; });
    },
  }, field('GitHub repository', repo), names,
  own.no_code ? cloning : h('div', { class: 'projects-muted' }, `Pull requests go into ${code.base_branch}, the branch of your code folder`),
  h('div', {}, connect)));
  const { repositories } = await api('/github/repositories').catch(() => ({ repositories: [] }));
  names.replaceChildren(...[...new Set([...own.repositories, ...repositories])].map(value => h('option', { value })));
}

// ── Signing in with GitHub, a card in the settings of Odysseus ──

function initGithubCard() {
  const card = document.getElementById('projects-github-card');
  if (!card) return;
  const box = card.querySelector('[data-part="github"]');
  let timer = null;
  let visible = false;
  let last = '';
  const act = async (method, path) => {
    for (const node of box.querySelectorAll('button')) node.disabled = true;
    const state = await attempt(() => api(path, method));
    last = '';
    if (state) paint(state);
    else load();
  };
  const add = (label, onclick) => h('button', { type: 'button', class: 'admin-btn-add', onclick }, label);
  const paint = state => {
    clearTimeout(timer);
    if (visible && state.code) timer = setTimeout(load, 3000);
    const now = JSON.stringify(state);
    if (now === last) return;
    last = now;
    card.hidden = false;
    if (state.login) {
      box.replaceChildren(h('div', { class: 'projects-github-row' }, h('span', {}, 'Signed in as ', h('strong', {}, state.login)),
        add('Sign out', async () => {
          if (await uiModule.styledConfirm('Sign out from GitHub? Threads cannot open pull requests until you sign in again.',
            { title: 'Sign out', confirmText: 'Sign out' })) act('DELETE', '/github');
        })),
      h('div', { class: 'admin-toggle-sub' }, 'Odysseus can reach all your repositories. You can also take this back on GitHub, under ',
        h('a', { href: 'https://github.com/settings/applications', target: '_blank', rel: 'noopener noreferrer' }, 'Applications'), '.'));
    } else if (state.code) {
      box.replaceChildren(
        h('div', { class: 'projects-github-row' }, h('span', {}, '1. Copy this code'),
          h('code', { class: 'projects-github-code' }, state.code),
          add('Copy', () => uiModule.copyToClipboard(state.code))),
        h('div', { class: 'projects-github-row' }, h('span', {}, '2. Enter it on ',
          h('a', { href: state.page, target: '_blank', rel: 'noopener noreferrer' }, 'github.com/login/device'))),
        h('div', { class: 'projects-github-row' }, h('span', { class: 'admin-toggle-sub', role: 'status' }, 'Waiting for GitHub. The code works for 15 minutes.'),
          add('Cancel', () => act('DELETE', '/github'))));
    } else {
      box.replaceChildren(...[
        state.error && h('div', { class: 'projects-github-error', role: 'alert' }, state.error),
        h('div', { class: 'projects-github-row' }, state.available
          ? h('span', {}, 'You get a code to enter on GitHub. Odysseus can then reach all your repositories, also private ones.')
          : h('span', {}, 'The program gh is not installed for Odysseus, so signing in does not work yet.'),
        state.available && add('Sign in with GitHub', () => act('POST', '/github/login'))),
      ].filter(Boolean));
    }
  };
  // Someone who may not use projects does not see the card.
  const load = () => api('/github').then(paint, () => {
    clearTimeout(timer);
    if (visible && last) timer = setTimeout(load, 5000);
  });
  new IntersectionObserver(entries => {
    visible = entries[entries.length - 1].isIntersecting;
    if (visible) load();
    else clearTimeout(timer);
  }).observe(card.parentElement);
}

// ── The list in the sidebar ──

function navRow(project) {
  const open = Boolean(_view) && !_isHome && _tab !== 'new-project' && _project?.id === project.id;
  const count = (status, amount, label) => amount > 0 && h('span', { class: 'projects-nav-count', title: `${amount} ${label}` },
    statusDot(status), String(amount));
  return h('div', {
    class: `list-item${open ? ' active' : ''}${project.archived ? ' is-archived' : ''}`, role: 'button', tabIndex: 0, title: project.name,
    'aria-current': open ? 'page' : null, [project.archived ? 'data-archived' : 'data-project']: project.id,
    onclick: () => openProjects(project.id), onpointerdown: event => !project.archived && dragRow(event, project.id),
    onkeydown: event => {
      if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
      event.preventDefault();
      openProjects(project.id);
    },
  }, h('span', { class: 'grow' }, project.name),
  !project.archived && [count('running', project.working, 'working'), count('done', project.ready, 'waiting for you')],
  h('button', {
    type: 'button', class: 'projects-nav-menu', title: 'Project actions', 'aria-label': `Actions for ${project.name}`, 'aria-haspopup': 'menu',
    onclick: event => projectMenu(event, project),
  }, icon('down', 12)));
}

// Each action is a label, what it does, and true when it deletes something.
function popMenu(event, actions) {
  const anchor = event.currentTarget;
  event.stopPropagation(); // sessions.js hides every menu on a click that it sees
  document.querySelector('.projects-menu')?._dismiss?.();
  let dismiss = null;
  const menu = h('div', { class: 'dropdown session-dropdown-menu projects-menu', role: 'menu' },
    actions.filter(Boolean).map(([label, action, danger]) => h('button', {
      type: 'button', role: 'menuitem', class: `dropdown-item-compact${danger ? ' dropdown-item-danger' : ''}`,
      onclick: () => {
        dismiss();
        action();
      },
    }, label)));
  document.body.append(menu);
  menu.style.display = 'block';
  const at = anchor.getBoundingClientRect();
  menu.style.left = `${Math.min(at.left - 8, window.innerWidth - menu.offsetWidth - 8)}px`;
  menu.style.top = `${at.bottom + 4 + menu.offsetHeight > window.innerHeight ? Math.max(4, at.top - menu.offsetHeight - 4) : at.bottom + 4}px`;
  dismiss = bindMenuDismiss(menu, () => menu.remove(), event => !menu.contains(event.target));
  menu.querySelector('button').focus();
}

async function confirmLines(lines, options) {
  const asked = uiModule.styledConfirm(lines.filter(Boolean).join('\n\n'), options);
  const text = document.getElementById('styled-confirm-msg');
  text.style.whiteSpace = 'pre-line';
  const yes = await asked;
  text.style.whiteSpace = '';
  return yes;
}

const many = (amount, word) => `${amount} ${word}${amount === 1 ? '' : 's'}`;

const activeProjects = () => _projects.filter(project => !project.archived);
export const capital = text => text.charAt(0).toUpperCase() + text.slice(1);

async function archiveProject(project, on) {
  const working = _projects.find(item => item.id === project.id)?.working || 0;
  if (on && working && !await confirmLines([
    `${many(working, 'thread')} still working. That work stops, and does not go on by itself when you take the project back.`,
  ], { title: `Archive ${project.name}?`, confirmText: 'Archive' })) return;
  if (!await attempt(() => api(`/projects/${project.id}/archive`, 'POST', { on }))) return;
  uiModule.showToast(on ? `${project.name} is archived` : `${project.name} is back`);
  await attempt(loadProjects);
  if (_view && _project?.id === project.id) await attempt(() => openProject(project.id));
}

function projectMenu(event, project) {
  if (project.archived) {
    popMenu(event, [['Unarchive', () => archiveProject(project, false)], ['Rename', () => renameProject(project)], ['Delete', () => deleteProject(project), true]]);
    return;
  }
  const active = activeProjects();
  const place = active.findIndex(item => item.id === project.id);
  const move = step => {
    const ids = active.map(item => item.id);
    ids.splice(place + step, 0, ...ids.splice(place, 1));
    saveOrder(ids);
  };
  popMenu(event, [
    ['Rename', () => renameProject(project)],
    place > 0 && ['Move up', () => move(-1)],
    place < active.length - 1 && ['Move down', () => move(1)],
    ['Archive', () => archiveProject(project, true)],
    ['Delete', () => deleteProject(project), true],
  ]);
}

async function renameProject(project) {
  const name = (await uiModule.styledPrompt('', { title: 'Rename project', defaultValue: project.name, confirmText: 'Rename' }))?.trim();
  if (!name || name === project.name) return;
  await attempt(async () => {
    await api(`/projects/${project.id}`, 'PATCH', { name });
    await loadProjects();
    await refresh();
  });
}

async function deleteProject(project) {
  const found = await attempt(() => Promise.all([api(`/projects/${project.id}`), api(`/projects/${project.id}/github`)]));
  if (!found) return;
  const [{ project: { folders }, chats }, { no_code: noCode }] = found;
  const threads = chats.filter(chat => chat.kind === 'thread');
  const busy = threads.filter(isBusy).length;
  const open = threads.filter(chat => chat.pull?.number > 0 && !['merged', 'closed'].includes(chat.pull.state)).length;
  const lost = threads.filter(chat => (chat.has_changes || isBusy(chat)) && !(chat.pull?.number > 0));
  const names = lost.slice(0, 3).map(chat => `"${chat.title}"`).join(', ') + (lost.length > 3 ? ` and ${lost.length - 3} more` : '');
  const yes = await confirmLines([
    `The project${threads.length ? `, its chats and its ${many(threads.length, 'thread')}` : ' and its chats'} disappear from Odysseus. This cannot be undone.`,
    busy && `${many(busy, 'thread')} still working. That work stops.`,
    lost.length && `Not merged yet: ${names}. That work is lost.`,
    open && `${many(open, 'pull request')} on GitHub ${open === 1 ? 'stays' : 'stay'} open, but Odysseus no longer follows ${open === 1 ? 'it' : 'them'}.`,
    noCode ? 'There is no code in it yet.' : `Your code ${folders.length > 1 ? 'folders' : 'folder'} ${folders.map(code => code.repo_path).join(', ')} and everything on GitHub stay.`,
  ], { title: `Delete ${project.name}?`, confirmText: 'Delete project', danger: true });
  if (!yes || !await attempt(() => api(`/projects/${project.id}`, 'DELETE'))) return;
  uiModule.showToast(`${project.name} is deleted`);
  await attempt(loadProjects);
  if (_project?.id !== project.id) return;
  const wasOpen = Boolean(_view);
  closeProjects();
  [_project, _chats, _files, _documents, _schedules] = [null, [], [], [], []];
  localStorage.removeItem(LAST_PROJECT_KEY);
  if (wasOpen) await openProjects();
}

async function saveOrder(shown) {
  const ids = [...shown, ..._projects.map(project => project.id).filter(id => !shown.includes(id))];
  _projects = ids.map(id => _projects.find(project => project.id === id));
  renderProjectPicker();
  renderNav();
  await attempt(() => api('/projects/order', 'PUT', { ids }));
  await attempt(loadProjects);
}

// Take a project with the mouse and move it up or down. On a touch screen the menu does this, because there it scrolls.
function dragRow(event, id) {
  if (event.button !== 0 || event.pointerType === 'touch' || event.target.closest('button')) return;
  const row = event.currentTarget;
  const list = row.parentElement;
  const start = event.clientY;
  const rows = () => [...list.querySelectorAll('[data-project]')];
  const move = now => {
    if (!_dragging && Math.abs(now.clientY - start) < 5) return;
    _dragging = true;
    row.classList.add('dragging');
    const others = rows().filter(other => other !== row);
    const next = others.find(other => now.clientY < other.getBoundingClientRect().top + other.offsetHeight / 2);
    const before = next || others[others.length - 1]?.nextElementSibling || null;
    if (before !== row && before !== row.nextElementSibling) list.insertBefore(row, before);
  };
  const stop = done => {
    document.removeEventListener('pointermove', move);
    document.removeEventListener('pointerup', stop);
    document.removeEventListener('pointercancel', stop);
    if (!_dragging) return;
    // The click that follows would open the project.
    const noClick = click => {
      click.stopPropagation();
      click.preventDefault();
    };
    document.addEventListener('click', noClick, { capture: true, once: true });
    setTimeout(() => document.removeEventListener('click', noClick, true), 0);
    const shown = rows().map(other => other.dataset.project);
    _dragging = false;
    if (done.type === 'pointercancel') renderNav();
    else saveOrder(shown);
  };
  document.addEventListener('pointermove', move);
  document.addEventListener('pointerup', stop);
  document.addEventListener('pointercancel', stop);
}

function renderNav() {
  const list = document.getElementById('projects-nav-list');
  if (!list || _dragging) return;
  const folded = localStorage.getItem(NAV_FOLDED_KEY) === '1';
  const active = activeProjects();
  const archived = _projects.filter(project => project.archived);
  const shown = active.filter((project, index) => _navAll || index < NAV_LIMIT || (_view && project.id === _project?.id));
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.project : '';
  list.replaceChildren(...shown.map(navRow));
  if (active.length > NAV_LIMIT) {
    list.append(h('button', {
      type: 'button', class: 'projects-nav-more',
      onclick: () => {
        _navAll = !_navAll;
        renderNav();
      },
    }, _navAll ? 'Show less' : `Show all (${active.length})`));
  }
  if (archived.length) {
    const open = localStorage.getItem(ARCHIVE_OPEN_KEY) === '1';
    list.append(h('button', {
      type: 'button', class: `projects-nav-more projects-nav-archive${open ? '' : ' is-folded'}`, 'aria-expanded': String(open),
      onclick: () => {
        localStorage.setItem(ARCHIVE_OPEN_KEY, open ? '0' : '1');
        renderNav();
        document.querySelector('.projects-nav-archive')?.focus();
      },
    }, `Archived, ${archived.length}`, icon('down', 12)), ...(open ? archived.map(navRow) : []));
  }
  list.hidden = folded || !_projects.length;
  if (focused) list.querySelector(`[data-project="${focused}"]`)?.focus();
  const fold = document.getElementById('projects-nav-fold');
  fold.hidden = !_projects.length;
  fold.classList.toggle('is-folded', folded);
  fold.setAttribute('aria-expanded', String(!folded));
  document.getElementById('rail-projects')?.classList.toggle('has-ready', active.some(project => project.ready > 0));
}

function initNav() {
  document.getElementById('projects-nav-add')?.addEventListener('click', event => {
    event.stopPropagation();
    openProjects('', true);
  });
  document.getElementById('projects-nav-fold')?.addEventListener('click', event => {
    event.stopPropagation();
    localStorage.setItem(NAV_FOLDED_KEY, localStorage.getItem(NAV_FOLDED_KEY) === '1' ? '0' : '1');
    renderNav();
  });
  const load = () => loadProjects().catch(() => {});
  load();
  document.addEventListener('visibilitychange', () => !document.hidden && load());
  setInterval(() => !document.hidden && _projects.some(project => project.active) && load(), 5000);
}

const added = fileParts({
  h, icon, button, api, attempt, popMenu, confirmLines, readPicture, showError: text => uiModule.showError(text),
  day: seconds => {
    const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(seconds * 1000).setHours(0, 0, 0, 0)) / 86_400_000);
    return days < 2 ? ['today', 'yesterday'][Math.max(0, days)] : new Date(seconds * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  },
  address: item => `${API}/documents/${item.id}`,
});
const plans = scheduleParts({
  h, icon, button, api, attempt, popMenu, confirmLines, toggle,
  stateOf: id => chatById(id) && stateText(chatById(id)), titleOf: id => chatById(id)?.title || '', openChat: id => attempt(() => openThread(id)),
});

export function hideSidebarOnPhone() {
  if (window.innerWidth >= 768) return;
  document.getElementById('sidebar')?.classList.add('hidden');
  document.getElementById('sidebar-backdrop')?.classList.remove('visible');
  window.syncRailSide?.();
}

// ── Opening and closing ──

function setSplit(value, keep = true) {
  const width = _view.clientWidth || 1;
  const least = Math.min(0.5, Math.max(0.25, MIN_SIDE / width));
  const split = Math.min(1 - least, Math.max(least, value));
  _view.style.setProperty('--projects-split', split.toFixed(4));
  _view.querySelector('.projects-divider').setAttribute('aria-valuenow', String(Math.round(split * 100)));
  if (keep) localStorage.setItem(SPLIT_KEY, split.toFixed(4));
  return split;
}

function dividerNode() {
  let held = false;
  let split = SPLIT_DEFAULT;
  const release = () => {
    if (!held) return;
    held = false;
    divider.classList.remove('is-held');
    setSplit(split);
  };
  const divider = h('div', {
    class: 'projects-divider', role: 'separator', tabIndex: 0, title: 'Drag to make a side wider. Double-click to reset.',
    'aria-label': 'Width of the chat', 'aria-orientation': 'vertical', 'aria-valuemin': '25', 'aria-valuemax': '75',
    onpointerdown: event => {
      if (event.button !== 0) return;
      event.preventDefault();
      divider.setPointerCapture(event.pointerId);
      divider.classList.add('is-held');
      held = true;
      split = stored(SPLIT_KEY, SPLIT_DEFAULT);
    },
    onpointermove: event => {
      if (!held) return;
      const box = _view.getBoundingClientRect();
      split = setSplit((event.clientX - box.left) / box.width, false);
    },
    onpointerup: release,
    onpointercancel: release,
    ondblclick: () => setSplit(SPLIT_DEFAULT),
    onkeydown: event => {
      const step = { ArrowLeft: -0.02, ArrowRight: 0.02 }[event.key];
      if (!step) return;
      event.preventDefault();
      setSplit(stored(SPLIT_KEY, SPLIT_DEFAULT) + step);
    },
  });
  return divider;
}

function buildView() {
  const picker = h('select', {
    class: 'projects-picker', 'data-part': 'project', 'aria-label': 'Choose a project',
    onchange: () => (picker.value ? attempt(() => openProject(picker.value)) : show('new-project')),
  });
  return h('main', { class: 'projects-view', id: 'projects-view', 'aria-label': 'Projects' },
    h('section', { class: 'projects-side is-chat', 'aria-label': 'Project chat' },
      h('header', { class: 'projects-head' }, picker, iconButton('Project settings', 'gear', () => _project && show('settings'))),
      h('div', { class: 'projects-chat', 'data-part': 'chat' }),
      h('div', { class: 'projects-model', 'data-part': 'model' })),
    dividerNode(),
    h('section', { class: 'projects-side', 'aria-label': 'Threads and files' },
      h('header', { class: 'projects-head' },
        h('div', { class: 'projects-tabs', role: 'tablist', 'data-part': 'tabs' }),
        button('New thread', () => show('new-thread'), { symbol: 'plus', 'data-part': 'new-thread' }),
        iconButton('Close projects', 'close', leaveProjects)),
      h('div', { class: 'projects-note', role: 'status', 'data-part': 'note', hidden: true }),
      h('div', { class: 'projects-body', 'data-part': 'body' })));
}

// Choosing or starting a normal chat in the sidebar leaves the Projects view.
function onSidebarClick(event) {
  if (event.target.closest('#session-list, #sidebar-new-chat-btn, #rail-new-session')) closeProjects();
}

export async function openProjects(id = '', create = false) {
  hideSidebarOnPhone();
  if (id) localStorage.setItem(LAST_PROJECT_KEY, id);
  if (_view && !_isHome) {
    if (create) show('new-project');
    else if (id && id === _project?.id) show('threads');
    else if (id) await attempt(() => openProject(id));
    return;
  }
  document.dispatchEvent(new Event('projects-opened'));
  _view = buildView();
  document.getElementById('chat-container').after(_view);
  document.body.classList.add('projects-open');
  setSplit(stored(SPLIT_KEY, SPLIT_DEFAULT), false);
  document.addEventListener('click', onSidebarClick, true);
  await attempt(async () => {
    await Promise.all([loadModels(), loadProjects()]);
    if (!_view) return;
    const wanted = localStorage.getItem(LAST_PROJECT_KEY);
    const known = _projects.find(project => project.id === wanted) || activeProjects()[0];
    if (known) await openProject(known.id);
    if (!known || create) show('new-project');
  });
  schedule();
}

// The results for the search window of Odysseus (search-chat.js), in groups per project.
export async function searchProjects(text) {
  const { results } = await api(`/search?q=${encodeURIComponent(text)}`);
  const labels = { project: 'Project', thread: 'Thread', user: 'You', assistant: 'AI', main: 'Main chat' };
  const groups = new Map();
  for (const item of results) {
    if (!groups.has(item.project_id)) groups.set(item.project_id, { name: item.is_dashboard ? 'Dashboard' : `Projects, ${item.project}`, items: [] });
    groups.get(item.project_id).items.push({
      role: labels[item.kind], text: item.text, time: new Date(item.at * 1000).toISOString(),
      dot: item.chat && dotKind(item.chat), note: item.chat && !item.chat.resolved && (isAsking(item.chat) || isWaiting(item.chat) || isReady(item.chat)) ? 'needs you' : '',
      open: () => (item.is_dashboard ? document.dispatchEvent(new Event('open-dashboard')) : openProjectThread(item.project_id, item.chat_id)),
    });
  }
  return [...groups.values()];
}

export async function openProjectThread(projectId, threadId) {
  await openProjects(projectId);
  if (threadId && _view && _project?.id === projectId) await attempt(() => openThread(threadId));
}

// The chat on the dashboard. dashboard.js makes the view, with a part "chat" and a part "home-model".
export async function openHome(view) {
  closeProjects();
  _view = view;
  _isHome = true;
  try {
    const [{ project_id: id }] = await Promise.all([api('/dashboard'), loadModels(), loadProjects()]);
    if (_view !== view) return;
    await openProject(id);
  } catch (error) {
    if (_view === view) part('chat').replaceChildren(h('div', { class: 'projects-empty', role: 'alert' }, error.message));
  }
  if (_view === view) schedule();
}

// Something outside the chat changed it, such as an answer in the window of a question.
export async function refreshHome() {
  if (!_isHome || !_mainPane) return;
  await attempt(refresh);
  _mainPane.follow();
}

export const whyReady = pull => PULLS[pull]?.why || 'ready to merge';

// The same sign as in the list, for a line of the dashboard.
export function needMark(kind) {
  return markNode({ question: ['ask', 'ask'], approval: ['ask', 'wait'], ready: ['check', 'ready'] }[kind] || ['alert', 'bad'], 17);
}

export const homeVoice = () => (_isHome ? _voice : null);

export function closeProjects() {
  clearTimeout(_timer);
  document.removeEventListener('click', onSidebarClick, true);
  document.body.classList.remove('projects-open');
  forgetFiles();
  _voice?.close();
  _voice = null;
  _view?.remove();
  _view = null;
  _mainPane = null;
  if (_isHome) [_isHome, _project, _chats, _files, _documents, _schedules] = [false, null, [], [], [], []];
  renderNav();
}

// Closed by the user, without a choice of what comes next. The dashboard then shows itself when no chat is open.
function leaveProjects() {
  closeProjects();
  document.dispatchEvent(new Event('view-left'));
}

// A notification from Odysseus Companion links to its thread, see scripts/companion_projects.py.
async function openLinkedThread() {
  const wanted = new URLSearchParams(window.location.search);
  const [project, thread] = [wanted.get('project'), wanted.get('thread')];
  if (!project) return;
  wanted.delete('project');
  wanted.delete('thread');
  const rest = wanted.toString();
  history.replaceState(null, '', window.location.pathname + (rest && `?${rest}`) + window.location.hash);
  await openProjects(project);
  if (_project?.id !== project) uiModule.showError('This project is gone.');
  else if (thread && chatById(thread)) await attempt(() => openThread(thread));
}

export function initProjects() {
  for (const id of ['tool-projects-btn', 'rail-projects']) {
    document.getElementById(id)?.addEventListener('click', () => (_view && !_isHome ? leaveProjects() : openProjects()));
  }
  initNav();
  initGithubCard();
  initProjectMove();
  openLinkedThread();
}

export default { initProjects, openProjects, closeProjects, searchProjects };
