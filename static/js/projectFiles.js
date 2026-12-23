// static/js/projectFiles.js
//
// Files that the user adds to a project, in the Files tab of the Projects view.
// Every chat of the project can read them, see src/project_threads/library.py.

const SKIPPED = ['node_modules', '__pycache__', 'Thumbs.db', 'desktop.ini'];
const MAX_AT_ONCE = 500;
const PICTURE_SIDE = 1920;
const PICTURE_BYTES = 3_000_000;

export function sizeText(bytes) {
  if (bytes < 1000) return `${bytes} bytes`;
  return bytes < 1_000_000 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
}

// One row for a loose file, one for a folder with everything in it.
export function topLevel(documents) {
  const rows = new Map();
  for (const item of documents) {
    const [first, ...rest] = item.name.split('/');
    const key = rest.length ? `${first}/` : first;
    if (!rows.has(key)) rows.set(key, { name: first, isFolder: rest.length > 0, items: [] });
    rows.get(key).items.push(item);
  }
  return [...rows.values()];
}

export const isSkipped = path => path.split('/').some(name => name.startsWith('.') || SKIPPED.includes(name));

function readEntry(entry, folder = '') {
  if (entry.isFile) {
    return new Promise((done, fail) => entry.file(file => done([{ path: folder + entry.name, file }]), fail));
  }
  const reader = entry.createReader();
  const next = () => new Promise((done, fail) => reader.readEntries(done, fail));
  return (async () => {
    const found = [];
    // A browser gives the content of a folder in parts.
    for (let entries = await next(); entries.length; entries = await next()) {
      for (const child of entries) {
        if (!isSkipped(child.name)) found.push(...await readEntry(child, `${folder}${entry.name}/`));
      }
    }
    return found;
  })();
}

// A model works with small tiles, so a large picture only costs time and space.
async function smaller(path, file, readPicture) {
  if (!/^image\/(png|jpeg|webp|gif|bmp)$/.test(file.type)) return { path, content: file };
  const image = await createImageBitmap(file).catch(() => null);
  if (!image) return { path, content: file };
  const fits = Math.max(image.width, image.height) <= PICTURE_SIDE && file.size <= PICTURE_BYTES;
  if (fits && /png|jpeg/.test(file.type)) return { path, content: file };
  const { url, data } = await readPicture(file);
  const bytes = Uint8Array.from(atob(data), letter => letter.charCodeAt(0));
  return { path: path.replace(/\.[^./]+$/, '') + (url.startsWith('data:image/png') ? '.png' : '.jpg'), content: new Blob([bytes]) };
}

export function fileParts({ h, icon, button, api, attempt, popMenu, confirmLines, readPicture, showError, day, address }) {
  const progress = h('div', { class: 'projects-muted', role: 'status' });
  let adding = false;

  async function add(projectId, files, changed) {
    if (adding) throw new Error('Wait until the other files are added.');
    const wanted = files.filter(({ path }) => !isSkipped(path));
    if (wanted.length > MAX_AT_ONCE) throw new Error(`Add at most ${MAX_AT_ONCE} files at once.`);
    adding = true;
    const refused = [];
    try {
      for (const [index, { path, file }] of wanted.entries()) {
        progress.textContent = `Adding ${index + 1} of ${wanted.length}: ${path}`;
        try {
          const ready = await smaller(path, file, readPicture);
          await api(`/projects/${projectId}/documents?name=${encodeURIComponent(ready.path)}`, 'POST', ready.content);
        } catch (error) {
          refused.push(error.message.includes(path) ? error.message : `${path}: ${error.message}`);
        }
      }
    } finally {
      adding = false;
      progress.textContent = '';
      await changed();
    }
    if (refused.length) {
      showError(`Not added: ${refused.slice(0, 3).join('. ')}${refused.length > 3 ? `, and ${refused.length - 3} more` : ''}`);
    }
  }

  function choose(projectId, folder, changed) {
    const input = h('input', { type: 'file', multiple: true, webkitdirectory: folder });
    input.addEventListener('change', () => attempt(() => add(projectId,
      [...input.files].map(file => ({ path: file.webkitRelativePath || file.name, file })), changed)));
    input.click();
  }

  function note(item) {
    const type = item.name.includes('.') ? item.name.split('.').pop().toUpperCase() : 'File';
    return [type, sizeText(item.size), `added ${day(item.created_at)}`, item.kind === 'other' && 'no text in it that a chat can read'].filter(Boolean).join(', ');
  }

  function row(projectId, name, text, items, label, changed) {
    const remove = async () => {
      const inside = items.length === 1 ? '' : ` and the ${items.length} files in it`;
      const yes = await confirmLines([`${label}${inside} disappears from this project. Your own copy stays where it is.`],
        { title: `Delete ${label}?`, confirmText: 'Delete', danger: true });
      if (!yes) return;
      await attempt(() => api(`/projects/${projectId}/documents?name=${encodeURIComponent(name)}`, 'DELETE'));
      await changed();
    };
    const menu = h('button', {
      type: 'button', class: 'projects-more', title: 'Actions', 'aria-label': `Actions for ${label}`, 'aria-haspopup': 'menu',
      onclick: event => {
        event.preventDefault();
        popMenu(event, [
          items.length === 1 && items[0].name === name && ['Download', () => h('a', { href: address(items[0]), download: label }).click()],
          ['Delete', remove, true],
        ]);
      },
    }, icon('more', 16));
    return h('div', { class: 'projects-memory-row' }, h('div', {}, label, h('small', {}, text)), menu);
  }

  function section(projectId, documents, open, changed) {
    const rows = topLevel(documents).map(({ name, isFolder, items }) => {
      if (!isFolder) return row(projectId, name, note(items[0]), items, name, changed);
      const size = items.reduce((total, item) => total + item.size, 0);
      const head = row(projectId, name, `Folder, ${items.length} ${items.length === 1 ? 'file' : 'files'}, ${sizeText(size)}`, items, name, changed);
      const details = h('details', { class: 'projects-folder', open: open.has(name) }, h('summary', {}, head),
        items.map(item => row(projectId, item.name, note(item), [item], item.name.slice(name.length + 1), changed)));
      details.addEventListener('toggle', () => open[details.open ? 'add' : 'delete'](name));
      return details;
    });
    const drop = h('div', { class: 'projects-drop' }, 'Drop files or a folder here');
    const node = h('section', { class: 'projects-files' },
      h('div', { class: 'projects-files-head' }, h('h3', {}, `Project files, ${documents.length}`),
        button('Add files', event => popMenu(event, [
          ['Choose files', () => choose(projectId, false, changed)], ['Choose a folder', () => choose(projectId, true, changed)]]))),
      h('p', { class: 'projects-field' }, 'The main chat and all threads can read these. They do not become part of the code.'),
      rows, drop, progress);
    const holds = event => event.dataTransfer.types.includes('Files');
    node.addEventListener('dragover', event => {
      if (!holds(event)) return;
      event.preventDefault();
      drop.classList.add('is-over');
    });
    node.addEventListener('dragleave', () => drop.classList.remove('is-over'));
    node.addEventListener('drop', event => {
      if (!holds(event)) return;
      event.preventDefault();
      drop.classList.remove('is-over');
      // The list of dropped items is empty after the first wait.
      const entries = [...event.dataTransfer.items].map(item => item.webkitGetAsEntry()).filter(Boolean);
      attempt(async () => {
        const found = [];
        for (const entry of entries) found.push(...await readEntry(entry));
        await add(projectId, found, changed);
      });
    });
    return node;
  }

  return { section };
}
