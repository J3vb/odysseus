"""Fetching model files and llama.cpp for Odysseus Companion."""

import hashlib
import io
import json
import urllib.error

import pytest

from scripts import companion_downloads as downloads

COMMIT = "a" * 40
CONTENT = bytes(range(256)) * 40


class Answer(io.BytesIO):
    def __init__(self, content, status=200):
        super().__init__(content)
        self.status = status


def file_for(content=CONTENT, name="model.gguf"):
    checksum = hashlib.sha256(content).hexdigest()
    return {"name": name, "url": "https://files/x", "size": len(content), "sha256": checksum}


def never():
    return False


def fetch_all(url, start=0):
    return Answer(CONTENT[start:], 206 if start else 200)


def run(tmp_path, fetch, cancelled=never, file=None):
    target = tmp_path / "models" / "model.gguf"
    seen = []
    downloads.download(file or file_for(), target, seen.append, cancelled, fetch, pause=0)
    return target, seen


def pages(answers):
    def fetch(url, start=0):
        if url not in answers:
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)
        return Answer(json.dumps(answers[url]).encode())

    return fetch


def test_download_writes_the_file_and_reports(tmp_path):
    target, seen = run(tmp_path, fetch_all)
    assert target.read_bytes() == CONTENT
    assert seen[-1] == len(CONTENT)
    assert list(target.parent.iterdir()) == [target]


def test_download_goes_on_after_a_dropped_connection(tmp_path):
    starts = []

    def drops(url, start=0):
        starts.append(start)
        return Answer(CONTENT[start : start + 4000], 206 if start else 200)

    target, _ = run(tmp_path, drops)
    assert target.read_bytes() == CONTENT
    assert starts == [0, 4000, 8000]


def test_download_starts_over_when_the_server_ignores_the_range(tmp_path):
    part = tmp_path / "models" / "model.gguf.part"
    part.parent.mkdir()
    part.write_bytes(CONTENT[:100])
    target, _ = run(tmp_path, lambda url, start=0: Answer(CONTENT))
    assert target.read_bytes() == CONTENT


def test_damaged_file_is_refused_and_removed(tmp_path):
    with pytest.raises(downloads.DownloadError, match="damaged"):
        run(tmp_path, lambda url, start=0: Answer(b"x" * len(CONTENT)))
    assert list((tmp_path / "models").iterdir()) == []


def test_download_gives_up_without_a_connection(tmp_path):
    calls = []

    def offline(url, start=0):
        calls.append(url)
        raise urllib.error.URLError("offline")

    with pytest.raises(downloads.DownloadError, match="keeps dropping"):
        run(tmp_path, offline)
    assert len(calls) == downloads.ATTEMPTS


def test_cancel_keeps_the_part_for_later(tmp_path):
    with pytest.raises(downloads.Cancelled):
        run(tmp_path, fetch_all, cancelled=lambda: True)
    assert not (tmp_path / "models" / "model.gguf").exists()


def test_model_files_come_from_one_version_with_a_checksum():
    checksum = "b" * 64
    answers = {
        f"{downloads.HUB}/api/models/org/repo": {"sha": COMMIT},
        f"{downloads.HUB}/api/models/org/repo/tree/{COMMIT}/Q4": [
            {"path": "Q4/m.gguf", "size": 7, "lfs": {"oid": checksum}}
        ],
    }
    files = downloads.model_files("org/repo", ["Q4/m.gguf"], pages(answers))
    url = f"{downloads.HUB}/org/repo/resolve/{COMMIT}/Q4/m.gguf"
    assert files == [{"name": "Q4/m.gguf", "url": url, "size": 7, "sha256": checksum}]


@pytest.mark.parametrize(
    ("repo", "name"),
    [
        ("org/repo", "../secret.gguf"),
        ("org/repo", "/etc/x.gguf"),
        ("org/repo", "a/../../x.gguf"),
        ("org/repo", "C:\\x.gguf"),
        ("org/repo", "run.exe"),
        ("../repo", "m.gguf"),
        ("org/repo/more", "m.gguf"),
        ("org/..", "m.gguf"),
    ],
)
def test_strange_names_are_refused_before_any_request(repo, name):
    def fetch(url, start=0):
        raise AssertionError("no request expected")

    with pytest.raises(downloads.DownloadError, match="valid"):
        downloads.model_files(repo, [name], fetch)


def test_missing_file_and_missing_model_are_explained():
    answers = {
        f"{downloads.HUB}/api/models/org/repo": {"sha": COMMIT},
        f"{downloads.HUB}/api/models/org/repo/tree/{COMMIT}": [],
    }
    with pytest.raises(downloads.DownloadError, match="not in this model"):
        downloads.model_files("org/repo", ["m.gguf"], pages(answers))
    with pytest.raises(downloads.DownloadError, match="does not exist"):
        downloads.model_files("org/other", ["m.gguf"], pages(answers))


def asset(name, digest="c" * 64):
    return {
        "name": name,
        "digest": f"sha256:{digest}",
        "browser_download_url": f"https://github.com/{name}",
        "size": 5,
    }


def test_engine_is_the_newest_complete_release():
    engine, libraries = (
        "llama-b12939-bin-win-cuda-13.5-arm64.zip",
        "cudart-llama-bin-win-cuda-13.5-arm64.zip",
    )
    releases = [
        {"assets": [asset("llama-b12941-bin-win-cuda-13.5-arm64.zip")]},
        {"assets": [asset("llama-b12940-bin-win-cuda-13.5-x64.zip")]},
        {"assets": [asset(engine), asset(libraries)]},
    ]
    build, files = downloads.engine_files(pages({downloads.RELEASES: releases}))
    assert build == 12939
    assert [file["name"] for file in files] == [engine, libraries]
    with pytest.raises(downloads.DownloadError, match="no llama.cpp version"):
        downloads.engine_files(pages({downloads.RELEASES: releases[:2]}))


def test_progress_gives_the_time_left_from_where_it_resumed():
    now = [0.0]
    seen = []
    progress = downloads.Progress(1000, seen.append, clock=lambda: now[0])
    progress.report(500)
    now[0] = 10.0
    progress.report(600)
    assert seen[-1] == {"done": 600, "total": 1000, "seconds_left": 40}
