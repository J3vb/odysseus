"""The script that looks at the page of a project from inside the box of a thread. See src/project_threads/page_probe.py."""
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

if sys.platform != "linux":
    pytest.skip("The page check runs in the box for commands, on Linux only", allow_module_level=True)

from src.project_threads import page_probe
from src.project_threads.git_ops import remove_folder
from src.project_threads.page_probe import Heard, Stop
from tests import short_folder

HAS_BROWSER = bool(os.environ.get("CHROME_BIN") or any(map(shutil.which, page_probe._BROWSERS)))
needs_browser = pytest.mark.skipif(not HAS_BROWSER, reason="needs Chromium")
SITE = "http://127.0.0.1:4000"


def free_port() -> int:
    with socket.socket() as place:
        place.bind(("127.0.0.1", 0))
        return place.getsockname()[1]


def thrown(text, url=f"{SITE}/game.js", line=13):
    """An error that nothing caught, as the browser tells it."""
    return {"method": "Runtime.exceptionThrown", "params": {"exceptionDetails": {
        "text": "Uncaught", "lineNumber": line, "url": url,
        "exception": {"type": "object", "description": f"{text}\n    at start ({url}:{line + 1}:21)\n    at HTMLButtonElement.<anonymous> ({url}:20:3)"}}}}


def said(kind, *words, url=f"{SITE}/other.html", line=8):
    """A call of console.error and the like."""
    args = [{"type": "string", "value": word} if isinstance(word, str) else word for word in words]
    return {"method": "Runtime.consoleAPICalled", "params": {
        "type": kind, "args": args, "stackTrace": {"callFrames": [{"functionName": "", "url": url, "lineNumber": line}]}}}


def logged(text, url, level="error"):
    """What the browser itself writes in the console, such as a file that did not load."""
    return {"method": "Log.entryAdded", "params": {"entry": {"source": "network", "level": level, "text": text, "url": url}}}


def heard(*events):
    result = Heard()
    result.new_page(f"{SITE}/")
    waits = [result.note(event) for event in events]
    return result, waits


# What the page said

def test_an_error_gets_its_file_and_line():
    result, waits = heard(thrown("TypeError: Cannot read properties of undefined (reading 'position')"))
    # The browser counts lines from 0, a person from 1. What follows the first line says where in the code it was.
    assert result.errors == [{"text": "TypeError: Cannot read properties of undefined (reading 'position')", "place": "game.js:14"}]
    assert result.error_count == 1 and not result.outside and waits == [False]


def test_console_error_counts_and_console_log_does_not():
    result, _ = heard(said("log", "started"), said("warning", "slow"), said("error", "Could not load the level", {"type": "object", "description": "Object"}),
                      said("assert", "The player has a name"), said("error"))
    assert result.errors == [{"text": "Could not load the level Object", "place": "other.html:9"},
                             {"text": "The player has a name", "place": "other.html:9"}, {"text": "console.error", "place": "other.html:9"}]
    assert result.error_count == 3


def test_a_file_that_did_not_load_is_an_error_but_the_icon_of_the_tab_is_not():
    missing = "Failed to load resource: the server responded with a status of 404 (File not found)"
    result, _ = heard(logged(missing, f"{SITE}/sprites/ship.png"), logged(missing, f"{SITE}/favicon.ico"),
                      logged("A cookie was set", f"{SITE}/", level="warning"))
    assert result.errors == [{"text": missing, "place": "ship.png"}] and result.error_count == 1 and not result.outside


def test_a_file_of_another_site_is_told_apart():
    result, _ = heard(logged("Failed to load resource: net::ERR_NAME_NOT_RESOLVED", "https://unpkg.example/three@0.160.0/build/three.min.js"))
    assert result.outside
    assert result.errors == [{"text": "Failed to load resource: net::ERR_NAME_NOT_RESOLVED", "place": "unpkg.example/three@0.160.0/build/three.min.js"}]
    # The same address at another port is another site too.
    assert heard(thrown("Error: x", url="http://127.0.0.1:9999/a.js"))[0].outside
    assert not heard(thrown("Error: x", url=f"{SITE}/a.js"))[0].outside


def test_the_same_error_is_told_once_and_a_flood_stops():
    result, _ = heard(*[thrown("Error: again")] * 3, *[thrown(f"Error: number {number}") for number in range(40)])
    assert result.error_count == 43 and len(result.errors) == page_probe.MAX_ERRORS
    assert result.errors[0] == {"text": "Error: again", "place": "game.js:14"} and result.errors[1]["text"] == "Error: number 0"


def test_a_long_error_is_cut_and_becomes_one_line():
    result, _ = heard(said("error", "first\n  second\tthird " + "x" * 2_000))
    text = result.errors[0]["text"]
    assert text.startswith("first second third xxx") and len(text) == page_probe.MAX_ERROR_CHARS


def test_an_error_without_a_place():
    result, _ = heard({"method": "Runtime.exceptionThrown", "params": {"exceptionDetails": {"text": "Uncaught SyntaxError: Unexpected token"}}},
                      {"method": "Runtime.exceptionThrown", "params": {}})
    assert result.errors == [{"text": "Uncaught SyntaxError: Unexpected token", "place": ""}, {"text": "Error", "place": ""}]


def test_the_answer_of_the_server_is_that_of_the_page_itself():
    def asked(number):
        return {"method": "Network.requestWillBeSent", "params": {"requestId": number, "type": "Document"}}

    def answered(number, status, kind="Document"):
        return {"method": "Network.responseReceived", "params": {"requestId": number, "type": kind, "response": {"status": status}}}

    # A script and a page inside the page come after it and say nothing about the page itself.
    result, _ = heard(asked("1"), answered("2", 500, "Script"), answered("1", 404), asked("3"), answered("3", 200))
    assert result.status == 404
    result.new_page(f"{SITE}/next")
    result.note(asked("4"))
    result.note(answered("4", 200))
    assert result.status == 200


def test_a_message_of_the_page_is_kept_and_must_be_answered():
    def message(text):
        return {"method": "Page.javascriptDialogOpening", "params": {"message": text, "type": "alert"}}

    result, waits = heard(message("Game over,\n you scored 10"), *[message(f"again {number}") for number in range(9)])
    assert waits == [True] * 10
    assert result.dialogs[0] == "Game over, you scored 10" and len(result.dialogs) == page_probe.MAX_DIALOGS and not result.errors


def test_other_events_say_nothing():
    result, waits = heard({"method": "Page.loadEventFired", "params": {}}, {"method": "Runtime.executionContextCreated"}, {})
    assert waits == [False] * 3 and not result.errors and not result.dialogs and result.status == 0


# Small parts

@pytest.mark.parametrize("wanted,size", [
    ("390x844", (390, 844)), ("1280X800", (1280, 800)), ("", page_probe.SIZE), ("wide", page_probe.SIZE), ("10x10", (200, 200)),
    ("9000x300", (2000, 300)), ("1x2x3", page_probe.SIZE), (None, page_probe.SIZE)])
def test_the_size_of_the_window(wanted, size):
    assert page_probe.size_of(wanted) == size


def test_the_files_of_the_project_are_served_on_this_computer_only(tmp_path):
    (tmp_path / "index.html").write_text("<h1>Hours</h1>")
    address = page_probe.serve_files(str(tmp_path))
    assert address.startswith("http://127.0.0.1:")
    with urllib.request.urlopen(address + "index.html", timeout=5) as answer:
        assert answer.read() == b"<h1>Hours</h1>"


# Starting the page of the project

def test_the_start_command_runs_until_the_page_listens_and_ends_with_the_check(tmp_path):
    port = free_port()
    (tmp_path / "index.html").write_text("hello")
    process = page_probe.start(f"cd {tmp_path} && python3 -m http.server {port} --bind 127.0.0.1", f"http://127.0.0.1:{port}/", str(tmp_path))
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5) as answer:
            assert answer.read() == b"hello"
    finally:
        page_probe._end(process)
    assert page_probe._free("127.0.0.1", port)


def test_a_start_command_that_goes_on_in_the_background_is_ended_too(tmp_path):
    port = free_port()
    process = page_probe.start(f"python3 -m http.server {port} --bind 127.0.0.1 & echo started", f"http://127.0.0.1:{port}/", str(tmp_path))
    assert not page_probe._free("127.0.0.1", port)
    page_probe._end(process)
    assert page_probe._free("127.0.0.1", port)


def test_a_start_command_that_fails_tells_what_it_printed(tmp_path):
    port = free_port()
    with pytest.raises(Stop) as problem:
        page_probe.start("echo no such script; exit 3", f"http://localhost:{port}/", str(tmp_path))
    assert str(problem.value) == (f"The start command ended with exit code 3, so the page of this copy does not listen at "
                                  f"http://localhost:{port}/. It printed:\nno such script")


def test_a_start_command_that_fails_does_not_take_the_page_of_another_thread(tmp_path):
    """All threads share the addresses of the box. A page that another one started there in the meantime is not this one."""
    port = free_port()
    other = f"python3 -m http.server {port} --bind 127.0.0.1"
    with pytest.raises(Stop) as problem:
        # Something starts to listen at the address, and the start command itself fails.
        page_probe.start(f"({other} &) ; echo address already in use; exit 1", f"http://127.0.0.1:{port}/", str(tmp_path))
    assert str(problem.value).startswith(f"The start command ended with exit code 1, so the page of this copy does not listen at "
                                         f"http://127.0.0.1:{port}/. It printed:\naddress already in use")
    assert page_probe._free("127.0.0.1", port)


def test_a_start_command_that_never_listens_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(page_probe, "START_S", 1)
    port = free_port()
    marker = tmp_path / "alive"
    with pytest.raises(Stop) as problem:
        page_probe.start(f"echo building; touch {marker}; sleep 60; rm {marker}", f"http://localhost:{port}/", str(tmp_path))
    assert str(problem.value) == f"Nothing listened at http://localhost:{port}/ after 1 seconds. The start command printed:\nbuilding"
    assert marker.exists()  # it was ended, not waited for


def test_a_page_that_already_listens_is_not_taken_for_the_page_of_this_copy(tmp_path):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(Stop, match="Something else already listens at http://127.0.0.1"):
            page_probe.start(f"touch {tmp_path}/ran", f"http://127.0.0.1:{port}/", str(tmp_path))
    assert not (tmp_path / "ran").exists()


# The whole check, with a stand-in for the browser

class FakeBrowser:
    made: list = []
    names = {"Start": "Start", "#menu": "Menu"}
    # How many browsers stop before this one works, as one that cannot draw 3D by itself does.
    stops = 0

    def __init__(self, folder, size, drawing):
        self.folder, self.size, self.drawing, self.heard = folder, size, drawing, Heard()
        self.opened, self.clicks, self.waits, self.closed = [], [], [], False
        FakeBrowser.made.append(self)
        if len(FakeBrowser.made) <= FakeBrowser.stops:
            raise page_probe.Gone("The browser stopped. It said: FATAL: GPU process isn't usable. Goodbye.")

    def open(self, address):
        assert os.path.isdir(self.folder)
        self.opened.append(address)
        return True

    def listen(self, seconds):
        self.waits.append(seconds)

    def click(self, wanted):
        self.clicks.append(wanted)
        return self.names.get(wanted, "")

    def run(self, script):
        return "Space game" if script == "document.title" else None

    def picture(self):
        return "c2NyZWVu"

    def close(self):
        self.closed = True


@pytest.fixture
def fake(monkeypatch, tmp_path):
    FakeBrowser.made = []
    monkeypatch.setattr(FakeBrowser, "stops", 0)
    monkeypatch.setattr(page_probe, "Browser", FakeBrowser)
    for name in ("index.html", "settings", "game/index.html", "up", "docs/index.htm"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("<h1>Hours</h1>")
    (tmp_path / "empty").mkdir()
    monkeypatch.chdir(tmp_path)
    return FakeBrowser.made


def test_a_project_of_only_files_is_served_and_clicked(fake):
    result = page_probe.look({"click": ["Start", "  ", "#menu"], "size": "390x844", "wait": 5})
    browser, = fake
    assert browser.opened == [result["address"]] and result["address"].startswith("http://127.0.0.1:")
    assert result["served"] and result["ok"] and result["title"] == "Space game" and result["picture"] == "c2NyZWVu"
    assert result["clicked"] == ["Start", "Menu"] and result["missed"] == "" and browser.clicks == ["Start", "#menu"]
    assert browser.size == (390, 844) and browser.drawing == page_probe._DRAWS_3D and "no_3d" not in result
    # Time for the page to settle: after loading, after every click, and once more at the end.
    assert browser.waits == [5.0, page_probe.AFTER_CLICK_S, page_probe.AFTER_CLICK_S, 5.0]
    assert browser.closed and not os.path.exists(browser.folder)


def test_the_clicks_stop_at_the_first_that_is_not_there(fake):
    result = page_probe.look({"click": ["Start", "Play", "#menu"]})
    assert result["clicked"] == ["Start"] and result["missed"] == "Play" and fake[0].clicks == ["Start", "Play"]


def test_without_clicks_the_page_settles_once(fake):
    result = page_probe.look({})
    assert result["clicked"] == [] and fake[0].waits == [page_probe.SETTLE_S] and fake[0].size == page_probe.SIZE
    assert page_probe.look({"wait": 0})["ok"] and fake[1].waits == [0.0]
    assert page_probe.look({"wait": 999})["ok"] and fake[2].waits == [page_probe.MAX_WAIT_S]
    assert len(fake[0].clicks) == 0 and len(page_probe.look({"click": ["Start"] * 40})["clicked"]) == page_probe.MAX_CLICKS


def test_what_the_page_said_goes_along(fake, monkeypatch):
    def open_(self, address):
        self.heard.new_page(address)
        for event in (thrown("Error: boom", url=address + "game.js"), logged("Failed to load resource", "https://cdn.example/lib.js"),
                      {"method": "Page.javascriptDialogOpening", "params": {"message": "Sure?"}}):
            self.heard.note(event)
        return False

    monkeypatch.setattr(FakeBrowser, "open", open_)
    result = page_probe.look({})
    assert result["errors"] == [{"text": "Error: boom", "place": "game.js:14"}, {"text": "Failed to load resource", "place": "cdn.example/lib.js"}]
    assert result["error_count"] == 2 and result["outside"] and result["dialogs"] == ["Sure?"] and result["loaded"] is False


@pytest.mark.parametrize("page,path", [("", "/"), ("settings", "/settings"), ("/game/index.html?level=2", "/game/index.html?level=2"),
                                      ("../up", "/up"), ("  docs/  ", "/docs/")])
def test_a_page_is_a_path_on_the_site_of_the_project(fake, page, path):
    result = page_probe.look({"page": page})
    assert result["ok"] and result["address"].split("/", 3)[2].startswith("127.0.0.1:")
    assert "/" + result["address"].split("/", 3)[3] == path


@pytest.mark.parametrize("page", ["http://example.com/", "//example.com/x", "https://127.0.0.1/", "file:///etc/passwd", "javascript:alert(1)"])
def test_a_page_of_another_site_is_refused_before_the_browser_starts(fake, page):
    result = page_probe.look({"page": page})
    assert result["ok"] is False and result["why"].startswith("page must be a path on the site of this project") and not fake


@pytest.mark.parametrize("page,where", [("empty", "empty"), ("empty/", "empty"), ("/empty/../empty/?x=1", "empty"), ("game/../empty", "empty")])
def test_a_folder_without_a_page_is_told_before_the_browser_starts(fake, page, where):
    result = page_probe.look({"page": page})
    assert result["ok"] is False and not fake
    assert result["why"] == (f"There is no index.html in {where}, so there is no page to open there. Give the page, such as game/index.html. "
                             "When this project needs a command to start its page, tell the user to fill it in: in the settings of the "
                             "project, under Commands, at Page check.")


def test_a_project_without_a_first_page_is_told_too(fake, tmp_path):
    (tmp_path / "index.html").unlink()
    assert page_probe.look({})["why"].startswith("There is no index.html in the first folder of your copy, so there is no page to open there.")
    # A page that the project starts itself is not looked for in the files.
    port = free_port()
    assert page_probe.look({"command": f"python3 -m http.server {port} --bind 127.0.0.1", "address": f"http://127.0.0.1:{port}/"})["ok"]


def test_the_page_of_a_start_command_is_opened_at_its_address_and_the_command_ends(fake, tmp_path):
    port = free_port()
    result = page_probe.look({"command": f"python3 -m http.server {port} --bind 127.0.0.1", "address": f"http://127.0.0.1:{port}/app/", "page": "list"})
    assert result["ok"] and not result["served"] and result["address"] == f"http://127.0.0.1:{port}/app/list"
    assert page_probe._free("127.0.0.1", port)


def test_a_start_command_that_fails_while_the_page_is_open_stops_the_check(fake):
    port = free_port()
    # It listens long enough to be opened, and then ends with an error.
    command = f"timeout 1 python3 -m http.server {port} --bind 127.0.0.1"
    FakeBrowser.listen = lambda self, seconds: __import__("time").sleep(1.5)
    try:
        result = page_probe.look({"command": command, "address": f"http://127.0.0.1:{port}/"})
    finally:
        del FakeBrowser.listen
        FakeBrowser.listen = lambda self, seconds: self.waits.append(seconds)
    assert result["ok"] is False and result["why"].startswith(
        "The start command ended with exit code 124 while the page was open, so this may not be the page of this copy. It printed:\n")
    assert fake[0].closed


def test_a_browser_that_stops_is_tried_once_more_without_3d(fake, monkeypatch):
    """What draws 3D is the part that can be missing on another computer. Every page without 3D still shows without it."""
    monkeypatch.setattr(FakeBrowser, "stops", 1)
    result = page_probe.look({"click": ["Start"]})
    first, second = fake
    assert result["ok"] and result["no_3d"] is True and result["clicked"] == ["Start"]
    assert (first.drawing, second.drawing) == (page_probe._DRAWS_3D, page_probe._NO_3D) and not first.opened and second.closed
    # A browser that stops both ways is the end of the check, with what it said.
    FakeBrowser.made.clear()
    monkeypatch.setattr(FakeBrowser, "stops", 2)
    result = page_probe.look({})
    assert result["ok"] is False and result["why"] == "The browser stopped. It said: FATAL: GPU process isn't usable. Goodbye." and len(fake) == 2


def test_a_browser_that_stops_in_the_middle_starts_the_page_again(fake, monkeypatch):
    opened = FakeBrowser.open

    def open_(self, address):
        if len(fake) == 1:
            raise page_probe.Gone("The browser stopped.")
        return opened(self, address)

    monkeypatch.setattr(FakeBrowser, "open", open_)
    result = page_probe.look({"click": ["Start"]})
    assert result["ok"] and result["no_3d"] is True and [browser.closed for browser in fake] == [True, True]
    assert fake[0].clicks == [] and fake[1].clicks == ["Start"]


def test_everything_ends_when_the_page_hangs(fake, monkeypatch):
    port = free_port()

    def open_(self, address):
        raise Stop("The browser did not answer in 60 seconds. A script of the page may be stuck.")

    monkeypatch.setattr(FakeBrowser, "open", open_)
    result = page_probe.look({"command": f"python3 -m http.server {port} --bind 127.0.0.1", "address": f"http://127.0.0.1:{port}/"})
    assert result == {"ok": False, "why": "The browser did not answer in 60 seconds. A script of the page may be stuck.",
                      "address": f"http://127.0.0.1:{port}/"}
    # A page that hangs would hang a second time too, so only a browser that stopped itself is tried again.
    assert len(fake) == 1 and fake[0].closed and not os.path.exists(fake[0].folder) and page_probe._free("127.0.0.1", port)


def test_the_result_is_one_line_after_the_mark(fake, capsys):
    assert page_probe.main(['{"click": ["Start"]}']) == 0
    before, mark, after = capsys.readouterr().out.rpartition(page_probe.MARK)
    assert before == "\n" and mark and after.endswith("\n") and after.count("\n") == 1
    assert json.loads(after)["clicked"] == ["Start"]


@pytest.mark.parametrize("arguments,why", [(["not json"], "JSONDecodeError"), ([], "IndexError"), (['{"wait": "long"}'], "ValueError")])
def test_a_failure_of_the_check_itself_is_told_too(fake, capsys, arguments, why):
    assert page_probe.main(arguments) == 0
    result = json.loads(capsys.readouterr().out.rpartition(page_probe.MARK)[2])
    assert result["ok"] is False and result["why"].startswith(f"The page check itself failed: {why}")


def test_without_chromium_the_model_hears_why(monkeypatch, tmp_path):
    monkeypatch.delenv("CHROME_BIN", raising=False)
    (tmp_path / "index.html").write_text("<h1>Hours</h1>")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(page_probe.shutil, "which", lambda name: None)
    result = page_probe.look({})
    assert result["ok"] is False and result["why"] == "There is no Chromium here, so the page cannot be looked at."


class Camera:
    """A browser that makes screenshots of the sizes given, one for each time it is asked."""

    def __init__(self, sizes):
        self.sizes, self.asked = sizes, []

    def call(self, method, **params):
        assert method == "Page.captureScreenshot"
        self.asked.append((params["format"], params.get("quality")))
        return {"data": "x" * self.sizes[len(self.asked) - 1]}


@pytest.mark.parametrize("sizes,asked", [
    ([10], [("png", None)]),
    ([11, 10], [("png", None), ("jpeg", 80)]),
    ([11, 11, 10], [("png", None), ("jpeg", 80), ("jpeg", 50)]),
    ([14, 13, 12, 11], [("png", None), ("jpeg", 80), ("jpeg", 50), ("jpeg", 20)]),
])
def test_a_large_screenshot_is_made_again_less_sharp(monkeypatch, sizes, asked):
    monkeypatch.setattr(page_probe, "MAX_PICTURE_CHARS", 10)
    camera = Camera(sizes)
    assert page_probe.Browser.picture(camera) == "x" * sizes[-1] and camera.asked == asked


# The pipes to the browser

PIPES = """import fcntl, importlib.util, os, select, sys
spec = importlib.util.spec_from_file_location("page_probe", sys.argv[1])
page_probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(page_probe)
reads, writes = int(sys.argv[2]), int(sys.argv[3])
ends = [*os.pipe(), *os.pipe()]
high = [fcntl.fcntl(end, fcntl.F_DUPFD, 50) for end in ends]
for end in ends:
    os.close(end)
theirs_in, ours_out, ours_in, theirs_out = high
os.dup2(theirs_in, reads, inheritable=False)
os.dup2(theirs_out, writes, inheritable=False)
os.close(theirs_in)
os.close(theirs_out)
# The program gives back what it read at 3, and after it every number that it has open: 5 is the list of them itself.
echo = "import os; os.write(4, os.read(3, 100) + b' ' + ','.join(sorted(os.listdir('/proc/self/fd'), key=int)).encode())"
process = page_probe.launch([sys.executable, "-c", echo], reads, writes)
os.close(reads)
os.close(writes)
os.write(ours_out, b"hello")
os.close(ours_out)
print(os.read(ours_in, 100).decode() if select.select([ours_in], [], [], 10)[0] else "nothing came")
process.wait(10)
"""


@pytest.mark.parametrize("reads,writes", [(3, 4), (4, 3), (5, 6), (4, 7), (10, 11), (11, 10), (4, 10), (3, 10), (9, 10), (10, 3), (12, 13)])
def test_the_browser_gets_its_pipes_at_3_and_4_whatever_numbers_they_have_here(reads, writes):
    """The numbers depend on how many files the program has open, so a start that worked could fail the next time."""
    done = subprocess.run([sys.executable, "-c", PIPES, page_probe.__file__, str(reads), str(writes)],
                          capture_output=True, text=True, timeout=30)
    assert (done.stdout.strip(), done.stderr.strip(), done.returncode) == ("hello 0,1,2,3,4,5", "", 0)


STAND_IN = r"""#!{python}
# A browser for the tests. It speaks over the two pipes as Chromium does, and writes down what it was asked.
import json, os, sys, threading, time

how, notes = os.environ.get("STAND_IN"), os.environ["STAND_IN_NOTES"]
one_at_a_time = threading.Lock()


def note(line):
    with open(notes, "a") as file:
        file.write(line + "\n")


def tell(message, times=1):
    with one_at_a_time:
        os.write(4, (json.dumps(message).encode() + b"\0") * times)


def said(text):
    return {"method": "Runtime.consoleAPICalled", "sessionId": "S", "params": {"type": "error", "args": [{"type": "string", "value": text}]}}


def talk():
    # As a page that writes to its console without end: faster than anyone reads it.
    until = time.monotonic() + 12
    while time.monotonic() < until:
        tell(said("again"), 20)


note("started " + " ".join(word for word in sys.argv[1:] if "gpu" in word or "swiftshader" in word or "window-size" in word))
# Every browser in a box prints lines like these, also one that works.
sys.stderr.write("ERROR:dbus/bus.cc:405 Failed to connect to the bus\n" * 5)
sys.stderr.flush()
if how == "ends":
    sys.exit("FATAL: cannot draw")
if how == "silent":
    time.sleep(60)
rest = b""
while part := os.read(3, 65536):
    rest += part
    while b"\0" in rest:
        line, _, rest = rest.partition(b"\0")
        asked = json.loads(line)
        method, params, result = asked["method"], asked.get("params") or {}, {}
        if method == "Target.createTarget":
            result = {"targetId": "T"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "S"}
        elif method == "Page.navigate":
            if how in ("talks", "talks and hangs"):
                threading.Thread(target=talk, daemon=True).start()
            if how in ("hangs", "talks and hangs"):
                time.sleep(60)
            note("opened " + params["url"])
            tell(said("boom"))
            tell({"method": "Page.javascriptDialogOpening", "sessionId": "S", "params": {"message": "Sure?"}})
        elif method == "Runtime.evaluate":
            script = params["expression"]
            value = "complete" if script == "document.readyState" else "Stand-in" if script == "document.title" else None
            result = {"result": {"value": {"x": 5, "y": 6, "name": "Start"} if script.endswith('("Start")') else value}}
        elif method == "Input.dispatchMouseEvent":
            note(f"mouse {params['type']} {params['x']},{params['y']}")
        elif method == "Page.handleJavaScriptDialog":
            note(f"message answered {params['accept']}")
        elif method == "Page.captureScreenshot":
            result = {"data": "cGljdHVyZQ=="}
        tell({"id": asked["id"], "result": result})
"""
DRAWS_3D = "--use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist"


@pytest.fixture
def stand_in(monkeypatch, tmp_path):
    """Returns what the stand-in browser wrote down, a line for each thing."""
    program, notes = tmp_path / "browser", tmp_path / "notes"
    program.write_text(STAND_IN.replace("{python}", sys.executable))
    program.chmod(0o755)
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.html").write_text("<h1>Hours</h1>")
    monkeypatch.chdir(tmp_path / "site")
    monkeypatch.setenv("CHROME_BIN", str(program))
    monkeypatch.setenv("STAND_IN_NOTES", str(notes))
    monkeypatch.delenv("STAND_IN", raising=False)
    for name, seconds in (("STEP_S", 0.3), ("AFTER_CLICK_S", 0)):
        monkeypatch.setattr(page_probe, name, seconds)
    return lambda: notes.read_text().splitlines() if notes.exists() else []


def test_the_browser_is_spoken_to_over_its_pipes(stand_in):
    result = page_probe.look({"click": ["Start", "Nothing"], "wait": 0, "size": "390x844"})
    assert result["ok"] and result["title"] == "Stand-in" and result["loaded"] is True and "no_3d" not in result
    assert result["clicked"] == ["Start"] and result["missed"] == "Nothing" and result["picture"] == "cGljdHVyZQ=="
    assert result["errors"] == [{"text": "boom", "place": ""}] and result["dialogs"] == ["Sure?"]
    assert stand_in() == [f"started {DRAWS_3D} --window-size=390,844", f"opened {result['address']}", "message answered True",
                          "mouse mouseMoved 5,6", "mouse mousePressed 5,6", "mouse mouseReleased 5,6"]


@pytest.mark.parametrize("how,why", [
    ("ends", "The browser stopped. It said: FATAL: cannot draw"),
    ("silent", "The browser did not start in 3 seconds."),
])
def test_a_browser_that_does_not_come_up_is_tried_once_more_without_3d(stand_in, monkeypatch, how, why):
    monkeypatch.setenv("STAND_IN", how)
    monkeypatch.setattr(page_probe, "ANSWER_S", 3)
    result = page_probe.look({})
    assert result["ok"] is False and result["why"] == why
    assert stand_in() == [f"started {DRAWS_3D} --window-size=1280,800", "started --disable-gpu --window-size=1280,800"]


def test_a_page_that_hangs_in_the_browser_is_not_tried_again(stand_in, monkeypatch):
    monkeypatch.setenv("STAND_IN", "hangs")
    # Long enough for the stand-in to start on a busy computer: until then it is the browser that does not come up.
    monkeypatch.setattr(page_probe, "ANSWER_S", 5)
    result = page_probe.look({})
    assert result["ok"] is False and result["why"] == "The browser did not answer in 5 seconds. A script of the page may be stuck."
    assert stand_in() == [f"started {DRAWS_3D} --window-size=1280,800"]


def test_a_page_that_keeps_talking_does_not_hold_the_check(stand_in, monkeypatch):
    """The page writes to its console for twelve seconds, faster than it can be read. The check takes as long as it was asked to."""
    monkeypatch.setenv("STAND_IN", "talks")
    started = time.monotonic()
    result = page_probe.look({"wait": 0.3})
    assert result["ok"] and result["title"] == "Stand-in" and result["picture"] == "cGljdHVyZQ=="
    assert sorted(error["text"] for error in result["errors"]) == ["again", "boom"] and result["error_count"] > 100
    assert time.monotonic() - started < 6


def test_a_page_that_hangs_and_keeps_talking_is_stopped_too(stand_in, monkeypatch):
    monkeypatch.setenv("STAND_IN", "talks and hangs")
    monkeypatch.setattr(page_probe, "ANSWER_S", 4)
    started = time.monotonic()
    result = page_probe.look({})
    assert result["ok"] is False and result["why"] == "The browser did not answer in 4 seconds. A script of the page may be stuck."
    assert time.monotonic() - started < 9


def test_a_browser_that_cannot_be_started_tells_why(stand_in, monkeypatch, tmp_path):
    monkeypatch.setenv("CHROME_BIN", str(tmp_path / "gone"))
    result = page_probe.look({})
    assert result["ok"] is False
    assert result["why"] == f"The browser stopped. It said: {tmp_path / 'gone'} did not start: [Errno 2] No such file or directory"


# With a real browser

INDEX = """<!doctype html><title>Space game</title>
<style>body { margin: 0; background: #102040; color: white; font: 20px sans-serif; } #hidden { display: none; }</style>
<button id="hidden">Start</button> <button id="again">Start again</button> <button id="start">Start</button>
<a id="menu" href="other.html">Menu</a> <input id="name" placeholder="Your name">
<div style="width: 900px"><button id="deep">Deep</button></div>
<p id="state">waiting</p>
<script type="module" src="game.js"></script>"""
GAME = """import { colour } from './colour.js';
const state = document.querySelector('#state');
document.querySelector('#start').addEventListener('click', () => {
  state.textContent = 'started ' + colour;
  const player = undefined;
  player.position.x = 1;
});
document.querySelector('#again').addEventListener('click', () => { state.textContent = 'again'; });
document.querySelector('#name').addEventListener('click', () => { state.textContent = 'name'; });
document.querySelector('#deep').addEventListener('click', () => { document.title = 'Deep was clicked'; });
"""
OTHER = """<!doctype html><title>Menu</title><script src="https://cdn.example/lib.js"></script>
<button onclick="alert('Game over, you scored 10'); document.title = 'After the message'">Show message</button>
<script>console.error('Could not load the level', 3); Promise.reject(new Error('no save file'));</script>"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name, text in (("index.html", INDEX), ("game.js", GAME), ("colour.js", "export const colour = 'blue';\n"), ("other.html", OTHER)):
        (tmp_path / name).write_text(text)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(page_probe, "STEP_S", 1)
    # The browser makes a socket in its temporary folder, and the address of a socket has room for about 100 characters.
    short = short_folder.make("p")
    monkeypatch.setattr(tempfile, "tempdir", short)
    yield tmp_path
    remove_folder(short)


def size_of(result):
    from PIL import Image
    content = base64.b64decode(result["picture"])
    assert content.startswith(b"\x89PNG\r\n\x1a\n")
    return Image.open(io.BytesIO(content)).size


@needs_browser
def test_a_real_page_is_opened_clicked_and_seen(site):
    result = page_probe.look({"click": ["Start"], "wait": 0.3})
    assert result["ok"] and result["title"] == "Space game" and result["status"] == 200 and result["loaded"]
    # The button with exactly this text, not "Start again" and not the one that is hidden. The module was loaded.
    assert result["clicked"] == ["Start"] and result["missed"] == ""
    assert result["errors"] == [{"text": "TypeError: Cannot read properties of undefined (reading 'position')", "place": "game.js:6"}]
    assert result["error_count"] == 1 and not result["outside"] and not result["dialogs"]
    assert size_of(result) == page_probe.SIZE
    assert sorted(os.listdir(site)) == ["colour.js", "game.js", "index.html", "other.html"]


@needs_browser
def test_a_real_click_by_selector_by_part_of_a_text_and_one_that_is_not_there(site):
    result = page_probe.look({"click": ["#again", "text=your name", "Deep", "Play"], "wait": 0.3, "size": "390x844"})
    assert result["clicked"] == ["Start again", "Your name", "Deep"] and result["missed"] == "Play" and not result["errors"]
    # The wide block around the button has the same text. The click lands on the button itself, not in the middle of the block.
    assert result["title"] == "Deep was clicked"
    assert size_of(result) == (390, 844)


@needs_browser
def test_a_real_page_with_a_message_and_a_file_of_another_site(site):
    result = page_probe.look({"page": "other.html", "click": ["Show message"], "wait": 0.3})
    assert result["dialogs"] == ["Game over, you scored 10"] and result["clicked"] == ["Show message"]
    # The page went on after the message, so the check did not hang on it.
    assert result["title"] == "After the message" and result["outside"]
    assert {"text": "Could not load the level 3", "place": "other.html:3"} in result["errors"]
    assert {"text": "Error: no save file", "place": "other.html:3"} in result["errors"]
    assert any(error["place"] == "cdn.example/lib.js" for error in result["errors"])


@needs_browser
def test_a_real_page_with_3d_is_drawn_by_the_browser_itself(site):
    (site / "scene.html").write_text("""<!doctype html><title>Scene</title><body style="margin: 0"><canvas width="300" height="200"></canvas>
<script>
  const gl = document.querySelector('canvas').getContext('webgl');
  if (gl) {
    gl.clearColor(0, 0, 1, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    const pixel = new Uint8Array(4);
    gl.readPixels(10, 10, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
    document.title = '3D works ' + pixel.join(',');
  } else document.title = 'no 3D here';
</script>""")
    result = page_probe.look({"page": "scene.html", "wait": 0.5})
    assert result["title"] == "3D works 0,0,255,255" and not result["errors"] and "no_3d" not in result
    from PIL import Image
    red, green, blue = Image.open(io.BytesIO(base64.b64decode(result["picture"]))).convert("RGB").getpixel((150, 100))
    assert (red, green, blue) == (0, 0, 255)


@needs_browser
def test_a_real_page_that_is_not_there(site):
    result = page_probe.look({"page": "missing.html", "wait": 0.3})
    assert result["ok"] and result["status"] == 404 and size_of(result) == page_probe.SIZE
