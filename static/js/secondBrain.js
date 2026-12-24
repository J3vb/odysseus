// The second brain, in the place of the chat: all pages on the left, one page with its links on the right, and a tab
// Progress (brainProgress.js).
// Talks to /api/second-brain (routes/second_brain_routes.py). Also tells when a normal chat saved something.

import uiModule from './ui.js?v=20260916largetoolscroll1';
import { h, icon, button, iconButton, markdown, hideSidebarOnPhone, closeProjects, openProjectThread, openProjects } from './projects.js';
import { ProgressTab } from './brainProgress.js';

const API = `${window.location.origin}/api/second-brain`;
const SEEN_KEY = 'odysseus-second-brain-seen';
const LAST_KEY = 'odysseus-second-brain-last';
const BUTTONS = ['second-brain-btn', 'rail-second-brain'];
const NEWS_MS = 20_000;
const ON_MAP = 8;
const READERS = [['local', 'Local models only'], ['claude', 'Local models and Claude'], ['all', 'All models']];
const LINK = /\[\[([^[\]|#\n]+)(?:#[^[\]|\n]*)?(?:\|([^[\]\n]*))?\]\]/g;

const TABS = [['pages', 'Pages'], ['progress', 'Progress']];

let _tab = 'pages';
let _progress = null;
let _view = null;
let _list = null;
let _side = null;
let _pages = [];
let _topics = [];
let _deleted = [];
let _page = null;
let _find = '';
let _turn = 0;
// What has to be asked about before another page takes its place.
let _isDirty = () => false;

async function api(path, method = 'GET', body = undefined) {
  const response = await fetch(API + path, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    const text = Array.isArray(detail) ? detail.map(item => item.msg).join('. ') : detail;
    throw Object.assign(new Error(text || `The server answered with ${response.status}`), { status: response.status });
  }
  return response.json();
}

async function attempt(work) {
  try {
    return await work();
  } catch (error) {
    uiModule.showError(error.message);
    return null;
  }
}

const at = title => `?title=${encodeURIComponent(title)}`;

function day(text) {
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return '';
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric';
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year });
}

function moment(seconds) {
  const date = new Date(seconds * 1000);
  return `${day(date)}, ${date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}`;
}

// ── New and updated, kept in this browser ──

function seen() {
  try {
    return JSON.parse(localStorage.getItem(SEEN_KEY)) || {};
  } catch {
    return {};
  }
}

function markSeen(page) {
  localStorage.setItem(SEEN_KEY, JSON.stringify({ ...seen(), [page.title]: page.version }));
}

function badge(page, known) {
  if (!page.by_model || known[page.title] === page.version) return null;
  return h('span', { class: 'brain-badge' }, page.title in known ? 'Updated' : 'New');
}

// ── The list ──

async function loadList() {
  const turn = ++_turn;
  const data = await api(`/pages${_find ? `?find=${encodeURIComponent(_find)}` : ''}`);
  if (turn !== _turn || !_view) return;
  _pages = data.pages;
  _topics = data.topics;
  _deleted = data.deleted;
  drawList();
}

function drawList() {
  if (!_list) return;
  const known = seen();
  const row = page => h('button', {
    type: 'button', class: `brain-row ${page.title === _page?.title ? 'active' : ''}`, 'aria-current': page.title === _page?.title && 'page',
    onclick: () => openPage(page.title),
  }, h('span', { class: 'brain-row-title' }, h('strong', {}, page.title), badge(page, known)), page.summary && h('small', {}, page.summary));
  const nodes = [];
  if (_find) {
    nodes.push(..._pages.map(row));
    if (!_pages.length) nodes.push(h('p', { class: 'brain-muted' }, 'Nothing found'));
  } else {
    const topics = [...new Set([..._topics, ..._pages.map(page => page.topic)])];
    for (const topic of topics) {
      const pages = _pages.filter(page => page.topic === topic);
      if (pages.length) nodes.push(h('h3', {}, topic), ...pages.map(row));
    }
    if (_deleted.length) {
      nodes.push(h('details', { class: 'brain-deleted' }, h('summary', {}, `Deleted pages (${_deleted.length})`),
        _deleted.map(title => h('button', { type: 'button', class: 'brain-row', onclick: () => leaving(() => showHistory(title)) }, title))));
    }
  }
  const kept = _list.scrollTop;
  _list.replaceChildren(...nodes);
  _list.scrollTop = kept;
}

// ── One page ──

async function leaving(next) {
  if (_isDirty() && !await uiModule.styledConfirm('What you changed is not saved yet.', { title: 'Leave without saving?', confirmText: 'Leave', danger: true })) return;
  _isDirty = () => false;
  await attempt(next);
}

function openPage(title) {
  return leaving(async () => {
    const page = await api(`/page${at(title)}`);
    if (_view) showPage(page);
  });
}

function show(...nodes) {
  _side.replaceChildren(...nodes);
  _side.scrollTop = 0;
  _view.classList.add('has-page');
}

const back = () => leaving(() => {
  _page = null;
  _view.classList.remove('has-page');
  showNothing();
  drawList();
});

const backButton = () => iconButton('Back to all pages', 'back', back, { class: 'projects-icon-btn brain-back' });

// [[Title]] in the text becomes a link, but not in code.
function withLinks(node, titles) {
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('code, pre, a')) texts.push(walker.currentNode);
  for (const text of texts) {
    const pieces = [];
    let from = 0;
    for (const match of text.data.matchAll(LINK)) {
      const [whole, title, label] = match;
      const wanted = title.trim();
      pieces.push(text.data.slice(from, match.index), titles[wanted]
        ? h('button', { type: 'button', class: 'brain-link', onclick: () => openPage(titles[wanted]) }, label || wanted)
        : h('button', { type: 'button', class: 'brain-link is-missing', title: 'This page does not exist yet. Click to make it.', onclick: () => leaving(() => editPage(null, wanted)) }, label || wanted));
      from = match.index + whole.length;
    }
    if (from) text.replaceWith(...pieces, text.data.slice(from));
  }
  return node;
}

function sourceLine({ source, by_user: byUser }) {
  const date = source.date ? day(source.date) : '';
  if (byUser) return `Written by you${date && `, ${date}`}`;
  const open = source.project ? () => (source.chat ? openProjectThread(source.project, source.chat) : openProjects(source.project))
    : source.session ? () => {
      closeBrain();
      if (window.location.hash !== `#${source.session}`) window.location.hash = source.session;
    } : null;
  const from = source.from || 'a chat';
  const place = open ? h('button', { type: 'button', class: 'brain-source', onclick: () => leaving(open) }, from) : from;
  if (!source.web?.length) return ['From ', place, date && `, ${date}`];
  const sites = source.web.map(site => (site.includes('.') && !site.includes(' ')
    ? h('a', { href: `https://${site}`, target: '_blank', rel: 'noopener noreferrer' }, site) : site));
  return ['From the web: ', ...sites.flatMap((site, index) => (index ? [', ', site] : [site])), ', read by ', place, date && `, ${date}`];
}

function partNodes(parts, titles) {
  return parts.map(part => h('section', { class: `brain-part ${part.old ? 'is-old' : ''}` },
    part.heading && h('h2', {}, part.heading, part.old && h('span', { class: 'brain-old' }, 'Out of date')),
    withLinks(markdown(part.text), titles),
    h('p', { class: 'brain-muted' }, sourceLine(part))));
}

// The page in the middle, what it is linked to around it.
function linkedMap(page) {
  const around = page.linked.slice(0, ON_MAP);
  const places = around.map((_, index) => {
    const angle = -Math.PI / 2 + Math.PI / around.length + (2 * Math.PI * index) / around.length;
    return around.length === 1 ? [50, 20] : [50 + 34 * Math.cos(angle), 50 + 37 * Math.sin(angle)];
  });
  const line = ([x1, y1], [x2, y2]) => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;
  const lines = document.createElement('template');
  lines.innerHTML = `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${places.map(place => line([50, 50], place)).join('')}${
    page.between.filter(pair => pair.every(index => index < around.length)).map(([a, b]) => line(places[a], places[b])).join('')}</svg>`;
  const node = (title, [x, y], own) => {
    const made = h(own ? 'span' : 'button', {
      class: `brain-node ${own ? 'is-own' : ''} ${y < 50 ? 'is-above' : ''}`, title, ...(own ? {} : { type: 'button', onclick: () => openPage(title) }),
    }, h('span', {}, title));
    made.style.left = `${x}%`;
    made.style.top = `${y}%`;
    return made;
  };
  const rest = page.linked.slice(ON_MAP);
  return h('aside', { class: 'brain-linked' }, h('h3', {}, 'Linked pages'),
    h('div', { class: 'brain-map' }, lines.content, node(page.title, [50, 50], true), around.map((title, index) => node(title, places[index]))),
    rest.map(title => h('button', { type: 'button', class: 'brain-link', onclick: () => openPage(title) }, title)));
}

function showPage(page) {
  _page = page;
  localStorage.setItem(LAST_KEY, page.title);
  markSeen(page);
  const readers = h('select', {
    class: 'projects-field-input', 'aria-label': 'Who may read this page',
    onchange: async () => {
      const wanted = readers.value;
      if (wanted === 'all' && !await uiModule.styledConfirm('Every cloud model that you use can then read this page, and what it reads goes to the company behind it.',
        { title: 'Open this page for all models?', confirmText: 'Open for all models' })) {
        readers.value = page.readers;
        return;
      }
      const changed = await attempt(() => api(`/limit${at(page.title)}`, 'PUT', { readers: wanted }));
      if (!changed) readers.value = page.readers;
      else if (_page?.title === page.title) showPage(changed);
      await attempt(loadList);
    },
  }, READERS.map(([id, label]) => h('option', { value: id, selected: id === page.readers }, label)));
  show(
    h('header', { class: 'brain-bar' }, backButton(),
      h('label', { class: 'brain-readers' }, 'Read by', readers),
      button('History', () => leaving(() => showHistory(page.title))), button('Edit', () => editPage(page))),
    h('div', { class: `brain-page ${page.linked.length ? 'has-linked' : ''}` },
      h('article', {}, h('h1', {}, page.title), page.summary && h('p', { class: 'brain-summary' }, page.summary),
        partNodes(page.parts, page.titles), !page.parts.length && h('p', { class: 'brain-muted' }, 'This page is empty.')),
      page.linked.length > 0 && linkedMap(page)));
  drawList();
}

function showNothing() {
  _side.replaceChildren(h('header', { class: 'brain-bar' }, backButton()),
    h('div', { class: 'brain-empty' }, _pages.length || _find ? 'Choose a page.' : [
      h('h2', {}, 'Nothing here yet'),
      h('p', {}, 'Odysseus writes pages by itself: what it found out, your environment, your network and you. All chats, projects and threads can read them.'),
      h('p', {}, 'Say "remember this" in a chat, or make a page yourself.'),
      button('New page', () => leaving(() => editPage(null)), { symbol: 'plus' })]));
}

// ── Writing ──

function editPage(page, title = '') {
  const field = (label, input) => h('label', { class: 'projects-field' }, label, input);
  const name = h('input', { class: 'projects-field-input', value: page?.title || title, maxLength: 80, required: true });
  const summary = h('input', { class: 'projects-field-input', value: page?.summary || '', maxLength: 200, placeholder: 'What is on this page, in one line' });
  const topics = [...new Set([..._topics, page?.topic].filter(Boolean))];
  const topic = h('select', { class: 'projects-field-input' }, topics.map(item => h('option', { value: item, selected: item === (page?.topic || 'Found out') }, item)));
  const text = h('textarea', { class: 'projects-field-input brain-text', value: page?.text || '', spellcheck: false, rows: 18 });
  const values = () => ({ title: name.value.trim(), summary: summary.value.trim(), topic: topic.value, text: text.value });
  const before = JSON.stringify(values());
  _isDirty = () => JSON.stringify(values()) !== before;
  const save = h('button', { type: 'submit', class: 'projects-btn is-main' }, 'Save');
  const cancel = () => leaving(() => {
    if (page) showPage(page);
    else back();
  });
  const remove = async () => {
    if (!await uiModule.styledConfirm('You can get it back under Deleted pages.', { title: `Delete "${page.title}"?`, confirmText: 'Delete', danger: true })) return;
    await attempt(async () => {
      await api(`/page${at(page.title)}`, 'DELETE');
      _isDirty = () => false;
      _page = null;
      await loadList();
      await back();
    });
  };
  const form = h('form', {
    class: 'brain-form',
    onsubmit: async event => {
      event.preventDefault();
      save.disabled = true;
      const saved = await attempt(() => (page ? api(`/page${at(page.title)}`, 'PUT', { ...values(), version: page.version }) : api('/pages', 'POST', values())));
      save.disabled = false;
      if (!saved || !form.isConnected) return;
      _isDirty = () => false;
      showPage(saved);
      await attempt(loadList);
    },
  }, field('Title', name), h('div', { class: 'brain-form-row' }, field('Topic', topic), field('Summary', summary)), field('Text', text),
  h('p', { class: 'brain-muted' }, 'Start a part with "## " and a heading. Link to a page with [[its title]]. A part that you change is yours: models cannot replace it any more. Never write passwords here.'),
  h('div', { class: 'brain-form-buttons' }, save, button('Cancel', cancel), page && button('Delete page', remove, { kind: 'brain-delete' })));
  show(h('header', { class: 'brain-bar' }, backButton()), form);
  (page ? text : name).focus();
}

async function showHistory(title) {
  const { versions } = await api(`/history${at(title)}`);
  if (!_view) return;
  const there = _page?.title === title;
  const preview = h('div', { class: 'brain-old-page' });
  const restore = version => attempt(async () => {
    const page = await api('/restore', 'POST', { title, version });
    showPage(page);
    await loadList();
  });
  const rows = versions.map(version => h('button', {
    type: 'button', class: 'brain-row',
    onclick: event => attempt(async () => {
      const row = event.currentTarget;
      const old = await api(`/history${at(title)}&version=${version.id}`);
      for (const other of rows) other.classList.toggle('active', other === row);
      preview.replaceChildren(h('div', { class: 'brain-restore' }, h('strong', {}, moment(version.at)), button('Put this version back', () => restore(version.id), { kind: 'is-main' })),
        ...partNodes(old.parts, Object.fromEntries(_pages.map(page => [page.title, page.title]))));
    }),
  }, `Until ${moment(version.at)}`));
  show(h('header', { class: 'brain-bar' }, backButton(), there && button('Back to the page', () => openPage(title))),
    h('div', { class: 'brain-history' }, h('h1', {}, title),
      h('p', { class: 'brain-summary' }, versions.length ? 'Older versions of this page. Choose one to read it.' : 'This page has no older versions.'), rows, preview));
}

// ── Opening and closing ──

function markButtons() {
  for (const id of BUTTONS) {
    const node = document.getElementById(id);
    node?.classList.toggle('active', Boolean(_view));
    if (_view) node?.setAttribute('aria-current', 'page');
    else node?.removeAttribute('aria-current');
  }
}

// Choosing or starting a normal chat in the sidebar leaves this view.
function onSidebarClick(event) {
  if (event.target.closest('#session-list, #sidebar-new-chat-btn, #rail-new-session')) closeBrain();
}

function showTab(tab) {
  _tab = tab;
  for (const [id] of TABS) {
    const on = id === tab;
    const node = document.getElementById(`brain-tab-${id}`);
    node.classList.toggle('active', on);
    node.setAttribute('aria-selected', String(on));
    document.getElementById(`brain-panel-${id}`).hidden = !on;
  }
  if (tab === 'progress') _progress.open();
  else _progress.close();
}

async function openBrain(title = '') {
  if (!_view) {
    hideSidebarOnPhone();
    closeProjects();
    document.dispatchEvent(new Event('second-brain-opened'));
    let timer = null;
    const find = h('input', {
      type: 'search', class: 'projects-field-input', placeholder: 'Search in all pages', 'aria-label': 'Search in all pages',
      oninput: () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          _find = find.value.trim();
          attempt(loadList);
        }, 200);
      },
    });
    _find = '';
    _list = h('div', { class: 'brain-list-body' });
    _side = h('div', { class: 'brain-side' });
    const panel = (id, kind, ...nodes) => h('div', { class: `brain-tabpanel ${kind}`, id: `brain-panel-${id}`, role: 'tabpanel', 'aria-labelledby': `brain-tab-${id}` }, nodes);
    const progress = panel('progress', 'brain-progress');
    _progress = new ProgressTab(progress);
    _view = h('main', { class: 'projects-view brain-view', id: 'second-brain-view', 'aria-label': 'Second brain' },
      h('header', { class: 'projects-head' },
        h('div', { class: 'projects-tabs', role: 'tablist' }, TABS.map(([id, label]) => h('button', {
          type: 'button', role: 'tab', class: 'projects-tab', id: `brain-tab-${id}`, 'aria-controls': `brain-panel-${id}`, onclick: () => showTab(id),
        }, label))),
        iconButton('Close second brain', 'close', () => leaving(leaveBrain))),
      panel('pages', 'brain-pages',
        h('div', { class: 'brain-list' }, h('div', { class: 'brain-list-head' }, h('h1', {}, 'Second brain'),
          iconButton('New page', 'plus', () => leaving(() => editPage(null)))), find, _list), _side),
      progress);
    document.getElementById('chat-container').after(_view);
    showTab(title ? 'pages' : _tab);
    document.body.classList.add('second-brain-open');
    document.addEventListener('click', onSidebarClick, true);
    markButtons();
    await attempt(loadList);
    if (!_view) return;
    showNothing();
  }
  if (title) {
    showTab('pages');
    await openPage(title);
    return;
  }
  const last = localStorage.getItem(LAST_KEY);
  const first = window.innerWidth >= 768 && (_pages.find(page => page.title === last) || _pages[0]);
  if (!_page && first) await openPage(first.title);
}

function closeBrain() {
  if (!_view) return;
  _turn += 1;
  _progress.close();
  document.removeEventListener('click', onSidebarClick, true);
  document.body.classList.remove('second-brain-open');
  _view.remove();
  [_view, _list, _side, _page] = [null, null, null, null];
  _isDirty = () => false;
  markButtons();
}

function leaveBrain() {
  closeBrain();
  document.dispatchEvent(new Event('view-left'));
}

// ── What normal chats saved. Projects show that in the chat itself. ──

let _after = 0;

async function news() {
  if (!document.hidden) {
    try {
      const { now, saved } = await api(`/news?after=${_after}`);
      const fresh = _after ? saved : [];
      _after = now;
      if (fresh.length && _view) await loadList();
      const own = fresh.filter(item => item.chat);
      if (own.length) {
        const pages = [...new Set(own.map(item => item.page))];
        uiModule.showToast(`Added to Second brain: ${pages.join(', ')}`, { duration: 8000, action: 'Open', onAction: () => openBrain(pages[0]) });
      }
    } catch (error) {
      if (error.status === 401 || error.status === 403) return;
    }
  }
  setTimeout(news, NEWS_MS);
}

function init() {
  for (const name of ['second-brain', 'brain-progress']) document.head.append(h('link', { rel: 'stylesheet', href: `/static/css/${name}.css` }));
  const toggle = () => (_view ? leaving(leaveBrain) : openBrain());
  for (const id of BUTTONS) document.getElementById(id)?.addEventListener('click', toggle);
  document.addEventListener('open-brain-page', ({ detail }) => openBrain(detail));
  for (const opened of ['projects-opened', 'dashboard-opened', 'usage-opened']) document.addEventListener(opened, closeBrain);
  window.addEventListener('odysseus:session-changed', ({ detail }) => detail?.sessionId && closeBrain());
  news();
}

init();
