// static/js/projectVoiceSound.js
//
// Runs on the audio thread of the browser: turns the microphone into 16-bit
// samples at 16,000 per second and hands them over in pieces of a quarter second.

const RATE = 16000;
const PIECE = RATE / 4;

class Microphone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / RATE;
    this.piece = new Int16Array(PIECE);
    this.filled = 0;
    this.sum = 0;
    this.count = 0;
    this.passed = 0;
  }

  process([input]) {
    for (const sample of input[0] || []) {
      this.sum += sample;
      this.count += 1;
      this.passed += 1;
      if (this.passed < this.step) continue;
      this.passed -= this.step;
      this.piece[this.filled] = Math.max(-1, Math.min(1, this.sum / this.count)) * 32767;
      this.sum = 0;
      this.count = 0;
      this.filled += 1;
      if (this.filled < PIECE) continue;
      this.port.postMessage(this.piece.buffer, [this.piece.buffer]);
      this.piece = new Int16Array(PIECE);
      this.filled = 0;
    }
    return true;
  }
}

registerProcessor('project-microphone', Microphone);
