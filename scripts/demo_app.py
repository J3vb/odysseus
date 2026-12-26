"""Start this copy of Odysseus with sample data and a test user, and make a screenshot of the real page.

For a thread that wants to see its own change. Nothing real is used: the data is made new in a temporary folder and goes
away at the end, .env and the settings of this computer are not read, and the server listens on this computer only.

    python3 scripts/demo_app.py screen.png --click "#tool-projects-btn" --click "text=Hours of a run"

The steps run in the order in which you write them:
  --click   a CSS selector, or text=... for the smallest visible thing with that text. It waits until it is there.
  --type    text for the field that has the focus
  --js      JavaScript in the page. What it returns is printed.
  --wait    seconds
"""
from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER, PASSWORD = "tester", "demo-password"
MODEL = "Demo model"
START_S, STEP_S = 90, 15
_BROWSERS = ("chromium", "chromium-browser", "google-chrome", "chrome")
_FIND = """(wanted => {
  const seen = item => item.getClientRects().length && getComputedStyle(item).visibility !== 'hidden';
  const found = wanted.startsWith('text=')
    ? [...document.querySelectorAll('body *')].filter(item => seen(item) && item.textContent.includes(wanted.slice(5))).pop()
    : [...document.querySelectorAll(wanted)].find(seen);
  if (!found) return false;
  found.scrollIntoView({ block: 'nearest' });
  found.click();
  return true;
})"""


class DemoError(Exception):
    pass


def environment(folder: str, port: int) -> dict[str, str]:
    """Only what a program needs to start, so no key or address of this computer comes along."""
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "CLAUDE_DEMO_CREDIT") if name in os.environ}
    data = os.path.join(folder, "data")
    return {**kept, "HOME": folder, "TMPDIR": folder, "ODYSSEUS_DATA_DIR": data, "DATABASE_URL": f"sqlite:///{data}/app.db", "AUTH_ENABLED": "true",
            "SECURE_COOKIES": "false", "APP_BIND": "127.0.0.1", "APP_PORT": str(port), "PYTHONDONTWRITEBYTECODE": "1",
            "ANONYMIZED_TELEMETRY": "False"}


def sample_picture(width: int = 480, height: int = 270, game: str = "") -> bytes:
    """A small picture of a page with a title and a few lines, as a .png. Or of a game: "black" with only its score, or "player"."""
    import struct
    import zlib

    def colour(x: int, y: int) -> tuple[int, int, int]:
        if game:
            if 14 <= y < 22 and (16 <= x < 76 or width - 70 <= x < width - 16):
                return 200, 200, 200
            if game == "player" and y >= height - 40:
                return 46, 110, 62
            return (236, 150, 40) if game == "player" and height - 76 <= y and 96 <= x < 132 else (8, 8, 10)
        if y < 36:
            return 38, 50, 72
        if 60 <= y < 74 and 24 <= x < 190:
            return 50, 50, 50
        for line, length in enumerate((300, 250, 320, 180)):
            if 100 + 28 * line <= y < 110 + 28 * line and 24 <= x < 24 + length:
                return 150, 150, 150
        return 246, 246, 244

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes(value for x in range(width) for value in colour(x, y)) for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


# Inside the server

def add_sample_data(folder: str) -> None:
    import gzip

    from core.auth import AuthManager
    from core.constants import AUTH_FILE, DATA_DIR
    from core.database import ModelEndpoint, SessionLocal
    from src.project_threads.pulls import AFTER_HOME, WAITS_AFTER_HOME
    from src.project_threads.store import Store

    if os.path.realpath(DATA_DIR) != os.path.realpath(os.path.join(folder, "data")):
        raise DemoError("This is not the folder with sample data")
    if not AuthManager(AUTH_FILE).setup(USER, PASSWORD):
        raise DemoError("The test user could not be made")
    with SessionLocal() as db:
        # Nothing listens on this address, so nothing answers either.
        db.add(ModelEndpoint(id="demo", name="Demo server", base_url="http://127.0.0.1:9/v1", is_enabled=True, endpoint_kind="local",
                             cached_models=json.dumps([MODEL]), model_refresh_mode="disabled"))
        # The Claude subscription row, so Settings, Add Models has its Usage button and the API credit block.
        # A subscription row is only visible to its owner, so it gets the test user.
        db.add(ModelEndpoint(id="claude-demo", name="Claude Subscription", base_url="https://claude-code.invalid/v1",
                             is_enabled=True, endpoint_kind="api", model_type="llm", supports_tools=False, owner=USER,
                             cached_models=json.dumps(["claude-opus"]), model_refresh_mode="disabled"))
        db.commit()
    repo = os.path.join(folder, "code")
    os.makedirs(repo)
    with open(os.path.join(repo, "hours.py"), "w", encoding="utf-8") as file:
        file.write("def hours(run):\n    return run['minutes'] / 60\n")
    for command in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=Demo", "-c", "user.email=demo@localhost", "commit", "-q", "-m", "Start"]):
        subprocess.run(["git", *command], cwd=repo, check=True)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    store = Store(os.path.join(DATA_DIR, "project_threads"))
    chosen = {"main_endpoint_id": "demo", "main_model": MODEL, "thread_endpoint_id": "demo", "thread_model": MODEL}
    # A project that opened the home network: the questions about it, and a thread that used it. See src/project_threads/commands.py.
    house = store.create_project(USER, "House project", repo, "main", **chosen)["id"]
    store.set_home_addresses([{"address": "192.168.1.10", "name": "Unraid"}])
    store.save_project_key(house, "UNRAID_API_KEY", "sample")
    store.update_project(house, commands_on=1, commands_home=1, github_repo="demo/sample")
    asks = {"id": "ask", "call_id": "home-1", "box": "home", "internet": False, "home": ["192.168.1.10 (Unraid)"], "keys": ["UNRAID_API_KEY"],
            "access": True, "once": True, "always": [], "since": time.time()}
    for title, task, extra in (
            ("Read the disks", "Show how full the disks are", {"command": "python3 disks.py --server 192.168.1.10"}),
            ("Prove the disks", "Prove that the disks are read", {"command": "python3 -m pytest -q test_disks.py", "once": False}),
            ("Look at the shares", "Show the shares", {"command": "python3 shares.py", "access": False, "always": ["python3 shares.py"]})):
        chat = store.create_thread(house, title)["id"]
        store.update_chat(chat, branch=f"odysseus/{title.lower().replace(' ', '-')}", status="waiting", base_commit=commit, head_commit=commit,
                          asked=json.dumps({**asks, **extra}), **({} if extra.get("access", True) else {"home_since": time.time(), "home_always": 1}))
        store.add_message(chat, "user", task)
        store.add_message(chat, "assistant", "The script is ready. I try it on your server now.")
    used = store.create_thread(house, "Warn when a disk is full")["id"]
    store.update_chat(used, branch="odysseus/warn-when-a-disk-is-full", status="done", base_commit=commit, head_commit="0" * 40, change_count="2 48 3",
                      home_since=time.time(), pr_state="blocked", pr_problem=AFTER_HOME, pr_note=WAITS_AFTER_HOME, summary="The page warns when a disk is full.")
    store.add_message(used, "user", "Warn when a disk is almost full")
    store.add_message(used, "assistant", "The page warns when a disk is more than 90% full. I tried it on your server: disk 3 gives the warning.")

    project = store.create_project(USER, "Sample project", repo, "main", **chosen)
    store.create_project(USER, "Second project", repo, "main", **chosen)
    store.update_project(project["id"], overview="A small program that counts hours. Only sample data.")
    store.add_note(project["id"], "Texts on the screen are in English", "you")
    main = store.main_chat(project["id"])["id"]
    store.add_message(main, "user", "Show how long a run took")
    store.add_message(main, "assistant", "I started a thread for that: **Hours of a run**.")

    def thread(title: str, status: str, said: list[tuple[str, str]], **fields) -> str:
        chat = store.create_thread(project["id"], title)["id"]
        store.update_chat(chat, branch=f"odysseus/{title.lower().replace(' ', '-')}", status=status, base_commit=commit, head_commit=commit, **fields)
        for role, text in said:
            store.add_message(chat, role, text)
        return chat

    ok = {"ok": True, "why": "it passes on your code", "command": "python3 test_hours.py", "tests": ["test_hours.py"], "minutes": 10,
          "commit": commit, "output": "2 passed", "before": "1 failed"}
    thread("Hours of a run", "done", [("user", "Show the hours of a run"), ("assistant", "The page shows the hours now.")],
           summary="The page shows the hours now.")
    done = next(chat for chat in store.list_chats(project["id"]) if chat["title"] == "Hours of a run")
    store.mark_chat(done["id"], done_check=json.dumps({
        "points": [{"text": "The page shows the hours", "how": "test", "proof": ok}, {"text": "What worked still works", "how": "kept", "proof": ok}],
        "rounds": [{"began": time.time() - 60, "at": time.time(), "wrong": []}], "rounds_left": 3, "repairs": 0, "until": 0, "by": "claude-opus",
        "alone": False, "checked": commit, "skip": "", "stuck": False, "accepted": False, "finishing": False}))
    # The hours as numbers: read in full once more after steps were removed, and most of the time spent on thinking.
    for step, (read, reused, again, seconds) in enumerate(((9_000, 0, "", (2, 5, 60, 20)), (1_500, 9_000, "", (0, 1, 190, 80)),
                                                           (62_000, 1_000, "lost", (14, 71, 240, 95)), (900, 63_000, "", (0, 1, 45, 130))), 1):
        store.add_timing(project["id"], done["id"], "model", step, sum(seconds), MODEL, **dict(zip(("wait", "read", "think", "write"), seconds)),
                         out=(seconds[2] + seconds[3]) * 60, thoughts=seconds[2] * 60, tokens_read=read, reused=reused, read_speed=870, write_speed=60,
                         **({"again": again} if again else {}))
        store.add_timing(project["id"], done["id"], "tool", step, 21, name="run_command" if step > 1 else "read_file")
    store.add_timing(project["id"], done["id"], "check", 4, 75)
    thread("Repair the total", "error", [("user", "The total is wrong"), ("assistant", "I look at hours.py first.")],
           error="The model server does not answer", summary="The model server does not answer")
    thread("Better colours", "stopped", [("user", "Use other colours")], summary="Stopped. The work so far is kept.")
    # A thread whose model looked at a screenshot of its own work. See src/project_threads/eyes.py.
    looked = thread("Hours on a page", "done", [("user", "Show the hours of a run on a page")], summary="The page shows the hours of a run now.")
    seen = store.add_seen_picture(project["id"], looked, "screen.png", sample_picture())
    steps = (("read_file", {"path": "hours.py"}, "def hours(run):"), ("write_file", {"path": "page.html", "content": "<h1>Hours</h1>"}, "Wrote page.html"),
             ("look_at_picture", {"path": "shots/screen.png"}, "shots/screen.png follows right after this, as a picture."))
    calls = [{"id": f"call-{number}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
             for number, (name, arguments, _) in enumerate(steps)]
    store.add_message(looked, "assistant", "", {"tool_calls": calls})
    for call, (name, _, result) in zip(calls, steps):
        pictures = {"pictures": [{"id": seen["id"], "name": "shots/screen.png"}]} if name == "look_at_picture" else {}
        store.add_message(looked, "tool", result, {"call_id": call["id"], "name": name, "ok": True, **pictures})
    store.add_message(looked, "assistant", "The page shows the hours of a run now. I looked at a screenshot of it: the title and the four lines are there.")
    # A thread that checked the page of the project in a browser, before and after a repair. See src/project_threads/page_check.py.
    game = thread("Start button of the game", "done", [("user", "Nothing happens when I press Start in the game")],
                  summary="The game starts when you press Start.")
    checks = (
        ("The screen stays black after Start. The console names game.js line 42: player is undefined. I repair that first.", True,
         {"address": "http://localhost:5173/", "clicked": ["Start"], "missed": "", "count": 1,
          "errors": [{"text": "TypeError: player is undefined", "place": "game.js:42"}]}),
        ("The game starts when you press Start now. I checked the page again: the player is on the screen and the console has no errors.", False,
         {"address": "http://localhost:5173/", "clicked": ["Start"], "missed": "", "count": 0, "errors": []}))
    for number, (answer, black, found) in enumerate(checks):
        change = {"id": f"change-{number}", "type": "function", "function": {
            "name": "edit_file" if number else "read_file", "arguments": json.dumps({"path": "game.js"})}}
        check = {"id": f"check-{number}", "type": "function", "function": {"name": "check_page", "arguments": json.dumps({"click": ["Start"]})}}
        store.add_message(game, "assistant", "", {"tool_calls": [change, check]})
        store.add_message(game, "tool", "Changed game.js" if number else "const player = players[0];", {"call_id": change["id"], "name": change["function"]["name"], "ok": True})
        shot = store.add_seen_picture(project["id"], game, "page.png", sample_picture(game="black" if black else "player"))
        store.add_message(game, "tool", f"[Checked the page in {9 - number} s: http://localhost:5173/]", {
            "call_id": check["id"], "name": "check_page", "ok": True, "page": found, "pictures": [{"id": shot["id"], "name": "page.png"}], "seconds": 9 - number})
        store.add_message(game, "assistant", answer)

    # A page with a script in it, that a thread shows.
    store.show_file(project["id"], looked, "hours.html", "page", b"<h1>Hours of a run</h1><p id='n'>Press Run scripts for the total</p>"
                    b"<script>document.getElementById('n').textContent = '3 hours'</script>")
    # A finished exam on the sample tasks, so the Progress tab of Second brain has results to copy and runs to open. See src/project_threads/exam.py.
    exam_folder = os.path.join(DATA_DIR, "project_threads", "exam")
    exam_tasks = {"1": "Show the hours of a run", "2": "Repair the total"}
    right = {("1", "old"): True, ("1", "new"): True, ("2", "old"): False, ("2", "new"): True}
    runs = []
    for number in (1, 2):
        for task, title in exam_tasks.items():
            for way in ("old", "new"):
                result = {"passed": right[task, way], "ended": True, "tests": 3, "count": 3, "seconds": 480.0, "steps": 9, "questions": 0, "why": ""}
                runs.append({"task": task, "basis": way, "round": number, **result})
                kept = {
                    "messages": [
                        {"role": "user", "content": f"Redo this pull request, the {way} way: {title}."},
                        {"role": "assistant", "content": "I looked at the code, changed it and ran the tests.",
                         "meta": {"tool_calls": [{"function": {"name": "run_command", "arguments": '{"command": "python3 test_hours.py"}'}}]}},
                    ],
                    "result": result,
                    "tests": "3 passed in 0.4s" if right[task, way] else "test_hours.py::test_hours FAILED",
                    "changes": "--- a/hours.py\n+++ b/hours.py\n@@\n-    return run['minutes']\n+    return run['minutes'] / 60\n",
                }
                path = os.path.join(exam_folder, "runs", "20261224-000000", f"{task}-{way}-{number}.json.gz")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with gzip.open(path, "wt", encoding="utf-8") as file:
                    json.dump(kept, file)
    state = {"id": "20261224-000000", "started_at": time.time() - 7200, "status": "finished", "why": "", "rounds": 2,
             "about": {"model": MODEL, "bases": {"old": True, "new": True}},
             "tasks": {task: {"title": title, "problem": ""} for task, title in exam_tasks.items()}, "runs": runs}
    os.makedirs(exam_folder, exist_ok=True)
    with open(os.path.join(exam_folder, "state.json"), "w", encoding="utf-8") as file:
        json.dump(state, file)


def keep_laptop(folder: str) -> None:
    """The models of the laptop, for the Laptop tab. Odysseus wants to see new times, else the Companion seems to be off."""
    def model(name: str, status: str, **fields) -> dict:
        return {"id": name, "quant": name.split("-", 3)[-1], "size": 30 << 30, "status": status, "error": "", "memory": 38 << 30, "least": 32 << 30,
                "context": 262144, "chosen": 0, "again": False, "contexts": [{"size": 262144, "memory": 38 << 30, "fits": True}],
                "cache": None, "slots": None, "run": False, "repo": "demo/models", "progress": None, **fields}

    state = {"server": "running", "error": "", "notice": "", "build": "demo", "engine": None, "port": 9, "gpu_use": None, "free_bytes": 500 << 30,
             "room_bytes": 60 << 30, "found": [], "screen": "on", "power": "mains", "models": [
                 model("Demo-35B-A3B-UD-Q6_K_XL", "loaded", slots={"count": 4, "context": 262144}, cache={"mb": 8192, "checkpoints": 32, "most": True}),
                 model("Small-4B-IT-Q8_0", "sleeping", context=131072, size=4 << 30, memory=6 << 30, least=5 << 30, slots={"count": 4, "context": 131072},
                       cache={"mb": 2048, "checkpoints": 8, "most": False}),
                 model("Other-9B-IT-Q4_K_M", "ready", size=6 << 30, memory=9 << 30, least=7 << 30)]}
    path = os.path.join(folder, "data", "laptop-models", "state.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def speed_test(name: str, ago: int, short: float, long: float, both: tuple[float, float, float]) -> dict:
        """A speed test of some minutes ago, for the card Speed test."""
        rows = [{"length": length, "target": tokens, "tokens": tokens + 3, "read": read, "write": write, "one_note": "", "two_note": "",
                 "two": {"read": [read / 2, read / 2], "write": [two, two]}}
                for (length, tokens, read), write, two in zip((("short", 2000, 1520.0), ("medium", 30000, 1490.0), ("long", 100000, 1450.0)),
                                                             (short, (short + long) / 2, long), both)]
        return {"id": name, "time": round(time.time()) - 60 * ago, "model": name, "quant": name.split("-", 3)[-1], "build": "demo",
                "context": 262144, "screen": "on", "power": "mains", "counts": True, "broke": False, "rows": rows}

    with open(os.path.join(os.path.dirname(path), "speed-tests.json"), "w", encoding="utf-8") as file:
        json.dump({"tests": [speed_test("Demo-35B-A3B-UD-Q6_K_XL", 5, 47.0, 38.0, (29.0, 26.0, 12.0)),
                             speed_test("Demo-35B-A3B-UD-IQ4_XS", 19, 86.0, 71.0, (51.0, 46.0, 22.0))]}, file)

    def write() -> None:
        while os.path.isdir(os.path.dirname(path)):
            with open(path + ".new", "w", encoding="utf-8") as file:
                json.dump({"time": time.time(), **state}, file)
            os.replace(path + ".new", path)
            time.sleep(1)

    threading.Thread(target=write, daemon=True).start()


def serve(folder: str, port: int) -> None:
    sys.path.insert(0, ROOT)
    import dotenv
    dotenv.load_dotenv = lambda *args, **kwargs: False  # .env of a real Odysseus next to this code holds keys and addresses
    add_sample_data(folder)
    keep_laptop(folder)
    # The API credit with sample numbers, so both places have something to show without the internet.
    # With a reference date and a starting balance, like the real use: $191.81 on the 26th.
    # CLAUDE_DEMO_CREDIT switches the picture: "ok" (default), "no_key", or "refused401"/"refused403"/
    # "refused404" for the message that belongs to that answer of Anthropic. Only sk-ant-DEMO, never a key.
    from src.parameters import save_parameter

    scenario = os.environ.get("CLAUDE_DEMO_CREDIT", "ok")
    import routes.claude_credit_routes as credit_routes

    if scenario != "no_key":
        save_parameter("CLAUDE_CREDIT_ADMIN_KEY", "sk-ant-DEMO")
        save_parameter("CLAUDE_CREDIT_SINCE", "2026-12-20T00:00:00+01:00")
    if scenario == "ok":
        credit_routes._cost_since = lambda key, anchor, now=None: {"amount": 0.0, "currency": "USD", "refreshed_at": None}
    elif scenario.startswith("refused"):
        code = int(scenario[len("refused"):])
        base = {401: credit_routes._KEY_UNKNOWN, 403: credit_routes._NO_ACCESS,
                404: credit_routes._NOT_FOUND}[code]

        def refused(key, anchor, now=None, _base=base):
            raise credit_routes.CreditError(f"{_base} Anthropic says: invalid x-api-key.")

        credit_routes._cost_since = refused
    import uvicorn

    from app import app
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


# The browser, through its own pipe, so no extra package is needed

class Browser:
    def __init__(self, folder: str, size: tuple[int, int]) -> None:
        program = next(filter(None, (os.environ.get("CHROME_BIN"), *map(shutil.which, _BROWSERS))), None)
        if not program:
            raise DemoError("There is no Chromium here. Set CHROME_BIN when it is in another place.")
        theirs_in, self._out = os.pipe()
        self._in, theirs_out = os.pipe()
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        # The browser reads from 3 and writes to 4. This puts the two pipes there, whatever numbers they have here.
        from src.project_threads.page_probe import launch
        self._process = launch(
            [program, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run",
             "--disable-background-networking", "--remote-debugging-pipe", f"--user-data-dir={os.path.join(folder, 'browser')}",
             f"--window-size={size[0]},{size[1]}", "about:blank"],
            theirs_in, theirs_out, env={**os.environ, "HOME": folder, "TMPDIR": folder}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(theirs_in)
        os.close(theirs_out)
        self._count, self._rest, self._session, self.errors = 0, b"", "", []
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        self._session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.call("Runtime.enable")
        self.call("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1], deviceScaleFactor=1, mobile=False)

    def _read(self, until: float) -> dict:
        while b"\0" not in self._rest:
            if not select.select([self._in], [], [], max(0, until - time.monotonic()))[0]:
                raise DemoError("The browser does not answer")
            part = os.read(self._in, 1 << 20)
            if not part:
                raise DemoError("The browser stopped")
            self._rest += part
        line, _, self._rest = self._rest.partition(b"\0")
        return json.loads(line)

    def call(self, method: str, **params) -> dict:
        self._count += 1
        message = {"id": self._count, "method": method, "params": params, **({"sessionId": self._session} if self._session else {})}
        data = json.dumps(message).encode() + b"\0"
        while data:
            data = data[os.write(self._out, data):]
        until = time.monotonic() + 60
        while True:
            answer = self._read(until)
            if answer.get("method") == "Runtime.exceptionThrown":
                about = answer["params"]["exceptionDetails"]
                self.errors.append(about.get("exception", {}).get("description") or about.get("text", ""))
            if answer.get("id") == self._count:
                if "error" in answer:
                    raise DemoError(f"{method}: {answer['error'].get('message')}")
                return answer["result"]

    def run(self, script: str):
        result = self.call("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            about = result["exceptionDetails"]
            raise DemoError(f"JavaScript: {about.get('exception', {}).get('description') or about.get('text')}")
        return result["result"].get("value")

    def click(self, wanted: str) -> None:
        until = time.monotonic() + STEP_S
        while not self.run(f"{_FIND}({json.dumps(wanted)})"):
            if time.monotonic() > until:
                raise DemoError(f"Nothing visible fits {wanted}")
            time.sleep(0.2)

    def close(self) -> None:
        self._process.kill()
        self._process.wait()
        os.close(self._in)
        os.close(self._out)


# From the outside

def sign_in(address: str, server: subprocess.Popen, log: str) -> http.cookiejar.CookieJar:
    cookies = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(cookies))
    request = urllib.request.Request(f"{address}/api/auth/login", json.dumps({"username": USER, "password": PASSWORD}).encode(),
                                     {"Content-Type": "application/json", "Origin": address})
    until = time.monotonic() + START_S
    while True:
        try:
            client.open(request, timeout=10).close()
            return cookies
        except (urllib.error.URLError, OSError) as exc:
            if server.poll() is not None or time.monotonic() > until or isinstance(exc, urllib.error.HTTPError):
                with open(log, encoding="utf-8", errors="replace") as file:
                    raise DemoError(f"Odysseus did not start ({exc}):\n{file.read()[-4000:]}") from exc
            time.sleep(0.3)


def screenshot(target: str, steps: list[tuple[str, str]], size: tuple[int, int]) -> None:
    folder = tempfile.mkdtemp(prefix="demo-")
    log = os.path.join(folder, "log.txt")
    server = browser = None
    try:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with open(log, "wb") as output:
            server = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--inside", folder, str(port)], cwd=folder,
                                      env=environment(folder, port), stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        address = f"http://127.0.0.1:{port}"
        cookies = sign_in(address, server, log)
        browser = Browser(folder, size)
        for cookie in cookies:
            browser.call("Network.setCookie", name=cookie.name, value=cookie.value, url=address, httpOnly=True)
        browser.call("Page.navigate", url=address)
        until = time.monotonic() + STEP_S
        while browser.run("location.host && document.readyState") != "complete" and time.monotonic() < until:
            time.sleep(0.2)
        time.sleep(1.5)
        for kind, value in steps:
            if kind == "click":
                browser.click(value)
            elif kind == "type":
                browser.call("Input.insertText", text=value)
            elif kind == "js":
                print(json.dumps(browser.run(value), ensure_ascii=False))
            time.sleep(float(value) if kind == "wait" else 0.7)
        picture = base64.b64decode(browser.call("Page.captureScreenshot", format="png")["data"])
        with open(target, "wb") as file:
            file.write(picture)
        for error in browser.errors:
            print(f"Error in the page: {error}")
        print(f"Wrote {target}. Odysseus with sample data, user {USER}.")
    finally:
        if browser:
            browser.close()
        if server:
            server.terminate()
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        shutil.rmtree(folder, ignore_errors=True)


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["--inside"]:
        serve(arguments[1], int(arguments[2]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="the .png file to write")
    parser.add_argument("--size", default="1400x900", help="width x height, such as 390x844 for a phone")
    for kind in ("click", "type", "js", "wait"):
        parser.add_argument(f"--{kind}", dest="steps", action="append", type=lambda value, kind=kind: (kind, value))
    chosen = parser.parse_args(arguments)
    try:
        width, height = (int(part) for part in chosen.size.split("x"))
        screenshot(os.path.abspath(chosen.target), chosen.steps or [], (width, height))
    except (DemoError, ValueError) as exc:
        print(f"No screenshot: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
