"""Look at the page of a project in a real browser. Runs inside the box of a thread, as one command.

Odysseus sends this file as the text of a command, see page_check.py, because a command in the box cannot read the
code of Odysseus. So it uses only the standard library and nothing else of Odysseus. It starts the page of the project,
or serves its files itself, opens it in Chromium, clicks what was asked, and prints what the console said and a
screenshot. Everything it started ends with the command.

    python3 -I -c "<this file>" '{"command": "npm run dev", "address": "http://localhost:5173/"}'
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

MARK = "@@odysseus-page-check@@"
START_S, LOAD_S, STEP_S, SETTLE_S, AFTER_CLICK_S, ANSWER_S = 90, 30, 8, 2, 0.7, 60
MAX_WAIT_S, MAX_CLICKS, MAX_FILLS, MAX_ERRORS, MAX_ERROR_CHARS, MAX_OUTPUT_CHARS = 30, 10, 10, 12, 400, 3_000
MAX_SERVER_ERROR_CHARS, MAX_PAGE_TEXT_CHARS, MAX_DIALOGS = 1_500, 800, 5
SIZE, MIN_SIDE, MAX_SIDE = (1280, 800), 200, 2_000
_SERVER_ERROR = re.compile(r"Traceback|ERR!|500 Internal Server Error|\b(?:CRITICAL|FATAL|ERROR)\b|\bException\b|\bError(?::|\s*\()|(?:\w+Error|\w+Exception):")
# A screenshot with many colours is large as a .png. Above this it is made again as a .jpg, less sharp each time.
MAX_PICTURE_CHARS = 4_000_000
_BROWSERS = ("chromium", "chromium-browser", "google-chrome", "chrome")
# Without a graphics card the browser draws 3D itself. A game is an empty page without this.
_DRAWS_3D = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist")
# For a browser that stops when it has to do that. It still shows every page that has no 3D.
_NO_3D = ("--disable-gpu",)
# Chromium reads from 3 and writes to 4. This puts the two ends of its pipes there, whatever numbers they had, and then
# becomes the browser. First a copy of each above 9, because one end can stand where the other has to go.
_ON_3_AND_4 = """import fcntl, os, sys
theirs = [int(number) for number in sys.argv[1:3]]
copies = [fcntl.fcntl(number, fcntl.F_DUPFD, 10) for number in theirs]
os.dup2(copies[0], 3)
os.dup2(copies[1], 4)
for number in {*theirs, *copies} - {3, 4}:
    os.close(number)
try:
    os.execvp(sys.argv[3], sys.argv[3:])
except OSError as exc:
    sys.exit(f"{sys.argv[3]} did not start: {exc}")
"""
# First as a CSS selector, then as the text on something visible. What has the least other text around it wins, so a
# button with exactly that text wins from one that only holds it. Of two with the same text the inner one wins.
_FIND = """(wanted => {
  const seen = item => item.getClientRects().length && getComputedStyle(item).visibility !== 'hidden';
  const clean = text => (text || '').replace(/\\s+/g, ' ').trim();
  const label = item => clean(item.matches('input, textarea, select') ? item.value || item.placeholder : item.innerText)
    || clean(item.getAttribute('aria-label')) || clean(item.title);
  const isText = wanted.startsWith('text=');
  let found = null;
  if (!isText) {
    try { found = [...document.querySelectorAll(wanted)].find(seen) || null; } catch { found = null; }
  }
  if (!found) {
    const text = clean(isText ? wanted.slice(5) : wanted).toLowerCase();
    let best = null;
    for (const item of text ? document.querySelectorAll('body *') : []) {
      if (!seen(item)) continue;
      const own = label(item).toLowerCase();
      if (!own.includes(text)) continue;
      if (!best || own.length < best.size || (own.length === best.size && best.item.contains(item))) best = { item, size: own.length };
    }
    found = best && best.item;
  }
  if (!found) return null;
  found.scrollIntoView({ block: 'center', inline: 'center' });
  const box = found.getBoundingClientRect();
  return { x: box.left + box.width / 2, y: box.top + box.height / 2, name: label(found).slice(0, 80) || found.tagName.toLowerCase() };
})"""
_FILL = """((wanted, value) => {
  const seen = item => item.getClientRects().length && getComputedStyle(item).visibility !== 'hidden';
  const clean = text => (text || '').replace(/\\s+/g, ' ').trim();
  const isField = item => item.matches('input, textarea, select, [contenteditable=""], [contenteditable="true"]');
  const labelText = item => {
    const labels = item.labels ? [...item.labels].map(el => clean(el.innerText)).filter(Boolean).join(' ') : '';
    return labels || clean(item.placeholder) || clean(item.getAttribute('aria-label')) || clean(item.title) || clean(item.name) || clean(item.id);
  };
  let found = null;
  try {
    for (const item of document.querySelectorAll(wanted)) {
      if (!seen(item)) continue;
      found = isField(item) ? item : item.querySelector('input, textarea, select, [contenteditable=""], [contenteditable="true"]');
      if (found && seen(found)) break;
      found = null;
    }
  } catch { found = null; }
  if (!found) {
    const text = clean(wanted).toLowerCase();
    let best = null;
    for (const item of text ? document.querySelectorAll('input, textarea, select, [contenteditable=""], [contenteditable="true"]') : []) {
      if (!seen(item)) continue;
      const own = labelText(item).toLowerCase();
      if (!own.includes(text)) continue;
      if (!best || own.length < best.size) best = { item, size: own.length };
    }
    found = best && best.item;
  }
  if (!found) return null;
  found.scrollIntoView({ block: 'center', inline: 'center' });
  found.focus();
  if (found.tagName === 'SELECT') {
    const opt = [...found.options].find(o => o.value === value) || [...found.options].find(o => clean(o.text).toLowerCase() === clean(value).toLowerCase());
    const next = opt ? opt.value : value;
    const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    if (desc && desc.set) desc.set.call(found, next); else found.value = next;
  } else if (found.isContentEditable) {
    found.textContent = value;
  } else {
    const proto = found.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(found, value); else found.value = value;
  }
  found.dispatchEvent(new Event('input', { bubbles: true }));
  found.dispatchEvent(new Event('change', { bubbles: true }));
  return { name: labelText(found).slice(0, 80) || found.tagName.toLowerCase() };
})"""


class Stop(Exception):
    """The page could not be looked at. The text is for the model."""


class Refused(Stop):
    """The browser did not do one thing, such as running a script while the page moves to another address."""


class Gone(Stop):
    """The browser itself stopped."""


def _free(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=1).close()
    except OSError:
        return True
    return False


def _end(process: subprocess.Popen) -> None:
    """End a program and everything that it started, also what goes on after the program itself has ended."""
    for sign in (signal.SIGTERM, signal.SIGKILL):
        until = time.monotonic() + 3
        try:
            os.killpg(process.pid, sign)
            while time.monotonic() < until:
                process.poll()  # an ended program keeps its place in the group until someone asks how it ended
                os.killpg(process.pid, 0)
                time.sleep(0.05)
        except (ProcessLookupError, PermissionError):
            return


def _tail(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read()[-MAX_OUTPUT_CHARS:].strip()
    except OSError:
        return ""


def _server_errors(path: str) -> str:
    """Extract error or traceback lines with context from a server log, capped at MAX_SERVER_ERROR_CHARS."""
    text = _tail(path)
    if not text:
        return ""
    lines = text.splitlines()
    hits = [idx for idx, line in enumerate(lines) if _SERVER_ERROR.search(line)]
    if not hits:
        return ""
    ranges: list[list[int]] = []
    for idx in hits:
        lo, hi = max(0, idx - 2), min(len(lines), idx + 4)
        while hi < len(lines) and (lines[hi][:1] in (" ", "\t") or lines[hi].lstrip().startswith(('File "', "at "))):
            hi += 1
        if ranges and lo <= ranges[-1][1] + 2:
            ranges[-1][1] = max(ranges[-1][1], hi)
        else:
            ranges.append([lo, hi])
    joined = "\n...\n".join("\n".join(lines[lo:hi]) for lo, hi in ranges).strip()
    return joined[-MAX_SERVER_ERROR_CHARS:].strip()


def launch(words: list[str], reads: int, writes: int, **how) -> subprocess.Popen:
    """Start a program that reads from 3 and writes to 4, as Chromium does. Here those two ends have the numbers given."""
    return subprocess.Popen([sys.executable or "python3", "-I", "-c", _ON_3_AND_4, str(reads), str(writes), *words],
                            pass_fds=(reads, writes), stdin=subprocess.DEVNULL, start_new_session=True, **how)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_) -> None:
        pass


def serve_files(folder: str) -> str:
    """The files of the project as a site on this computer only. A page with modules does not work from a file itself."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=folder))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}/"


def check_files(folder: str, address: str) -> None:
    """Stop when the files of the project have no page at this address. The server would show a list of files instead."""
    names = [name for name in urllib.parse.unquote(urllib.parse.urlsplit(address).path).split("/") if name not in ("", ".", "..")]
    place = os.path.join(folder, *names)
    if os.path.isdir(place) and not any(os.path.isfile(os.path.join(place, name)) for name in ("index.html", "index.htm")):
        raise Stop(f"There is no index.html in {'/'.join(names) or 'the first folder of your copy'}, so there is no page to open there. "
                   "Give the page, such as game/index.html. When this project needs a command to start its page, tell the user to "
                   "fill it in: in the settings of the project, under Commands, at Page check.")


def start(command: str, address: str, folder: str) -> subprocess.Popen:
    """Start the page of the project and wait until it listens."""
    parts = urllib.parse.urlsplit(address)
    host, port = parts.hostname or "localhost", parts.port or 80
    if not _free(host, port):
        raise Stop(f"Something else already listens at {address}, so the page of this copy cannot start there. Try again in a minute.")
    log = os.path.join(folder, "start.log")
    with open(log, "wb") as output:
        # BROWSER=none: a start command often opens a browser itself, and there is no screen here.
        process = subprocess.Popen(["bash", "-c", command], stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                   start_new_session=True, env={**os.environ, "BROWSER": "none"})
    until, gone_at = time.monotonic() + START_S, 0.0
    while True:
        listens, now = not _free(host, port), time.monotonic()
        gone_at = gone_at or (now if process.poll() is not None else 0.0)
        # A command that ended well can have left the server running. One that failed did not: what listens then is
        # the page of another thread, because all threads share these addresses.
        if gone_at and (process.returncode or (not listens and now - gone_at > 5)):
            _end(process)
            raise Stop(f"The start command ended with exit code {process.returncode}, so the page of this copy does not listen at "
                       f"{address}. It printed:\n{_tail(log) or '[nothing]'}")
        if listens:
            return process
        if now > until:
            _end(process)
            raise Stop(f"Nothing listened at {address} after {START_S} seconds. The start command printed:\n{_tail(log) or '[nothing]'}")
        time.sleep(0.2)


class Heard:
    """What the page said while it was looked at: the errors in its console, its messages, and how the server answered."""

    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.dialogs: list[str] = []
        self.error_count, self.status, self.outside, self._document, self._site = 0, 0, False, "", ""

    def new_page(self, address: str) -> None:
        self._document, self._site = "", urllib.parse.urlsplit(address).netloc

    def note(self, event: dict) -> bool:
        """Keep what an event of the browser says about the page. True when the page now waits for a click on OK."""
        method, about = event.get("method"), event.get("params") or {}
        if method == "Runtime.exceptionThrown":
            details = about.get("exceptionDetails") or {}
            text = (details.get("exception") or {}).get("description") or details.get("text") or "Error"
            frames = (details.get("stackTrace") or {}).get("callFrames") or [{}]
            self._error(text.split("\n    at ")[0], details.get("url") or frames[0].get("url"),
                        details.get("lineNumber", frames[0].get("lineNumber")))
        elif method == "Runtime.consoleAPICalled" and about.get("type") in ("error", "assert"):
            words = [str(item["value"]) if "value" in item else str(item.get("description") or item.get("type") or "")
                     for item in about.get("args") or []]
            frame = ((about.get("stackTrace") or {}).get("callFrames") or [{}])[0]
            self._error(" ".join(words).split("\n    at ")[0] or "console.error", frame.get("url"), frame.get("lineNumber"))
        elif method == "Log.entryAdded" and (about.get("entry") or {}).get("level") == "error":
            entry = about["entry"]
            # Every browser asks for this picture by itself. That it is missing says nothing about the page.
            if not urllib.parse.urlsplit(entry.get("url") or "").path.endswith("/favicon.ico"):
                self._error(entry.get("text") or "Error", entry.get("url"), entry.get("lineNumber"))
        elif method == "Network.responseReceived":
            response = about.get("response") or {}
            status = int(response.get("status") or 0)
            if about.get("type") == "Document" and about.get("requestId") == self._document:
                self.status = status
            elif status >= 400:
                url = str(response.get("url") or "")
                parts = urllib.parse.urlsplit(url)
                if not parts.path.endswith("/favicon.ico"):
                    short = (f"{parts.netloc}{parts.path}" if parts.scheme in ("http", "https") and parts.netloc != self._site
                             else (parts.path + (f"?{parts.query}" if parts.query else "") or url))
                    self._error(f"HTTP {status} for {short[-120:]}", url, None)
        elif method == "Network.requestWillBeSent" and about.get("type") == "Document" and not self._document:
            self._document = about.get("requestId") or ""
        elif method == "Page.javascriptDialogOpening":
            if len(self.dialogs) < MAX_DIALOGS:
                self.dialogs.append(" ".join(str(about.get("message") or "").split())[:200])
            return True
        return False

    def _error(self, text: str, url: str | None, line: int | None) -> None:
        self.error_count += 1
        parts = urllib.parse.urlsplit(url or "")
        name = parts.path.rpartition("/")[2]
        if parts.scheme in ("http", "https") and parts.netloc != self._site:
            # A file of another site. The box has no internet, so it did not come.
            self.outside, name = True, f"{parts.netloc}{parts.path}"[-80:]
        place = f"{name}:{line + 1}" if name and isinstance(line, int) and line >= 0 else name
        found = {"text": " ".join(text.split())[:MAX_ERROR_CHARS], "place": place}
        if found not in self.errors and len(self.errors) < MAX_ERRORS:
            self.errors.append(found)


class Browser:
    """Chromium through its own pipe, so no extra package is needed."""

    def __init__(self, folder: str, size: tuple[int, int], drawing: tuple[str, ...] = _DRAWS_3D) -> None:
        program = next(filter(None, (os.environ.get("CHROME_BIN"), *map(shutil.which, _BROWSERS))), None)
        if not program:
            raise Stop("There is no Chromium here, so the page cannot be looked at.")
        theirs_in, self._out = os.pipe()
        self._in, theirs_out = os.pipe()
        self._log = os.path.join(folder, "browser.log")
        options = [
            "--headless=new", "--no-sandbox", *drawing,
            "--disable-dev-shm-usage", "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
            "--disable-component-update", "--disable-sync", "--disable-extensions", "--mute-audio", "--hide-scrollbars",
            "--remote-debugging-pipe", f"--user-data-dir={tempfile.mkdtemp(dir=folder, prefix='browser-')}",
            f"--window-size={size[0]},{size[1]}"]
        with open(self._log, "wb") as said:
            self._process = launch([program, *options, "about:blank"], theirs_in, theirs_out, stdout=subprocess.DEVNULL, stderr=said,
                                   env={**os.environ, "HOME": folder, "TMPDIR": folder})
        os.close(theirs_in)
        os.close(theirs_out)
        self._count, self._rest, self._session, self._answers, self._opened = 0, b"", "", {}, False
        self.heard = Heard()
        try:
            self.call("Browser.setDownloadBehavior", behavior="deny")
            target = self.call("Target.createTarget", url="about:blank")["targetId"]
            self._session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            for domain in ("Runtime", "Log", "Page", "Network"):
                self.call(f"{domain}.enable")
            self.call("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1], deviceScaleFactor=1, mobile=False)
        except Stop:
            self.close()
            raise

    def _said(self) -> str:
        """What the browser said itself about why it is of no use any more."""
        try:
            with open(self._log, encoding="utf-8", errors="replace") as file:
                lines = [line.strip() for line in file.read(200_000).split("\n") if line.strip()]
        except OSError:
            lines = []
        # A browser that works prints lines too, about what it misses in a box. So only the lines about its own end
        # count, or everything when that is short, as with a browser that could not start at all.
        ends = [line for line in lines if "FATAL" in line or "Received signal" in line][:2]
        said = " ".join(ends or (lines if len(lines) <= 3 else []))[:600]
        return f" It said: {said}" if said else ""

    def _send(self, method: str, **params) -> int:
        self._count += 1
        message = {"id": self._count, "method": method, "params": params, **({"sessionId": self._session} if self._session else {})}
        data = json.dumps(message).encode() + b"\0"
        try:
            while data:
                data = data[os.write(self._out, data):]
        except OSError as exc:
            raise Gone(f"The browser stopped.{self._said()}") from exc
        return self._count

    def _read(self, until: float) -> bool:
        """Take in one message of the browser. False when none came in time."""
        while b"\0" not in self._rest:
            if not select.select([self._in], [], [], max(0, until - time.monotonic()))[0]:
                return False
            part = os.read(self._in, 1 << 16)  # small parts, so a page that says a lot is not copied again for each message
            if not part:
                raise Gone(f"The browser stopped.{self._said()}")
            self._rest += part
        line, _, self._rest = self._rest.partition(b"\0")
        message = json.loads(line)
        if "id" in message:
            self._answers[message["id"]] = message
        elif self.heard.note(message):
            # A page that waits for a click on OK stands still, and so would this check.
            self._send("Page.handleJavaScriptDialog", accept=True)
        return True

    def call(self, method: str, **params) -> dict:
        number, until = self._send(method, **params), time.monotonic() + ANSWER_S
        while number not in self._answers:
            # The time counts also while messages come: a page can write to its console without end.
            if time.monotonic() > until or not self._read(until):
                if not self._opened:
                    raise Gone(f"The browser did not start in {ANSWER_S} seconds.{self._said()}")
                raise Stop(f"The browser did not answer in {ANSWER_S} seconds. A script of the page may be stuck.{self._said()}")
        answer = self._answers.pop(number)
        if "error" in answer:
            raise Refused(f"The browser refused {method}: {answer['error'].get('message')}")
        return answer["result"]

    def listen(self, seconds: float) -> None:
        """Wait, and keep what the page says in the meantime."""
        until = time.monotonic() + seconds
        while time.monotonic() < until and self._read(until):
            pass

    def run(self, script: str):
        """What a script in the page gives, or None when the page could not run it now."""
        try:
            result = self.call("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True)
        except Refused:
            return None
        return None if "exceptionDetails" in result else result["result"].get("value")

    def open(self, address: str) -> bool:
        """Returns if the page was loaded in full in time."""
        self._opened = True
        self.heard.new_page(address)
        problem = self.call("Page.navigate", url=address).get("errorText")
        if problem:
            raise Stop(f"The browser could not open {address}: {problem}")
        until = time.monotonic() + LOAD_S
        while time.monotonic() < until:
            self.listen(0.2)
            if self.run("document.readyState") == "complete":
                return True
        return False

    def fill(self, wanted: str, value: str) -> str:
        """The name of what was filled, or '' when no visible input fits."""
        until = time.monotonic() + STEP_S
        while not (found := self.run(f"{_FILL}({json.dumps(wanted)}, {json.dumps(value)})")):
            if time.monotonic() > until:
                return ""
            self.listen(0.2)
        return found["name"]

    def click(self, wanted: str) -> str:
        """The name of what was clicked, or '' when nothing visible fits."""
        until = time.monotonic() + STEP_S
        while not (found := self.run(f"{_FIND}({json.dumps(wanted)})")):
            if time.monotonic() > until:
                return ""
            self.listen(0.2)
        self.listen(0.1)  # the page moved it into view
        place = {"x": found["x"], "y": found["y"], "button": "left", "clickCount": 1}
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=found["x"], y=found["y"])
        self.call("Input.dispatchMouseEvent", type="mousePressed", **place)
        self.call("Input.dispatchMouseEvent", type="mouseReleased", **place)
        return found["name"]

    def picture(self) -> str:
        """The page as it is now, as base64 of a .png, or of a .jpg when that would be very large."""
        data = self.call("Page.captureScreenshot", format="png")["data"]
        for quality in (80, 50, 20):
            if len(data) <= MAX_PICTURE_CHARS:
                break
            data = self.call("Page.captureScreenshot", format="jpeg", quality=quality)["data"]
        return data

    def close(self) -> None:
        _end(self._process)
        os.close(self._in)
        os.close(self._out)


def size_of(wanted) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in str(wanted).lower().split("x"))
    except ValueError:
        return SIZE
    return max(MIN_SIDE, min(width, MAX_SIDE)), max(MIN_SIDE, min(height, MAX_SIDE))


def watch(folder: str, size: tuple[int, int], page: str, wait: float, clicks: list[str], drawing: tuple[str, ...],
          fills: list[dict] = ()) -> dict:
    """Open the page in a browser, fill and click what was asked, and tell what was seen and heard."""
    browser = Browser(folder, size, drawing)
    try:
        loaded = browser.open(page)
        browser.listen(wait)
        filled, missed_fill = [], ""
        for item in fills:
            name = browser.fill(item["selector"], item["text"])
            if not name:
                missed_fill = item["selector"]
                break
            filled.append(name)
            browser.listen(AFTER_CLICK_S)
        clicked, missed = [], ""
        if not missed_fill:
            for wanted in clicks:
                name = browser.click(wanted)
                if not name:
                    missed = wanted
                    break
                clicked.append(name)
                browser.listen(AFTER_CLICK_S)
        if filled or clicked:
            browser.listen(wait)
        # First the last questions to the browser, then what was heard, so the count fits the list.
        title = str(browser.run("document.title") or "")[:200]
        raw_text = str(browser.run("document.body ? document.body.innerText : ''") or "")
        page_text = "\n".join(
            line for line in (" ".join(part.split()) for part in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
            if line)[:MAX_PAGE_TEXT_CHARS]
        picture, heard = browser.picture(), browser.heard
        return {"title": title, "status": heard.status, "loaded": loaded, "filled": filled, "missed_fill": missed_fill,
                "clicked": clicked, "missed": missed, "errors": heard.errors, "error_count": heard.error_count,
                "outside": heard.outside, "dialogs": heard.dialogs, "page_text": page_text, "picture": picture}
    finally:
        browser.close()


def look(asked: dict) -> dict:
    command, address = str(asked.get("command") or "").strip(), str(asked.get("address") or "").strip()
    clicks = [str(item) for item in asked.get("click") or [] if str(item).strip()][:MAX_CLICKS]
    fills = []
    for item in (asked.get("fill") or [])[:MAX_FILLS]:
        if isinstance(item, dict) and str(item.get("selector") or "").strip():
            fills.append({"selector": str(item["selector"]).strip(), "text": str(item.get("text") or "")})
        elif isinstance(item, str) and "=" in item:
            selector, _, value = item.partition("=")
            if selector.strip():
                fills.append({"selector": selector.strip(), "text": value})
    wait = SETTLE_S if asked.get("wait") is None else max(0.0, min(float(asked["wait"]), MAX_WAIT_S))
    size = size_of(asked.get("size") or "")
    folder = tempfile.mkdtemp(prefix="page-")
    server = None
    started = time.monotonic()
    try:
        if command:
            server = start(command, address, folder)
        else:
            address = serve_files(os.getcwd())
        page = urllib.parse.urljoin(address, str(asked.get("page") or "").strip())
        if urllib.parse.urlsplit(page)[:2] != urllib.parse.urlsplit(address)[:2]:
            raise Stop("page must be a path on the site of this project, such as /settings or game/index.html")
        if not command:
            check_files(os.getcwd(), page)
        try:
            seen = watch(folder, size, page, wait, clicks, _DRAWS_3D, fills)
        except Gone:
            seen = {**watch(folder, size, page, wait, clicks, _NO_3D, fills), "no_3d": True}
        if server and server.poll():
            raise Stop(f"The start command ended with exit code {server.returncode} while the page was open, so this may not be the "
                       f"page of this copy. It printed:\n{_tail(os.path.join(folder, 'start.log')) or '[nothing]'}")
        server_errors = _server_errors(os.path.join(folder, "start.log")) if server else ""
        return {"ok": True, "address": page, "served": not command, **seen, "server_errors": server_errors,
                "seconds": round(time.monotonic() - started, 1)}
    except Stop as exc:
        return {"ok": False, "why": str(exc), "address": address}
    finally:
        if server:
            _end(server)
        shutil.rmtree(folder, ignore_errors=True)


def main(arguments: list[str]) -> int:
    try:
        result = look(json.loads(arguments[0]))
    except Exception as exc:  # the model reads why, whatever went wrong in here
        result = {"ok": False, "why": f"The page check itself failed: {exc.__class__.__name__}: {exc}"}
    sys.stdout.write(f"\n{MARK}{json.dumps(result)}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
