"""Odysseus Companion: fetch files for local models and check that they arrived whole.

Only huggingface.co (models) and the official llama.cpp releases on GitHub are used.
A download that stops halfway continues where it was the next time.
"""

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

HUB = "https://huggingface.co"
RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10"
REPO = re.compile(r"[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}")
FILE = re.compile(r"[A-Za-z0-9][\w.+-]*(/[A-Za-z0-9][\w.+-]*)*\.gguf")
ENGINE = re.compile(r"llama-b(\d+)-bin-win-cuda-([\d.]+)-arm64\.zip")
SHA256 = re.compile(r"[0-9a-f]{64}")
CHUNK = 1 << 20
TIMEOUT = 60
ATTEMPTS = 6
REPORT_SECONDS = 1


class DownloadError(Exception):
    """Says in plain words why a download cannot go on."""


class Cancelled(Exception):
    pass


def open_url(url, start=0):
    headers = {"User-Agent": "odysseus-companion"}
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)


def get_json(url, fetch=open_url):
    try:
        with fetch(url) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise DownloadError("This model needs a Hugging Face login.") from error
        if error.code == 404:
            raise DownloadError("This model does not exist on Hugging Face.") from error
        raise DownloadError(f"The website answered with error {error.code}.") from error
    except (OSError, ValueError) as error:
        raise DownloadError("No connection to the website.") from error


def model_files(repo, wanted, fetch=open_url):
    """Look up the size and checksum of each wanted file, all from one version of the repo."""
    if not REPO.fullmatch(repo) or not wanted or not all(FILE.fullmatch(name) for name in wanted):
        raise DownloadError("This is not a valid model.")
    commit = get_json(f"{HUB}/api/models/{repo}", fetch).get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DownloadError("Hugging Face gave an answer that Odysseus does not understand.")
    folders = {name.rpartition("/")[0] for name in wanted}
    known = {}
    for folder in folders:
        path = f"/{urllib.parse.quote(folder)}" if folder else ""
        for entry in get_json(f"{HUB}/api/models/{repo}/tree/{commit}{path}", fetch):
            known[entry.get("path")] = entry
    files = []
    for name in wanted:
        entry = known.get(name) or {}
        checksum = (entry.get("lfs") or {}).get("oid", "")
        if not SHA256.fullmatch(checksum):
            raise DownloadError(f"{name} is not in this model any more.")
        url = f"{HUB}/{repo}/resolve/{commit}/{urllib.parse.quote(name)}"
        files.append({"name": name, "url": url, "size": entry["size"], "sha256": checksum})
    return files


def engine_files(fetch=open_url):
    """Return the build number and files of the newest official llama.cpp for this laptop."""
    for release in get_json(RELEASES, fetch):
        assets = {asset["name"]: asset for asset in release.get("assets", [])}
        for name in assets:
            match = ENGINE.fullmatch(name)
            libraries = match and f"cudart-llama-bin-win-cuda-{match[2]}-arm64.zip"
            if not libraries or libraries not in assets:
                continue
            files = []
            for part in (name, libraries):
                checksum = (assets[part].get("digest") or "").removeprefix("sha256:")
                if not SHA256.fullmatch(checksum):
                    break
                files.append(
                    {
                        "name": part,
                        "url": assets[part]["browser_download_url"],
                        "size": assets[part]["size"],
                        "sha256": checksum,
                    }
                )
            else:
                return int(match[1]), files
    raise DownloadError("There is no llama.cpp version for this laptop right now.")


def checksum_of(path, cancelled):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK):
            if cancelled():
                raise Cancelled
            digest.update(chunk)
    return digest.hexdigest()


def fetch_part(file, part, report, cancelled, fetch):
    """Add what is still missing to the partial file."""
    start = part.stat().st_size if part.exists() else 0
    if start >= file["size"]:
        return
    with fetch(file["url"], start) as answer:
        # A server that ignores the range sends the whole file again.
        resumed = start and answer.status == 206
        done = start if resumed else 0
        with part.open("ab" if resumed else "wb") as target:
            while chunk := answer.read(CHUNK):
                if cancelled():
                    raise Cancelled
                target.write(chunk)
                done += len(chunk)
                report(done)


def download(file, target, report, cancelled, fetch=open_url, pause=5):
    """Fetch one file to target, going on after a dropped connection."""
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    failures, reached = 0, 0
    while True:
        try:
            fetch_part(file, part, report, cancelled, fetch)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403, 404):
                raise DownloadError("This file cannot be downloaded any more.") from error
        except OSError as error:
            if part.exists() and getattr(error, "errno", None) == 28:
                raise DownloadError("The disk is full.") from error
        size = part.stat().st_size if part.exists() else 0
        if size >= file["size"]:
            break
        failures = 0 if size > reached else failures + 1
        reached = max(size, reached)
        if failures >= ATTEMPTS:
            raise DownloadError("The connection keeps dropping. Try again later.")
        for _ in range(pause):
            if cancelled():
                raise Cancelled
            time.sleep(1)
    if checksum_of(part, cancelled) != file["sha256"]:
        part.unlink()
        raise DownloadError("The file arrived damaged. Try again.")
    os.replace(part, target)


class Progress:
    """Turn bytes into a speed and a time that do not jump about."""

    def __init__(self, total, on_change, clock=time.monotonic):
        self.total = total
        self._on_change = on_change
        self._clock = clock
        self._started = clock()
        self._first = None
        self._told = float("-inf")

    def report(self, done):
        now = self._clock()
        if self._first is None:
            self._first, self._started = done, now
        if now - self._told < REPORT_SECONDS and done < self.total:
            return
        self._told = now
        seconds = now - self._started
        speed = (done - self._first) / seconds if seconds > 0 else 0
        left = round((self.total - done) / speed) if speed > 0 else None
        self._on_change({"done": done, "total": self.total, "seconds_left": left})
