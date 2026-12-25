// The voice models in the Laptop tab of the Cookbook. This only shows them: picking and
// downloading a voice happens in the voice settings of Projects.

const API = '/api/project-voice';
const POLL_MS = 3000;
const MB = 1024 ** 2;
const HEARING = ['Parakeet v3', 'NVIDIA', 'finds the language by itself'];
const VOICES = {
  nathalie: ['Nathalie', 'Piper', 'Belgian Dutch'],
  rdh: ['RDH', 'Piper', 'Belgian Dutch'],
  supertonic: ['Supertonic', 'Supertone', 'Dutch'],
};
const STATUS = {
  running: 'Running',
  stopped: 'Starts when you talk',
  starting: 'Starting',
  installing: 'Downloading',
  absent: 'Not ready',
};

const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const esc = (text) => String(text ?? '').replace(/[&<>"]/g, (letter) => escapes[letter]);

function row([title, ...about], here, used, bytes, size) {
  const tag = !here ? '<span class="lm-tag busy">Not on this laptop</span>' : used ? '<span class="lm-tag good">In use</span>' : '';
  const disk = here && bytes ? `${bytes < 100 * MB ? `${Math.max(1, Math.round(bytes / MB))} MB` : size(bytes)} on disk` : '';
  return `<li><span class="lm-name">${esc(title)}${tag}</span><span class="lm-meta">${[...about, disk].filter(Boolean).map(esc).join(' \u00B7 ')}</span></li>`;
}

export function voiceHtml(now, size) {
  if (!now?.companion) return '';
  const { voices, choices, status } = now;
  const sizes = now.sizes || {};
  // Voice chat takes the first voice when the chosen one is not on the laptop.
  const used = voices.includes(now.settings?.voice) ? now.settings.voice : voices[0];
  const speaking = choices.map((name) => row(VOICES[name] || [name], voices.includes(name), name === used, sizes[name], size));
  return `<div class="admin-card"><div class="lm-head"><h2>Voice</h2><span class="lm-space"></span>`
    + `<span class="lm-state"><i class="lm-dot${status === 'running' ? ' on' : ''}"></i>${esc(STATUS[status] || status)}</span></div>`
    + '<p class="lm-help">Voice chat in Projects uses these models. They run on the processor, so they take no GPU memory. The main model of your project thinks up the answers.</p>'
    + `<h3 class="lm-part">Hearing</h3><ul class="lm-list">${row(HEARING, !!sizes.hearing, true, sizes.hearing, size)}</ul>`
    + `<h3 class="lm-part">Speaking</h3><ul class="lm-list">${speaking.join('')}</ul>`
    + '<div class="lm-foot"><span>Choose or download a voice in the voice settings of Projects.</span></div></div>';
}

export function mountVoice(place, { size }) {
  const poll = async () => {
    if (!place.isConnected) return;
    if (place.parentElement.offsetParent !== null && !document.hidden) {
      try {
        const answer = await fetch(API, { credentials: 'same-origin' });
        if (answer.ok) {
          const html = voiceHtml(await answer.json(), size);
          if (place._shown !== html) {
            place.innerHTML = html;
            place._shown = html;
          }
        }
      } catch {
        // Odysseus can be restarting; the next round tries again.
      }
    }
    setTimeout(poll, POLL_MS);
  };
  setTimeout(poll, 0);
}
