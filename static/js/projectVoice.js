// static/js/projectVoice.js
//
// Talking with a project: the panel under the main chat, the choice of a voice,
// and a microphone that writes down what is said in a field. Hearing and speaking happen on the laptop, through /api/project-voice.

const API = `${window.location.origin}/api/project-voice`;
const WORKLET = '/static/js/projectVoiceSound.js';
const RATE = 16000;
const BARS = 9;
const LOOK_MS = 100;
const MOST_WAITING = 40; // pieces of a quarter second
const TRIES = 5;
const NAMES = {
  nathalie: ['Nathalie', 'Belgian Dutch'],
  rdh: ['RDH', 'Belgian Dutch'],
  supertonic: ['Supertonic', 'Dutch'],
};
const PAUSES = [['quick', 'Quickly'], ['normal', 'Normal'], ['long', 'Longer pause']];
const STATES = {
  starting: ['Starting', 'One moment'],
  listening: ['Listening', 'Take your time'],
  thinking: ['Thinking', ''],
  speaking: ['Speaking', 'Talk to interrupt'],
  muted: ['Microphone off', 'Odysseus does not hear you'],
};

const wait = ms => new Promise(done => setTimeout(done, ms));

async function request(path, method = 'GET', body = undefined, options = {}) {
  const isSound = body instanceof ArrayBuffer;
  const response = await fetch(API + path, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': isSound ? 'application/octet-stream' : 'application/json' } : {},
    body: body && !isSound ? JSON.stringify(body) : body,
    ...options,
  });
  if (response.ok) return response;
  const { detail } = await response.json().catch(() => ({}));
  const error = new Error(typeof detail === 'string' ? detail : `The server answered with ${response.status}`);
  error.status = response.status;
  throw error;
}

const api = async (...args) => (await request(...args)).json();

export function joinPieces(pieces) {
  const all = new Uint8Array(pieces.reduce((total, piece) => total + piece.byteLength, 0));
  let place = 0;
  for (const piece of pieces) {
    all.set(new Uint8Array(piece), place);
    place += piece.byteLength;
  }
  return all.buffer;
}

export function lengthText(seconds) {
  return seconds < 60 ? 'less than a minute' : `${Math.round(seconds / 60)} min`;
}

export function progressText(progress) {
  if (!progress?.total) return 'Looking up the files';
  const percent = Math.floor((progress.done / progress.total) * 100);
  const left = progress.seconds_left;
  const time = left === null || left === undefined ? '' : left < 60 ? ', less than a minute left' : `, ${Math.ceil(left / 60)} min left`;
  return `Downloading, ${percent}%${time}`;
}

function microphoneProblem(error) {
  if (error.name === 'NotAllowedError') return new Error('The browser may not use the microphone. Allow it next to the address of this page.');
  if (error.name === 'NotFoundError') return new Error('No microphone found.');
  return error;
}

// Wait until the program that hears and speaks runs. It stops by itself when nobody talks.
async function wake() {
  let asked = false;
  for (;;) {
    const state = await api('');
    if (state.status === 'running') return;
    if (!state.companion) throw new Error('Odysseus Companion stopped on the laptop.');
    if (asked && !state.waiting && state.status !== 'starting') {
      if (state.error) throw new Error(state.error);
      if (Date.now() - asked > 5000) throw new Error('Voice did not start on the laptop.');
    }
    if (!asked) {
      asked = Date.now();
      await api('', 'POST', { action: 'start' });
    }
    await wait(500);
  }
}

// ── Sound in and out ──

class Sound {
  constructor(onPiece) {
    this.onPiece = onPiece;
    this.playing = [];
    this.until = 0;
    this.turn = 0;
    this.decoding = Promise.resolve();
  }

  async open() {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('The browser only gives the microphone to a page on this laptop (localhost) or on https.');
    }
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
    } catch (error) {
      throw microphoneProblem(error);
    }
    this.speaker = new AudioContext();
    this.loudness = this.speaker.createAnalyser();
    this.loudness.connect(this.speaker.destination);
    try {
      this.connect(new AudioContext({ sampleRate: RATE }));
    } catch {
      // This browser does not change the rate of a microphone itself. The worklet can.
      this.hearing.close();
      this.connect(new AudioContext());
    }
    await this.hearing.audioWorklet.addModule(WORKLET);
    const worklet = new AudioWorkletNode(this.hearing, 'project-microphone', { numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit' });
    worklet.port.onmessage = event => this.onPiece(event.data);
    this.source.connect(worklet);
    await Promise.all([this.hearing.resume(), this.speaker.resume()]);
  }

  connect(context) {
    this.hearing = context;
    this.source = context.createMediaStreamSource(this.stream);
    this.level = context.createAnalyser();
    this.source.connect(this.level);
  }

  mute(muted) {
    for (const track of this.stream.getAudioTracks()) track.enabled = !muted;
  }

  // Sentences follow each other without a gap, in the order in which they came.
  play(text, wav) {
    const { turn } = this;
    const bytes = Uint8Array.from(atob(wav), letter => letter.charCodeAt(0));
    this.decoding = this.decoding.then(async () => {
      const buffer = await this.speaker.decodeAudioData(bytes.buffer);
      if (turn !== this.turn) return;
      const source = this.speaker.createBufferSource();
      source.buffer = buffer;
      source.connect(this.loudness);
      const start = Math.max(this.speaker.currentTime, this.until);
      this.until = start + buffer.duration;
      source.start(start);
      this.playing.push({ text, source, start, end: this.until });
    }).catch(() => {});
  }

  hush() {
    this.turn += 1;
    for (const { source } of this.playing) source.stop();
    this.playing = [];
    this.until = 0;
  }

  now() {
    const time = this.speaker?.currentTime || 0;
    this.playing = this.playing.filter(item => item.end > time);
    return this.playing[0];
  }

  heights(analyser) {
    const levels = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(levels);
    // Speech sits in the low part.
    const share = Math.max(1, Math.floor((levels.length * 4000) / (analyser.context.sampleRate / 2) / BARS));
    return Array.from({ length: BARS }, (_, index) => {
      const part = levels.subarray(index * share, (index + 1) * share);
      return part.reduce((total, level) => total + level, 0) / part.length / 255;
    });
  }

  close() {
    this.hush();
    for (const track of this.stream?.getTracks() || []) track.stop();
    for (const context of [this.hearing, this.speaker]) if (context && context.state !== 'closed') context.close();
  }
}

// ── Speech that becomes text in a field ──

export class Dictation {
  constructor(input, ui, isReady) {
    this.input = input;
    this.ui = ui;
    this.isReady = isReady;
    this.state = 'off';
    this.button = ui.h('button', { type: 'button', class: 'projects-icon-btn voice-write', onclick: () => ui.attempt(() => this.toggle()) }, ui.icon('mic', 18));
    this.show('off');
  }

  show(state) {
    this.state = state;
    const label = { off: 'Record what you say', starting: 'Starting the microphone', on: 'Stop recording', ending: 'Writing down the last words' }[state];
    this.button.title = label;
    this.button.setAttribute('aria-label', label);
    this.button.setAttribute('aria-pressed', String(state === 'on'));
    this.button.dataset.state = state;
  }

  async toggle() {
    if (this.state === 'on') await this.finish();
    else if (this.state === 'off') await this.start();
  }

  async start() {
    this.show('starting');
    const sound = new Sound(piece => {
      if (this.sound !== sound || this.state !== 'on') return;
      this.pieces.push(piece);
      this.send();
    });
    this.sound = sound;
    this.pieces = [];
    this.id = '';
    this.sending = null;
    try {
      if (!await this.isReady()) {
        this.cancel(sound);
        return;
      }
      await sound.open();
      await wake();
      if (this.sound !== sound) return;
      this.id = (await api('/writing', 'POST')).id;
      if (this.sound !== sound) return;
      this.show('on');
      this.input.focus();
    } catch (error) {
      this.cancel(sound);
      throw error;
    }
  }

  // One request at a time, so the words stay in their order.
  send() {
    if (this.sending) return;
    const { sound } = this;
    this.sending = this.take(false).catch(error => {
      if (this.sound !== sound) return;
      this.cancel(sound);
      this.ui.attempt(async () => { throw error; });
    }).finally(() => { this.sending = null; });
  }

  async take(last) {
    const { sound } = this;
    const { text, missed } = await (await request(`/writing/${this.id}/sound${last ? '?last=true' : ''}`, 'POST', joinPieces(this.pieces.splice(0)))).json();
    if (this.sound !== sound) return;
    if (missed) this.ui.attempt(async () => { throw new Error('A part was not understood. Please say it again.'); });
    if (text) this.write(text);
  }

  write(text) {
    const before = this.input.value.trimEnd();
    this.input.value = `${before}${before && ' '}${text}`;
    this.input.dispatchEvent(new Event('input', { bubbles: true }));
  }

  // The words that were just said still come. Whoever sends the field waits for them.
  async finish() {
    if (this.state !== 'on') return;
    const { sound } = this;
    this.show('ending');
    for (const track of sound.stream.getTracks()) track.stop();
    try {
      await this.sending;
      if (this.sound === sound) await this.take(true);
    } finally {
      this.cancel(sound);
    }
  }

  cancel(sound = this.sound) {
    sound?.close();
    if (sound !== this.sound) return;
    this.sound = null;
    this.show('off');
  }
}

// ── The panel and the settings ──

export class ProjectVoice {
  constructor(projectId, pane, ui) {
    this.projectId = projectId;
    this.pane = pane;
    this.ui = ui;
    this.closed = false;
    this.conversations = [];
    this.nodes = new Map();
    this.composer = pane.node.querySelector('.projects-composer');
    const { h, icon } = ui;
    this.talkButton = h('button', {
      type: 'button', class: 'projects-icon-btn', title: 'Talk', 'aria-label': 'Talk', onclick: () => ui.attempt(() => this.talk()),
    }, icon('voice', 18));
    this.dictation = new Dictation(pane.input, ui, () => this.isReady());
    pane.dictation = this.dictation;
    this.composer.insertBefore(this.dictation.button, pane.sendButton);
    this.composer.insertBefore(this.talkButton, pane.sendButton);
    this.leave = () => this.endOnServer(true);
    window.addEventListener('pagehide', this.leave);
    pane.between = id => this.shownAfter(id);
    this.loadConversations();
  }

  async loadConversations() {
    const answer = await api(`/projects/${this.projectId}`).catch(() => null);
    if (!answer || this.closed) return;
    this.conversations = answer.conversations;
    this.pane.render();
  }

  // The words of a conversation stand folded at the place where it started.
  shownAfter(id) {
    const { h } = this.ui;
    return this.conversations.filter(item => item.after_message === id && item.id !== this.id).map(item => {
      const known = this.nodes.get(item.id);
      if (known?.count === item.turns.length) return known.node;
      const node = h('details', { class: 'voice-past' },
        h('summary', {}, `Voice conversation, ${lengthText(item.ended_at - item.started_at)}`),
        h('div', { class: 'voice-turns' }, item.turns.map(turn => h('div', {},
          h('span', { class: 'projects-muted' }, turn.role === 'user' ? 'You: ' : 'Odysseus: '), turn.content))));
      this.nodes.set(item.id, { count: item.turns.length, node });
      return node;
    });
  }

  // Before a conversation

  async talk() {
    if (this.panel || this.settings || !await this.isReady(true)) return;
    this.dictation.cancel();
    await this.start();
  }

  // Without a microphone or the program that hears, the user gets the page to arrange it.
  async isReady(first = false) {
    if (this.panel) throw new Error('You are in a voice conversation. End it first.');
    if (this.settings) return false;
    if (!window.isSecureContext) {
      await this.openSafeAddress();
      return false;
    }
    const state = await api('');
    if (!state.companion) throw new Error('Odysseus Companion is not running on the laptop. Start it from the Start menu of Windows.');
    if (state.voices.length && !['absent', 'installing'].includes(state.status)) return true;
    this.openSettings(state, first);
    return false;
  }

  // A conversation

  async start() {
    this.openPanel();
    const sound = new Sound(piece => this.heard(piece));
    this.sound = sound;
    this.pieces = [];
    this.failures = 0;
    this.sending = false;
    try {
      await sound.open();
      await wake();
      if (this.sound !== sound) return;
      const { id } = await api(`/projects/${this.projectId}`, 'POST');
      if (this.sound !== sound) {
        request(`/talks/${id}`, 'DELETE').catch(() => {});
        return;
      }
      this.id = id;
      this.state = 'listening';
      this.listenTo(id);
    } catch (error) {
      if (this.sound !== sound) return;
      this.stop();
      throw error;
    }
  }

  listenTo(id) {
    this.events = new EventSource(`${API}/talks/${id}/events`);
    this.events.onmessage = message => this.take(JSON.parse(message.data));
    this.events.onerror = () => {
      if (this.events?.readyState === EventSource.CLOSED) this.stop('The conversation stopped.');
    };
  }

  take(event) {
    if (event.type === 'state') this.state = event.state;
    else if (event.type === 'caption') this.setCaption(event.text);
    else if (event.type === 'sound') this.sound.play(event.text, event.wav);
    else if (event.type === 'hush') this.sound.hush();
    else if (event.type === 'problem') this.setCaption(event.text, true);
    else if (event.type === 'end') this.stop();
  }

  async heard(piece) {
    if (!this.id) return;
    this.pieces.push(piece);
    if (this.pieces.length > MOST_WAITING) this.pieces.shift();
    if (this.sending) return;
    this.sending = true;
    const { id } = this;
    while (this.pieces.length && this.id === id) {
      const sound = joinPieces(this.pieces.splice(0));
      try {
        await request(`/talks/${id}/sound`, 'POST', sound);
        this.failures = 0;
      } catch (error) {
        if (this.id !== id) return;
        this.failures += 1;
        if (error.status || this.failures >= TRIES) {
          this.sending = false;
          this.stop(error.status === 404 ? 'The conversation stopped.' : error.message);
          return;
        }
        await wait(500);
      }
    }
    if (this.id === id) this.sending = false;
  }

  setCaption(text, problem = false) {
    this.caption.textContent = text;
    this.caption.classList.toggle('is-error', problem);
  }

  endOnServer(leaving = false) {
    if (this.id) request(`/talks/${this.id}`, 'DELETE', undefined, { keepalive: leaving }).catch(() => {});
  }

  async end() {
    const { id } = this;
    this.id = '';
    this.stop();
    if (id) await request(`/talks/${id}`, 'DELETE').catch(() => {});
    await this.loadConversations();
  }

  stop(problem = '') {
    clearInterval(this.looking);
    this.events?.close();
    this.sound?.close();
    this.panel?.remove();
    this.events = this.sound = this.panel = null;
    const talked = this.id;
    this.id = '';
    this.composer.hidden = false;
    if (problem) this.ui.attempt(async () => { throw new Error(problem); });
    if (this.closed) return;
    if (talked) this.loadConversations();
    if (!this.settings) this.talkButton.focus();
  }

  openPanel() {
    const { h, icon, button } = this.ui;
    this.state = 'starting';
    this.muted = false;
    this.bars = h('div', { class: 'voice-bars', 'aria-hidden': 'true' }, Array.from({ length: BARS }, () => h('span')));
    this.label = h('strong', { role: 'status' });
    this.hint = h('span', { class: 'voice-hint' });
    this.caption = h('p', { class: 'voice-caption' });
    this.muteButton = button('Mute', () => this.toggleMute(), { symbol: 'mic', 'aria-pressed': 'false' });
    this.panel = h('section', { class: 'voice-panel', 'aria-label': 'Voice conversation' },
      h('div', { class: 'voice-now' }, this.bars, this.label, this.hint),
      this.caption,
      h('div', { class: 'voice-buttons' }, this.muteButton,
        button('Voice settings', () => this.ui.attempt(async () => this.openSettings(await api(''), false)), { symbol: 'gear' }),
        button('End', () => this.end(), { symbol: 'close', kind: 'is-main' })),
      h('div', { class: 'voice-local' }, icon('laptop', 14), 'Hearing, thinking and speaking run on this laptop'));
    this.composer.hidden = true;
    this.composer.after(this.panel);
    this.calm = window.matchMedia('(prefers-reduced-motion: reduce)');
    this.looking = setInterval(() => this.look(), LOOK_MS);
    this.look();
    this.panel.querySelector('.is-main').focus();
  }

  toggleMute() {
    if (!this.id) return;
    this.muted = !this.muted;
    this.sound.mute(this.muted);
    this.muteButton.lastChild.textContent = this.muted ? 'Microphone on' : 'Mute';
    this.muteButton.setAttribute('aria-pressed', String(this.muted));
    this.look();
  }

  look() {
    const said = this.sound?.now();
    if (said && said.text !== this.caption.textContent) this.setCaption(said.text);
    const state = said ? 'speaking' : this.state === 'listening' && this.muted ? 'muted' : this.state;
    const [label, hint] = STATES[state];
    if (this.panel.dataset.state !== state) {
      this.panel.dataset.state = state;
      this.label.textContent = label;
    }
    this.hint.textContent = said && this.muted ? 'Your microphone is off' : hint;
    const analyser = state === 'speaking' ? this.sound.loudness : state === 'listening' ? this.sound?.level : null;
    const heights = analyser && !this.calm.matches ? this.sound.heights(analyser) : Array(BARS).fill(analyser ? 0.35 : 0.08);
    heights.forEach((height, index) => {
      this.bars.children[index].style.height = `${Math.round(4 + 36 * height)}px`;
    });
  }

  // A browser gives the microphone only to localhost or https, so another computer needs the https address.
  async openSafeAddress() {
    const response = await fetch('/api/home-https', { method: 'POST', credentials: 'same-origin' });
    const { url, detail } = await response.json().catch(() => ({}));
    if (!url) throw new Error(`The browser only gives the microphone to a page on localhost or on https. ${detail || ''}`.trim());
    if (this.closed || this.settings) return;
    const { h, icon, button } = this.ui;
    const href = url + (this.ui.address || `/?project=${encodeURIComponent(this.projectId)}`);
    const link = h('a', { class: 'projects-btn is-main', href }, icon('voice', 14), 'Open the safe address');
    const step = (title, text) => h('li', {}, h('strong', {}, title), h('span', { class: 'projects-muted' }, text));
    this.settings = h('div', { class: 'voice-settings' },
      h('div', {}, h('h2', {}, 'Talk from this computer'),
        h('p', {}, 'The browser only gives the microphone to a safe address (https). Odysseus has one in your home network.')),
      h('ol', { class: 'voice-steps' },
        step('Open the safe address', h('a', { href }, url)),
        step('The browser warns you: go on', 'Choose Advanced, then continue. The warning is normal here: your own laptop made the certificate, so the browser does not know it.'),
        step('Click Talk again', 'Save the new address as a bookmark. All of Odysseus works there.')),
      h('div', { class: 'voice-buttons' }, link, button('Cancel', () => this.closeSettings())),
      h('details', { class: 'voice-past' }, h('summary', {}, 'Never see the warning again on this computer'),
        h('div', { class: 'voice-turns' },
          h('span', {}, '1. ', h('a', { href: '/api/home-https/certificate', download: 'odysseus.crt' }, 'Download the certificate'), ' and open the file.'),
          h('span', {}, '2. In Windows, choose Install Certificate, then Current User.'),
          h('span', {}, '3. Choose Place all certificates in the following store, then Trusted Root Certification Authorities.'),
          h('span', {}, '4. Close the browser completely and open it again.'))));
    this.pane.node.hidden = true;
    this.pane.node.after(this.settings);
    link.focus();
  }

  // The choice of a voice

  openSettings(state, first) {
    if (this.settings) return;
    this.settings = this.ui.h('div', { class: 'voice-settings' });
    this.first = first;
    this.picked = state.settings.voice || state.voices[0] || state.choices[0];
    this.pane.node.hidden = true;
    this.pane.node.after(this.settings);
    this.showSettings(state);
    this.settings.querySelector('input:checked')?.focus();
  }

  closeSettings() {
    clearTimeout(this.watching);
    this.settings?.remove();
    this.settings = null;
    this.pane.node.hidden = false;
  }

  change(values) {
    return this.ui.attempt(async () => this.showSettings(await api('/settings', 'PATCH', values)));
  }

  showSettings(state) {
    if (!this.settings) return;
    const { h, icon, button } = this.ui;
    const { settings } = state;
    // After an update the program itself can be missing while the voice is there.
    const here = state.voices.includes(this.picked) && state.status !== 'absent';
    const installing = state.status === 'installing' || (this.installing && state.waiting);
    const focused = this.settings.contains(document.activeElement) ? document.activeElement.dataset.key : '';
    const voices = state.choices.map(name => {
      const [title, language] = NAMES[name] || [name, ''];
      return h('div', { class: `voice-choice${name === this.picked ? ' is-on' : ''}` },
        h('label', {},
          h('input', {
            type: 'radio', name: 'project-voice', value: name, checked: name === this.picked, disabled: installing, 'data-key': `voice-${name}`,
            onchange: () => {
              this.picked = name;
              if (state.voices.includes(name)) this.change({ voice: name });
              else this.showSettings(state);
            },
          }),
          h('span', {}, h('strong', {}, title), h('span', { class: 'projects-muted' }, state.voices.includes(name) ? language : `${language}, not on this laptop yet`))),
        state.voices.includes(name) && button('Listen', event => this.sample(name, event.currentTarget), { symbol: 'play', 'data-key': `listen-${name}` }));
    });
    const pauses = PAUSES.map(([value, label]) => h('button', {
      type: 'button', 'aria-pressed': String(settings.pause === value), 'data-key': `pause-${value}`, onclick: () => this.change({ pause: value }),
    }, label));
    const news = h('input', { type: 'checkbox', checked: settings.news, 'data-key': 'news', onchange: () => this.change({ news: news.checked }) });
    this.settings.replaceChildren(
      h('div', {}, h('h2', {}, 'Talk with your projects'), h('p', {}, 'Listening and speaking run on your own laptop. When the main chat uses a cloud model, your wishes go there as text.')),
      h('div', { class: 'voice-part', role: 'radiogroup', 'aria-label': 'Choose a voice' }, h('strong', {}, 'Choose a voice'), voices),
      h('div', { class: 'voice-part' }, h('strong', {}, 'Answer after I stop talking'),
        h('span', { class: 'projects-muted' }, 'Choose a longer pause when you like to think while you talk.'),
        h('div', { class: 'voice-pauses' }, pauses)),
      h('label', { class: 'voice-news' }, news, h('span', {}, h('strong', {}, 'Say it when a thread needs me'),
        h('span', { class: 'projects-muted' }, 'Only during a conversation, and never while you are talking.'))),
      ...(state.error ? [h('div', { class: 'is-error', role: 'alert' }, state.error)] : []),
      installing
        ? h('div', { class: 'voice-buttons' },
          h('div', { class: 'voice-progress' }, h('span', { role: 'status' }, progressText(state.progress)),
            h('progress', { max: state.progress?.total || 1, value: state.progress?.done || 0, 'aria-label': 'Download' })),
          button('Stop', () => this.ui.attempt(() => api('', 'POST', { action: 'cancel' })), { symbol: 'stop', 'data-key': 'cancel' }))
        : h('div', { class: 'voice-buttons' },
          !here && button(this.first ? 'Download and start' : 'Download', () => this.install(), { kind: 'is-main', 'data-key': 'main' }),
          here && this.first && button('Start talking', () => this.finish(), { kind: 'is-main', 'data-key': 'main' }),
          button(here && !this.first ? 'Done' : 'Cancel', () => this.closeSettings(), { 'data-key': 'close' }),
          !here && h('span', { class: 'projects-muted voice-size' }, icon('laptop', 14), state.voices.length && state.status !== 'absent' ? 'One time, at most 150 MB' : 'One time, less than 1 GB')));
    if (focused) this.settings.querySelector(`[data-key="${focused}"]`)?.focus();
    clearTimeout(this.watching);
    if (installing) this.watching = setTimeout(() => this.watchInstall(), 1000);
    else this.installing = false;
  }

  install() {
    return this.ui.attempt(async () => {
      this.installing = true;
      this.showSettings(await api('', 'POST', { action: 'install', voice: this.picked }));
    });
  }

  async watchInstall() {
    const state = await api('').catch(() => null);
    if (!this.settings) return;
    if (!state) {
      this.watching = setTimeout(() => this.watchInstall(), 2000);
      return;
    }
    const wanted = this.installing;
    this.showSettings(state);
    if (wanted && !this.installing && this.first && state.voices.includes(this.picked) && !state.error) await this.finish();
  }

  finish() {
    this.closeSettings();
    return this.ui.attempt(() => this.start());
  }

  async sample(name, control) {
    control.disabled = true;
    await this.ui.attempt(async () => {
      await wake();
      const url = URL.createObjectURL(await (await request(`/voices/${name}`, 'POST')).blob());
      this.playing?.pause();
      this.playing = new Audio(url);
      this.playing.onended = () => URL.revokeObjectURL(url);
      await this.playing.play();
    });
    control.disabled = false;
  }

  close() {
    this.closed = true;
    window.removeEventListener('pagehide', this.leave);
    this.playing?.pause();
    this.dictation.cancel();
    this.endOnServer();
    this.closeSettings();
    this.stop();
  }
}
