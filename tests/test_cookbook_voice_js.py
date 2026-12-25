"""The voice models in the Laptop tab of the Cookbook."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "cookbookVoice.js"
STATE = {
    "companion": True, "status": "stopped", "voices": ["nathalie", "rdh"],
    "choices": ["nathalie", "rdh", "supertonic"], "settings": {"voice": "rdh"},
    "sizes": {"hearing": 700 << 20, "nathalie": 65 << 20, "rdh": 65 << 20},
}


def rows(tmp_path, **changes):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    (tmp_path / "voice.mjs").write_text(SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
    script = ("import { voiceHtml } from './voice.mjs';"
              f"console.log(voiceHtml({json.dumps({**STATE, **changes})}, bytes => (bytes / 2 ** 30).toFixed(1) + ' GB'))")
    html = subprocess.run(["node", "--input-type=module", "-e", script], cwd=tmp_path, capture_output=True,
                          text=True, encoding="utf-8", check=True, timeout=30).stdout
    return [re.sub(r"<[^>]+>", " ", row) for row in re.findall(r"<li>(.*?)</li>", html)]


def test_every_model_says_if_it_is_used_and_how_big_it_is(tmp_path):
    hearing, nathalie, rdh, supertonic = rows(tmp_path)
    assert "Parakeet v3 In use" in hearing and "0.7 GB on disk" in hearing
    assert "In use" not in nathalie and "65 MB on disk" in nathalie
    assert "In use" in rdh
    assert "Not on this laptop" in supertonic and "on disk" not in supertonic


def test_the_first_voice_is_used_when_the_chosen_one_is_gone(tmp_path):
    _, nathalie, rdh, _ = rows(tmp_path, settings={"voice": "supertonic"})
    assert "In use" in nathalie and "In use" not in rdh


def test_nothing_is_in_use_before_the_download(tmp_path):
    found = rows(tmp_path, status="absent", voices=[], sizes={})
    assert len(found) == 4 and all("Not on this laptop" in row for row in found)


def test_nothing_shows_without_the_companion(tmp_path):
    assert rows(tmp_path, companion=False) == []
