// static/js/projectMove.js
//
// "Move to project" in the menu of a normal chat. The chat goes on as a thread of that project.

import uiModule, { styledConfirm, styledPrompt } from './ui.js?v=20260916largetoolscroll1';
import { registerEscapeLayer } from './escMenuStack.js';

const API = `${window.location.origin}/api/project-threads`;
const ICON = '<span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 6.5h7M14 17.5h7M14 10h4M14 21h4"/></svg></span><span>Move to project</span>';

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: body && JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `The server answered with ${response.status}`);
  return data;
}

function row(label, onclick, accent = false) {
  const node = document.createElement('div');
  node.className = 'dropdown-item-compact';
  node.textContent = label;
  if (accent) node.style.color = 'var(--accent-primary, var(--red))';
  node.addEventListener('click', onclick);
  return node;
}

function place(menu, from, list) {
  const size = menu.getBoundingClientRect();
  const highest = top => Math.max(8, Math.min(top, window.innerHeight - size.height - 8));
  if (window.innerWidth <= 768) {
    menu.style.left = `${Math.max(8, list.left)}px`;
    menu.style.width = `${Math.min(list.width, window.innerWidth - 16)}px`;
    const below = list.bottom + 4;
    menu.style.top = `${below + size.height > window.innerHeight ? highest(list.top - size.height - 4) : below}px`;
    return;
  }
  const right = from.right + 2;
  menu.style.left = `${right + size.width > window.innerWidth - 8 ? Math.max(8, from.left - size.width - 2) : right}px`;
  menu.style.top = `${highest(from.top)}px`;
}

// A new project uses the model of the chat when it is a local one. A cloud model for all threads is a choice for the settings.
async function create(name, session) {
  const { models } = await api(`${API}/models`);
  const same = models.filter(item => item.model === session.model && item.where === 'local');
  const { endpoint_id = '', model = '' } = same.find(item => item.endpoint_id === session.endpoint_id) || same[0] || {};
  return (await api(`${API}/projects`, { name, endpoint_id, model })).id;
}

async function move(session, project, folder, reload) {
  const sure = await styledConfirm(
    'It goes on as a thread, with its messages and pictures. The chat itself moves to the Archive. You can still take it back from there.',
    { title: `Move this chat to ${project.name}?`, confirmText: 'Move' });
  if (!sure) return;
  const id = project.id || await create(project.name, session);
  const thread = await api(`${API}/projects/${id}/moved`, { session_id: session.id, folder });
  try {
    await api(`${window.location.origin}/api/session/${encodeURIComponent(session.id)}/archive`, {});
  } catch {
    uiModule.showError('The thread is there, but the chat itself could not be put in the Archive.');
  }
  await reload();
  const { openProjectThread } = await import('./projects.js');
  await openProjectThread(id, thread.id);
}

function menuItem(session, dropdown, reload) {
  const item = document.createElement('div');
  item.className = 'dropdown-item-compact';
  item.innerHTML = ICON;
  let menu = null;
  let places = []; // of the item and its menu, which a tap in the list on a phone already hides

  const close = () => {
    menu?.remove();
    menu = null;
  };
  const go = async (project, folder) => {
    close();
    dropdown.style.display = 'none';
    try {
      await move(session, project, folder, reload);
    } catch (error) {
      uiModule.showError(error.message);
    }
  };
  const fill = (...rows) => {
    menu.replaceChildren(...rows);
    place(menu, ...places);
  };
  const choose = async project => {
    const opened = menu;
    const { project: { folders } } = await api(`${API}/projects/${project.id}`);
    if (menu !== opened) return;
    const open = folders.filter(folder => !folder.removed);
    if (open.length < 2) {
      await go(project, open[0]?.id || '');
      return;
    }
    const head = document.createElement('div');
    head.className = 'projects-move-head';
    head.textContent = `Code folder in ${project.name}`;
    fill(head, ...open.map(folder => row(folder.name, () => go(project, folder.id))));
  };
  const askName = async () => {
    close();
    dropdown.style.display = 'none';
    const name = await styledPrompt('Name this project:', { title: 'New project', placeholder: 'e.g. Space game', confirmText: 'Create' });
    if (name?.trim()) await go({ name: name.trim() }, '');
  };

  dropdown.addEventListener('click', close, true);
  item.addEventListener('click', async event => {
    event.stopPropagation();
    document.querySelectorAll('.session-folder-submenu').forEach(node => { node.style.display = 'none'; });
    const opened = document.createElement('div');
    opened.className = 'dropdown session-folder-submenu projects-move-menu';
    opened.style.display = 'block';
    opened.addEventListener('click', inside => inside.stopPropagation());
    document.querySelectorAll('.projects-move-menu').forEach(node => node.remove());
    document.body.append(opened);
    menu = opened;
    places = [item, dropdown].map(node => node.getBoundingClientRect());
    registerEscapeLayer(close, () => opened.isConnected && opened.style.display === 'block');
    fill(row('Loading', () => {}));
    try {
      const { projects } = await api(`${API}/projects`);
      if (menu !== opened) return;
      fill(...projects.filter(project => !project.archived).map(project => row(project.name, () => choose(project).catch(error => uiModule.showError(error.message)))),
        row('+ New project', askName, true));
    } catch (error) {
      close();
      uiModule.showError(error.message);
    }
  });
  return item;
}

/** sessions.js tells about every menu that it makes. `reload` shows the list of chats again after the move. */
export function initProjectMove() {
  document.addEventListener('session-menu', ({ detail: { session, dropdown, reload } }) => {
    dropdown.append(menuItem(session, dropdown, reload));
  });
}
