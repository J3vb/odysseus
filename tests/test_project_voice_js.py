"""The voice panel of Projects: the parts that work something out, and the sound of the microphone."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[1] / "static" / "js"


def run(script):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True,
                            check=True, timeout=30)
    return json.loads(result.stdout)


def voice(expression):
    source = (FOLDER / "projectVoice.js").read_text(encoding="utf-8").replace("export ", "")
    return run(f"globalThis.window = {{ location: {{ origin: '' }} }};\n{source}\nconsole.log(JSON.stringify({expression}));")


@pytest.mark.parametrize("progress,text", [
    ("null", "Looking up the files"),
    ("{done: 0, total: 0, seconds_left: null}", "Looking up the files"),
    ("{done: 1, total: 3, seconds_left: null}", "Downloading, 33%"),
    ("{done: 1, total: 2, seconds_left: 61}", "Downloading, 50%, 2 min left"),
    ("{done: 99, total: 100, seconds_left: 2}", "Downloading, 99%, less than a minute left"),
])
def test_progress_in_words(progress, text):
    assert voice(f"progressText({progress})") == text


def test_pieces_of_sound_stay_in_order():
    assert voice("[...new Int16Array(joinPieces([new Int16Array([1, 2]).buffer, new Int16Array([3]).buffer]))]") == [1, 2, 3]
    assert voice("[lengthText(20), lengthText(170)]") == ["less than a minute", "3 min"]


@pytest.mark.parametrize("rate", [16_000, 44_100, 48_000])
def test_the_microphone_becomes_16000_samples_per_second(rate):
    source = (FOLDER / "projectVoiceSound.js").read_text(encoding="utf-8")
    pieces, loudest = run(f"""
        let Made; const pieces = [];
        globalThis.sampleRate = {rate};
        globalThis.AudioWorkletProcessor = class {{ port = {{ postMessage: piece => pieces.push(new Int16Array(piece)) }} }};
        globalThis.registerProcessor = (name, made) => {{ Made = made; }};
        {source}
        const microphone = new Made();
        const sound = Float32Array.from({{ length: 128 }}, () => 0.5);
        for (let block = 0; block < {rate} * 2 / 128; block += 1) microphone.process([[sound]]);
        microphone.process([[]]);
        console.log(JSON.stringify([pieces.map(piece => piece.length), pieces[0][100]]));""")
    assert pieces == [4000] * 8
    assert loudest == 16383
