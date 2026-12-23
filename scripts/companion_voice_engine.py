"""Odysseus Companion: hear and speak on this laptop with sherpa-onnx.

A process of its own on the processor, so a crash in the speech libraries does not take
Odysseus Companion along and the memory is free again when it stops. companion_voice.py
downloads the models and starts it. Only Odysseus, which knows the key, may use it.
"""

import argparse
import hmac
import io
import json
import os
import re
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RATE = 16_000
# Only for speaking. The hearing model finds out the language itself.
LANGUAGE = "nl"
# A short gap ends a piece of speech. Odysseus decides how long a pause ends the turn.
PIECE_SECONDS = 0.4
# Long speech is cut, so the text does not come all at the end.
LONGEST_PIECE_SECONDS = 25
# Speech is only recognised as such when it already goes on, so a bit before it belongs to it.
LEAD_SECONDS = 0.3
KEEP_SECONDS = LONGEST_PIECE_SECONDS + 15
# A shorter piece without words is a cough or a click, not a sentence that got lost.
MISSED_SECONDS = 1
MOST_AUDIO_BYTES = RATE * 2 * 60
MOST_TEXT = 1_000
IDLE_SECONDS = 15 * 60
VOICE = re.compile(r"[a-z0-9-]{1,40}")


class Ears:
    """Find speech in the sound of the microphone and turn it into text."""

    def __init__(self, vad, transcribe, numpy):
        self._vad = vad
        self._transcribe = transcribe
        self._numpy = numpy
        self.start()

    def start(self):
        self._vad.reset()
        self._rest = b""
        self._recent = self._numpy.zeros(0, dtype="float32")
        self._heard_samples = 0
        self._speech_end = 0

    def listen(self, sound):
        """Take the next 16-bit samples. Tells what was said and how long it is quiet since."""
        sound = self._rest + sound
        whole = len(sound) - len(sound) % 2
        self._rest = sound[whole:]
        samples = self._numpy.frombuffer(sound[:whole], dtype="<i2").astype("float32") / 32768
        self._vad.accept_waveform(samples)
        self._heard_samples += len(samples)
        self._recent = self._numpy.concatenate((self._recent, samples))[-KEEP_SECONDS * RATE :]
        texts, missed = [], False
        while not self._vad.empty():
            piece = self._vad.front
            end = piece.start + len(piece.samples)
            text = self._understand(self._cut(piece.start, end))
            if text:
                texts.append(text)
            elif end - piece.start >= MISSED_SECONDS * RATE:
                missed = True
            self._speech_end = end
            self._vad.pop()
        speaking = self._vad.is_speech_detected()
        quiet = 0 if speaking else (self._heard_samples - self._speech_end) / RATE
        return {"speaking": speaking, "heard": texts, "missed": missed, "quiet": round(quiet, 2)}

    def _cut(self, start, end):
        before = self._heard_samples - len(self._recent)
        start = max(self._speech_end, start - int(LEAD_SECONDS * RATE), before)
        return self._recent[start - before : end - before]

    def _understand(self, samples):
        """The hearing model sometimes gives nothing for a clear sentence. A small change helps then."""
        silence = self._numpy.zeros(RATE // 4, dtype="float32")
        for attempt in (samples, self._numpy.concatenate((silence, samples, silence)), samples * 0.5):
            text = self._transcribe(attempt).strip()
            if text:
                return text
        return ""


def to_wav(samples, rate, numpy):
    sound = (numpy.clip(numpy.asarray(samples), -1, 1) * 32767).astype("<i2").tobytes()
    target = io.BytesIO()
    with wave.open(target, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(sound)
    return target.getvalue()


class Mouth:
    """Speak with one of the downloaded voices."""

    def __init__(self, folder, load, numpy):
        self._folder = folder
        self._load = load
        self._numpy = numpy
        self._name = ""
        self._speak = None

    def speak(self, name, text):
        if not VOICE.fullmatch(name) or not (self._folder / name).is_dir():
            raise ValueError("This voice is not on the laptop.")
        if name != self._name:
            self._speak, self._name = self._load(self._folder / name), name
        samples, rate = self._speak(text)
        return to_wav(samples, rate, self._numpy)


def threads():
    return max(2, min(8, (os.cpu_count() or 4) // 2))


def load_ears(folder):
    import numpy
    import sherpa_onnx

    settings = sherpa_onnx.VadModelConfig()
    settings.silero_vad.model = str(folder / "packages/silero_vad/data/silero_vad.onnx")
    settings.silero_vad.min_silence_duration = PIECE_SECONDS
    settings.silero_vad.max_speech_duration = LONGEST_PIECE_SECONDS
    settings.sample_rate = RATE
    vad = sherpa_onnx.VoiceActivityDetector(settings, buffer_size_in_seconds=120)
    hearing = folder / "hearing/parakeet-v3"
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(hearing / "encoder.int8.onnx"),
        decoder=str(hearing / "decoder.int8.onnx"),
        joiner=str(hearing / "joiner.int8.onnx"),
        tokens=str(hearing / "tokens.txt"),
        num_threads=threads(),
        model_type="nemo_transducer",
    )

    def transcribe(samples):
        stream = recognizer.create_stream()
        stream.accept_waveform(RATE, samples)
        recognizer.decode_stream(stream)
        return stream.result.text

    transcribe(numpy.zeros(RATE, dtype="float32"))  # The first time is slow.
    return Ears(vad, transcribe, numpy)


def load_voice(folder):
    import sherpa_onnx

    settings = sherpa_onnx.OfflineTtsConfig()
    settings.model.num_threads = threads()
    extra = {}
    if (folder / "vocoder.int8.onnx").exists():
        model = settings.model.supertonic
        model.duration_predictor = str(folder / "duration_predictor.int8.onnx")
        model.text_encoder = str(folder / "text_encoder.int8.onnx")
        model.vector_estimator = str(folder / "vector_estimator.int8.onnx")
        model.vocoder = str(folder / "vocoder.int8.onnx")
        model.tts_json = str(folder / "tts.json")
        model.unicode_indexer = str(folder / "unicode_indexer.bin")
        model.voice_style = str(folder / "voice.bin")
        extra = {"lang": LANGUAGE}
    else:
        model = settings.model.vits
        model.model = str(next(folder.glob("*.onnx")))
        model.tokens = str(folder / "tokens.txt")
        model.data_dir = str(folder / "espeak-ng-data")
    if not settings.validate():
        raise ValueError("The files of this voice are not complete.")
    speech = sherpa_onnx.OfflineTts(settings)

    def speak(text):
        options = sherpa_onnx.GenerationConfig()
        if extra:
            options.extra = extra
        sound = speech.generate(text, options)
        return sound.samples, sound.sample_rate

    return speak


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *_):
        pass

    def _answer(self, status, content, kind="application/json"):
        body = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        given = self.headers.get("Authorization", "").encode()
        if hmac.compare_digest(given, b"Bearer " + self.server.key.encode()):
            return True
        self.close_connection = True
        self._answer(401, {"error": "Wrong key"})
        return False

    def do_GET(self):
        if self._allowed():
            known = self.path == "/health"
            self._answer(200 if known else 404, {"version": self.server.version} if known else {})

    def do_POST(self):
        if not self._allowed():
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MOST_AUDIO_BYTES:
            self.close_connection = True
            self._answer(413, {"error": "Too much at once"})
            return
        body = self.rfile.read(int(length))
        self.server.used = time.monotonic()
        try:
            self._do(body)
        except ValueError as error:
            self._answer(400, {"error": str(error)})
        except Exception as error:
            self._answer(500, {"error": f"{error.__class__.__name__}: {error}"})

    def _do(self, body):
        if self.path == "/start":
            with self.server.hearing:
                self.server.ears.start()
            self._answer(200, {})
        elif self.path == "/listen":
            with self.server.hearing:
                self._answer(200, self.server.ears.listen(body))
        elif self.path == "/speak":
            wanted = json.loads(body)
            text = str(wanted.get("text") or "").strip()[:MOST_TEXT]
            if not text:
                raise ValueError("There is nothing to say.")
            with self.server.speaking:
                sound = self.server.mouth.speak(str(wanted.get("voice") or ""), text)
            self._answer(200, sound, "audio/wav")
        elif self.path == "/stop":
            self._answer(200, {})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._answer(404, {"error": "Not found"})


class Engine(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, key, version, ears, mouth):
        super().__init__(("127.0.0.1", port), Handler)
        self.key, self.version, self.ears, self.mouth = key, version, ears, mouth
        self.hearing, self.speaking = threading.Lock(), threading.Lock()
        self.used = time.monotonic()

    def service_actions(self):
        if time.monotonic() - self.used > IDLE_SECONDS:
            threading.Thread(target=self.shutdown, daemon=True).start()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--version", default="")
    args = parser.parse_args()

    import numpy

    ears = load_ears(args.folder)
    mouth = Mouth(args.folder / "voices", load_voice, numpy)
    key = args.key_file.read_text(encoding="utf-8").strip()
    with Engine(args.port, key, args.version, ears, mouth) as engine:
        engine.serve_forever()


if __name__ == "__main__":
    main()
