"""The page check of a thread: its model opens the page of the project in a browser and sees it. See src/project_threads/page_check.py."""
import asyncio
import base64
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

if sys.platform != "linux":
    pytest.skip("The page check runs in the box for commands, on Linux only", allow_module_level=True)

from src.project_threads import box_server, exam_runner, models, own_settings, page_check, page_probe
from src.project_threads.commands import OFFLINE, RUN_COMMAND
from src.project_threads.git_ops import remove_folder
from src.project_threads.page_check import CHECK_PAGE, PageCheck, clean_settings, read_picture, read_result, tell, where
from src.project_threads.tools import ToolError
from tests import short_folder
from tests.test_project_commands import needs_box, places, thread  # noqa: F401
from tests.test_project_threads import FakeModel, call, git, repo, settle, setup  # noqa: F401

needs_browser = pytest.mark.skipif(not (os.environ.get("CHROME_BIN") or any(map(shutil.which, page_probe._BROWSERS))), reason="needs Chromium")
SEES = "The screenshot follows right after this, as a picture. Look at it before you say that the page is right."
ERROR = {"text": "TypeError: Cannot read properties of undefined (reading 'position')", "place": "game.js:14"}


def picture(kind="PNG", size=(64, 40), colour="navy"):
    content = io.BytesIO()
    Image.new("RGB", size, colour).save(content, kind)
    return content.getvalue()


SCREEN = picture()


def printed(noise="", **changes):
    """What the script in the box prints for a page that it could look at."""
    result = {"ok": True, "address": "http://127.0.0.1:34609/", "served": True, "title": "Space game", "status": 200, "loaded": True,
              "clicked": ["Start"], "missed": "", "errors": [ERROR], "error_count": 1, "outside": False, "dialogs": [], "seconds": 5.6,
              "picture": base64.b64encode(SCREEN).decode(), **changes}
    return f"{noise}\n{page_probe.MARK}{json.dumps(result)}\n"


class FakeBox:
    """Stands in for the box of commands. It answers what the page check would print there."""

    def __init__(self):
        self.asked, self.answers, self.busy, self.most, self.gate, self.is_ready = [], [], 0, 0, None, True

    async def ready(self, box=OFFLINE):
        return self.is_ready

    async def run(self, folder, command, box, seconds, on_text, keys=None):
        self.asked.append({"folder": folder, "command": command, "box": box, "seconds": seconds, "keys": keys})
        self.busy += 1
        self.most = max(self.most, self.busy)
        try:
            if self.gate:
                await self.gate.wait()
            answer = self.answers.pop(0) if self.answers else printed()
            if isinstance(answer, Exception):
                raise answer
            text, why = answer if isinstance(answer, tuple) else (answer, "")
            for start in range(0, len(text), 32_768):  # the box sends what a command prints in pieces
                on_text(text[start:start + 32_768])
            return (None if why else 0), why
        finally:
            self.busy -= 1


@pytest.fixture
def checked(setup, monkeypatch):
    runner, project, fake = setup
    box = FakeBox()
    monkeypatch.setattr(runner.commands.boxes, "ready", box.ready)
    monkeypatch.setattr(runner.commands.boxes, "run", box.run)
    return runner, project, fake, box


async def run(checked, *steps):
    runner, project, fake, _ = checked
    fake.script["thread"] = [*steps]
    chat_id = runner.start_thread(project, "Look", "look at the page")["id"]
    await settle(runner)
    return runner.store.get_chat(chat_id), runner.store.list_messages(chat_id)


def result_of(messages):
    return next(message for message in messages if message["meta"].get("name") == "check_page")


def sent(box, number=-1):
    """The words of the command that went to the box, and what the script was asked."""
    words = shlex.split(box.asked[number]["command"])
    return words, json.loads(words[-1])


def parts_of(messages):
    return [part for message in messages if isinstance(message["content"], list) for part in message["content"]]


# A thread checks the page

@pytest.mark.asyncio
async def test_the_model_of_a_thread_checks_the_page_and_sees_it(checked):
    runner, project, fake, box = checked
    chat, messages = await run(checked, [call("check_page", click=["Start"], size="390x844")], [{"delta": "The screen stays blue."}])
    assert chat["status"] == "done" and "check_page" in fake.requests[0][2]
    found = result_of(messages)
    assert found["meta"]["ok"] and found["content"] == (
        "[Checked the page in 6 s: index.html, served from your copy of the code]\nTitle: Space game\nClicked: Start\nConsole: 1 error\n"
        f"- TypeError: Cannot read properties of undefined (reading 'position') (game.js:14)\n{SEES}")
    # What the page of Odysseus shows about it.
    assert found["meta"]["page"] == {"address": "index.html", "errors": [ERROR], "clicked": ["Start"], "missed": "", "count": 1}
    kept = runner.store.list_shown_files(project["id"])
    assert [(item["kind"], item["name"]) for item in kept] == [("seen", "page.png")]
    assert found["meta"]["pictures"] == [{"id": kept[0]["id"], "name": "page.png"}] and found["meta"]["seconds"] >= 0
    # The model sees the screenshot right after the answer of the tool.
    assert not parts_of(fake.requests[0][1])
    after = fake.requests[1][1]
    place = next(index for index, message in enumerate(after) if message["role"] == "tool")
    text, seen = after[place + 1]["content"]
    assert text["text"] == "[The screenshot of the page that you asked to check. This is not a message from the user.]\n[Picture: page.png]"
    assert seen == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(SCREEN).decode()}}
    # It ran as one command in the box without a network and without keys, in the copy of this thread.
    assert box.asked == [{"folder": f"{project['id']}/{chat['id']}", "command": box.asked[0]["command"], "box": OFFLINE,
                          "seconds": page_check.MAX_SECONDS, "keys": {}}]
    words, asked = sent(box)
    with open(page_probe.__file__, encoding="utf-8") as file:
        assert words[:-1] == ["python3", "-I", "-c", file.read()]
    assert asked == {"command": "", "address": "", "page": "", "click": ["Start"], "wait": None, "size": "390x844"}
    # Looking changes nothing in the code.
    assert chat["head_commit"] == chat["base_commit"]


@pytest.mark.asyncio
async def test_the_settings_of_the_project_say_how_the_page_starts(checked):
    runner, project, _, box = checked
    runner.store.update_project(project["id"], page_command="npm run dev", page_address="http://localhost:5173/")
    box.answers = [printed(address="http://localhost:5173/settings", served=False, clicked=[], errors=[], error_count=0, seconds=9.2)]
    _, messages = await run(checked, [call("check_page", page=" /settings ", wait=5)], [{"delta": "Fine."}])
    found = result_of(messages)
    assert found["content"] == f"[Checked the page in 9 s: http://localhost:5173/settings]\nTitle: Space game\nConsole: no errors\n{SEES}"
    assert found["meta"]["page"] == {"address": "http://localhost:5173/settings", "errors": [], "clicked": [], "missed": "", "count": 0}
    assert sent(box)[1] == {"command": "npm run dev", "address": "http://localhost:5173/", "page": "/settings", "click": [], "wait": 5, "size": ""}


@pytest.mark.asyncio
async def test_every_check_keeps_its_own_screenshot(checked):
    runner, project, fake, box = checked
    before, after = picture(colour="black"), picture(colour="green")
    box.answers = [printed(picture=base64.b64encode(before).decode()), printed(picture=base64.b64encode(after).decode(), errors=[], error_count=0)]
    _, messages = await run(checked, [call("check_page")], [call("check_page", click=["Start"])], [{"delta": "Now it works."}])
    checks = [message["meta"] for message in messages if message["meta"].get("name") == "check_page"]
    assert [meta["page"]["count"] for meta in checks] == [1, 0] and len({meta["pictures"][0]["id"] for meta in checks}) == 2
    # The user reads page.png under both. The kept copies have their own names.
    assert [meta["pictures"][0]["name"] for meta in checks] == ["page.png", "page.png"]
    assert sorted(item["name"] for item in runner.store.list_shown_files(project["id"])) == ["page 2.png", "page.png"]
    seen = [part["image_url"]["url"] for part in parts_of(fake.requests[2][1]) if part["type"] == "image_url"]
    assert [base64.b64decode(url.split(",")[1]) for url in seen] == [before, after]


@pytest.mark.asyncio
async def test_a_large_screenshot_comes_as_a_jpg(checked):
    runner, project, _, box = checked
    photo = picture("JPEG", (1280, 800))
    box.answers = [printed(picture=base64.b64encode(photo).decode())]
    _, messages = await run(checked, [call("check_page")], [{"delta": "Seen."}])
    assert result_of(messages)["meta"]["pictures"][0]["name"] == "page.jpg"
    assert [item["name"] for item in runner.store.list_shown_files(project["id"])] == ["page.jpg"]


@pytest.mark.asyncio
async def test_a_model_that_cannot_see_right_now_judges_by_the_console(checked):
    runner, _, fake, _ = checked
    runner._blind[("http://local", "m")] = time.monotonic()
    _, messages = await run(checked, [call("check_page")], [{"delta": "The console has one error."}])
    found = result_of(messages)
    assert found["meta"]["ok"] and found["content"].endswith(
        "\nYou cannot see the screenshot now. Judge by the console, and say in your answer that you did not see the page.")
    assert "Console: 1 error" in found["content"] and not parts_of(fake.requests[1][1])


# Who gets the tool

@pytest.mark.asyncio
async def test_only_a_thread_that_sees_and_runs_commands_gets_the_tool(checked):
    runner, project, fake, box = checked
    fake.script["main"] = [[{"delta": "Hello."}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "Hello")
    await settle(runner)
    assert fake.requests[-1][0] == "main" and "check_page" not in fake.requests[-1][2]

    await run(checked, [{"delta": "Done."}])
    assert {"check_page", "run_command"} <= fake.requests[-1][2]

    runner._resolve_model = lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}, sees=False)
    await run(checked, [{"delta": "Done."}])
    assert "check_page" not in fake.requests[-1][2] and "run_command" in fake.requests[-1][2]

    runner._resolve_model = lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {})
    box.is_ready = False
    await run(checked, [{"delta": "Done."}])
    assert not {"check_page", "run_command"} & fake.requests[-1][2]

    box.is_ready = True
    runner.store.update_project(project["id"], commands_on=0)
    await run(checked, [{"delta": "Done."}])
    assert not {"check_page", "run_command"} & fake.requests[-1][2]
    assert not box.asked


def test_the_exam_and_the_tool_for_settings_leave_the_page_check_out():
    names = [tool["function"]["name"] for tool in exam_runner.ExamRunner.offered(None, [CHECK_PAGE, RUN_COMMAND])]
    assert names == ["run_command"]
    # How the page starts is typed by the user. A model that could change it would choose its own command without a question.
    fields = {field for kind in own_settings._SETTINGS.values() for _, _, field in kind.values()}
    assert not {"page_command", "page_address"} & fields and "commands_on" in fields


# What stops a check

async def refused(checked, *arguments, **named):
    runner, project, fake, box = checked
    chat, messages = await run(checked, [call("check_page", *arguments, **named)], [{"delta": "I go on without it."}])
    found = result_of(messages)
    assert chat["status"] == "done" and not found["meta"]["ok"] and found["content"].startswith("Error: ")
    assert "page" not in found["meta"] and "pictures" not in found["meta"]
    assert not runner.store.list_shown_files(project["id"]) and not parts_of(fake.requests[1][1])
    return found["content"][len("Error: "):]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,told", [
    (("", "time"), "The page check did not finish. It took longer than 5 minutes, so it was stopped."),
    (("", "space"), "The page check did not finish. It was stopped, because the disk is almost full."),
    (("", "something new"), "The page check did not finish. It was stopped."),
    (ToolError("Commands cannot run on this computer right now. Go on without them and say so."),
     "Commands cannot run on this computer right now. Go on without them and say so."),
    (f"\n{page_probe.MARK}" + json.dumps({"ok": False, "why": "Nothing listened at http://localhost:5173/ after 90 seconds. The start command printed:\nvite: not found"}),
     "Nothing listened at http://localhost:5173/ after 90 seconds. The start command printed:\nvite: not found"),
    (f"\n{page_probe.MARK}" + json.dumps({"ok": False}), "The page could not be looked at."),
    ("bash: line 1: python3: command not found\n", "The page check gave no result. It printed:\nbash: line 1: python3: command not found"),
    ("", "The page check gave no result. It printed:\n[nothing]"),
    (f"\n{page_probe.MARK}[1, 2]\n", f"The page check gave no result. It printed:\n{page_probe.MARK}[1, 2]"),
    (f"\n{page_probe.MARK}{{\"ok\": true, \"picture\"", f"The page check gave no result. It printed:\n{page_probe.MARK}{{\"ok\": true, \"picture\""),
    (printed(picture=""), "The page check gave no screenshot that can be used. Try it once more."),
    (printed(picture="not base64 !"), "The page check gave no screenshot that can be used. Try it once more."),
    (printed(picture=base64.b64encode(b"GIF89a" + bytes(40)).decode()), "The page check gave no screenshot that can be used. Try it once more."),
    (printed(picture=17), "The page check gave no screenshot that can be used. Try it once more."),
])
async def test_a_check_that_did_not_work_tells_the_model_why(checked, answer, told):
    checked[3].answers = [answer]
    assert await refused(checked) == told


@pytest.mark.asyncio
async def test_a_screenshot_that_does_not_open_is_not_shown_to_the_model(checked):
    # The model server refuses a whole question for one picture that it cannot open, and this one would stay among the newest.
    checked[3].answers = [printed(picture=base64.b64encode(SCREEN[:len(SCREEN) // 2]).decode())]
    assert (await refused(checked)).startswith("page.png cannot be opened as a picture")


@pytest.mark.asyncio
async def test_too_much_output_is_not_read(checked, monkeypatch):
    monkeypatch.setattr(page_check, "_MAX_OUTPUT_CHARS", 50_000)
    checked[3].answers = [printed(noise="x" * 60_000)]
    assert await refused(checked) == "The page check printed too much to read. Try it once more."


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments,told", [
    ({"click": ["a"] * 11}, "click must be a list of at most 10 texts or CSS selectors"),
    ({"click": [1]}, "click must be a list of at most 10 texts or CSS selectors"),
    ({"click": ["  "]}, "click must be a list of at most 10 texts or CSS selectors"),
    ({"click": ["x" * 201]}, "click must be a list of at most 10 texts or CSS selectors"),
    ({"click": {"text": "Start"}}, "click must be a list of at most 10 texts or CSS selectors"),
    ({"page": "x" * 301}, "page must be a path, such as /settings or game/index.html"),
    ({"page": 3}, "page must be a path, such as /settings or game/index.html"),
    ({"wait": -1}, "wait must be a number of seconds"), ({"wait": "long"}, "wait must be a number of seconds"),
    ({"wait": True}, "wait must be a number of seconds"),
    ({"size": "wide"}, "size must be width x height, such as 1280x800, with sides from 200 to 2000"),
    ({"size": "100x800"}, "size must be width x height, such as 1280x800, with sides from 200 to 2000"),
    ({"size": "1280x9000"}, "size must be width x height, such as 1280x800, with sides from 200 to 2000"),
    ({"size": 1280}, "size must be width x height, such as 1280x800, with sides from 200 to 2000"),
])
async def test_what_the_model_asks_is_checked_before_anything_runs(checked, arguments, told):
    assert await refused(checked, **arguments) == told
    assert not checked[3].asked


@pytest.mark.asyncio
async def test_what_the_model_asks_is_tidied(checked):
    await run(checked, [call("check_page", click="Start", wait=500, size=" 390 X 844 ", page="")], [{"delta": "Seen."}])
    assert sent(checked[3])[1] == {"command": "", "address": "", "page": "", "click": ["Start"], "wait": page_probe.MAX_WAIT_S, "size": "390x844"}


@pytest.mark.asyncio
async def test_commands_that_the_user_switched_off_stop_the_check(checked):
    runner, project, _, box = checked

    def switch_off(messages):
        runner.store.update_project(project["id"], commands_on=0)
        return [call("check_page")]

    chat, messages = await run(checked, switch_off, [{"delta": "I go on without it."}])
    assert result_of(messages)["content"] == ("Error: The user switched commands off in this project, and the page check needs them. "
                                              "Go on without it and say so.")
    assert not box.asked and chat["status"] == "done"


@pytest.mark.asyncio
async def test_a_start_command_that_the_user_never_allows_does_not_run(checked):
    runner, project, _, box = checked
    runner.store.update_project(project["id"], page_command="sudo npm run dev", page_address="http://localhost:5173/")
    assert await refused(checked) == ("The start command of the page check uses sudo, which the user never allows in this project. "
                                      "Go on without the page check and tell the user.")
    assert not box.asked


@pytest.mark.asyncio
async def test_the_main_chat_cannot_check_a_page(checked):
    runner, project, fake, box = checked
    fake.script["main"] = [[call("check_page")], [{"delta": "No."}]]
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "Look at the page")
    await settle(runner)
    found = result_of(runner.store.list_messages(main))
    assert found["content"] == "Error: Only a thread can check the page of its copy of the code" and not box.asked


@pytest.mark.asyncio
async def test_one_page_is_checked_at_a_time(checked):
    """All boxes share one network. Two pages that start at the same address would be taken for each other."""
    runner, project, fake, box = checked
    box.gate = asyncio.Event()
    fake.script["thread"] = [[call("check_page")], [call("check_page")], [{"delta": "Seen."}], [{"delta": "Seen."}]]
    first, second = (runner.start_thread(project, f"Look {number}", "look at the page")["id"] for number in (1, 2))
    end = time.monotonic() + 20
    while not (box.busy == 1 and "waiting to check the page" in {runner.live.get(chat, {}).get("activity") for chat in (first, second)}):
        assert time.monotonic() < end
        await asyncio.sleep(0.01)
    assert {runner.live[chat]["activity"] for chat in (first, second)} == {"checking the page", "waiting to check the page"}
    box.gate.set()
    await settle(runner)
    assert box.most == 1 and len(box.asked) == 2 and {item["folder"] for item in box.asked} == {f"{project['id']}/{first}", f"{project['id']}/{second}"}
    assert [runner.store.get_chat(chat)["status"] for chat in (first, second)] == ["done", "done"]


def test_the_largest_question_fits_in_one_command():
    """The script travels as the text of the command. One word of a command and one question to the box have a largest size."""
    project = {"page_command": "c" * page_check.MAX_COMMAND_CHARS, "page_address": "http://localhost:5173/" + "a" * 270}
    asked = PageCheck._asked(project, {"page": "é" * page_check.MAX_PAGE_CHARS, "click": ["é\"'\\" * 50] * page_probe.MAX_CLICKS,
                                       "wait": 30, "size": "2000x2000"})
    command = PageCheck.__new__(PageCheck)
    command._source = None
    text = command._command(asked)
    assert shlex.split(text)[-1] == json.dumps(asked) and len(text.encode()) < 100_000 < 131_072
    question = json.dumps({"key": "k" * 64, "folder": "p" * 80, "command": text, "seconds": page_check.MAX_SECONDS, "keys": {}})
    assert len(question.encode()) < box_server.MAX_REQUEST_BYTES * 0.75


# What the script printed is not trusted

def test_the_result_is_the_line_after_the_last_mark():
    text = (f"npm warn deprecated\n{page_probe.MARK}{{\"ok\": true, \"title\": \"A page that prints the mark itself\"}}\n"
            + printed(title="The real one") + "\n")
    assert read_result(text)["title"] == "The real one"
    with pytest.raises(ToolError, match="gave no result"):
        read_result(printed().replace(page_probe.MARK, "@@other@@"))


def test_every_part_of_the_result_is_brought_back_to_what_it_should_be():
    wrong = read_result(printed(address=["x"], served="yes", title={"a": 1}, status="404", loaded=None, clicked="Start", missed=7,
                                errors={"text": "x"}, error_count="many", outside=1, dialogs="hello", seconds="soon", picture=["x"], no_3d="yes"))
    assert wrong == {"address": "", "served": False, "title": "", "status": 0, "loaded": True, "clicked": [], "missed": "7",
                     "errors": [], "count": 0, "outside": False, "no_3d": False, "dialogs": [], "seconds": 0, "picture": ""}
    large = read_result(printed(
        address="http://localhost:5173/" + "a" * 5_000, title="t" * 5_000, status=True, clicked=[f"button {number}" for number in range(50)] + [3],
        missed="m" * 5_000, errors=[{"text": f"error {number}\nwith a  second line" + "x" * 5_000, "place": "p" * 500} for number in range(50)]
        + ["not an error", {"text": ""}], error_count=7, dialogs=["d" * 5_000] * 50, seconds=-4))
    assert len(large["address"]) == 600 and len(large["title"]) == 200 and large["status"] == 0 and len(large["missed"]) == 200
    assert len(large["clicked"]) == page_probe.MAX_CLICKS and large["clicked"][0] == "button 0"
    assert len(large["errors"]) == page_probe.MAX_ERRORS and len(large["dialogs"]) == page_probe.MAX_DIALOGS and large["seconds"] == 0
    assert large["errors"][0]["text"].startswith("error 0 with a second linexxx") and len(large["errors"][0]["text"]) == page_probe.MAX_ERROR_CHARS
    assert len(large["errors"][0]["place"]) == 120 and len(large["dialogs"][0]) == 200
    # Never fewer errors than the ones that are listed.
    assert large["count"] == page_probe.MAX_ERRORS and read_result(printed(error_count=40))["count"] == 40


def test_the_screenshot_is_a_real_picture_of_a_known_kind():
    assert read_picture(base64.b64encode(SCREEN).decode()) == ("page.png", SCREEN)
    photo = picture("JPEG")
    assert read_picture(base64.b64encode(photo).decode()) == ("page.jpg", photo)
    for data in ("", "####", base64.b64encode(b"<svg></svg>").decode(), base64.b64encode(picture("GIF")).decode(), "A" * 7_000_000):
        with pytest.raises(ToolError, match="gave no screenshot that can be used"):
            read_picture(data)


@pytest.mark.parametrize("address,served,shown", [
    ("http://127.0.0.1:34609/", True, "index.html"), ("http://127.0.0.1:34609/game/index.html?level=2", True, "game/index.html"),
    ("http://localhost:5173/", False, "http://localhost:5173/"), ("http://localhost:5173/shop?x=1", False, "http://localhost:5173/shop?x=1")])
def test_the_address_as_the_user_knows_it(address, served, shown):
    assert where({"address": address, "served": served}) == shown


def test_everything_that_the_model_hears_about_a_page():
    found = read_result(printed(
        address="http://localhost:5173/shop", served=False, title="", status=404, loaded=False, clicked=["Menu", "Shop"], missed="Buy now",
        errors=[{"text": "ReferenceError: cart is not defined", "place": "shop.js:3"}, {"text": "Failed to load resource", "place": ""}],
        error_count=14, outside=True, dialogs=["Sure?", "Really?"], seconds=31.4, no_3d=True))
    assert tell(found, False) == "\n".join([
        "[Checked the page in 31 s: http://localhost:5173/shop]",
        "The server answered 404 for this page.",
        "The page was still loading after 30 seconds.",
        'The page showed a message and waited for OK: "Sure?"',
        'The page showed a message and waited for OK: "Really?"',
        "Clicked: Menu, Shop",
        'Not clicked: "Buy now". Nothing visible has that text or fits that selector, so the clicks stopped there.',
        "Console: 14 errors, these are the first 2",
        "- ReferenceError: cart is not defined (shop.js:3)",
        "- Failed to load resource",
        "Files of other sites did not load, because the page check has no internet. Put them in the project.",
        "The browser stopped the first time and was started again without its part for 3D. So a 3D scene (WebGL) can be empty in the "
        "screenshot or give an error about WebGL in the console. That says nothing about your code.",
        "You cannot see the screenshot now. Judge by the console, and say in your answer that you did not see the page."])
    assert tell(read_result(printed(errors=[], error_count=0, clicked=[], title="")), True) == (
        f"[Checked the page in 6 s: index.html, served from your copy of the code]\nConsole: no errors\n{SEES}")


@pytest.mark.asyncio
async def test_the_page_of_odysseus_shows_only_the_first_errors_in_short(checked):
    errors = [{"text": f"Error {number}: " + "x" * 390, "place": f"game.js:{number}"} for number in range(9)]
    checked[3].answers = [printed(errors=errors, error_count=9)]
    _, messages = await run(checked, [call("check_page")], [{"delta": "Many errors."}])
    found = result_of(messages)
    shown = found["meta"]["page"]
    assert shown["count"] == 9 and [error["place"] for error in shown["errors"]] == [f"game.js:{number}" for number in range(5)]
    assert all(len(error["text"]) == 200 for error in shown["errors"])
    # The model reads them all, in full.
    assert found["content"].count("\n- Error ") == 9 and "x" * 390 in found["content"]


# The settings of the project

@pytest.mark.parametrize("command,address,kept", [
    ("", "", ("", "")), ("  ", None, ("", "")),
    (" npm run dev ", " http://localhost:5173 ", ("npm run dev", "http://localhost:5173/")),
    ("python3 -m http.server 8000", "http://127.0.0.1:8000/app/", ("python3 -m http.server 8000", "http://127.0.0.1:8000/app/")),
    ("make serve", "http://[::1]:3000/a?x=1#top", ("make serve", "http://[::1]:3000/a?x=1")),
    ("flask run", "http://localhost/", ("flask run", "http://localhost/"))])
def test_settings_that_are_right(command, address, kept):
    assert clean_settings(command, address) == kept


@pytest.mark.parametrize("command,address,told", [
    ("npm run dev", "", "Fill in the start command and the address, or leave both empty"),
    ("", "http://localhost:5173/", "Fill in the start command and the address, or leave both empty"),
    ("npm run dev\nrm -rf x", "http://localhost:5173/", "The start command must be one line of 500 characters at most"),
    ("x" * 501, "http://localhost:5173/", "The start command must be one line of 500 characters at most"),
    *[("npm run dev", address, "The address must start with http://localhost, such as http://localhost:5173/") for address in (
        "localhost:5173", "https://localhost:5173/", "http://example.com/", "http://192.168.1.10:8080/", "http://localhost.example.com/",
        "http://localhost@example.com/", "http://user:secret@localhost/", "http://localhost:0/", "http://localhost:99999/",
        "http://local host/", "http://localhost:port/", "file:///etc/passwd", "http://", "http://localhost:5173/" + "a" * 300)]])
def test_settings_that_are_wrong(command, address, told):
    with pytest.raises(ValueError) as problem:
        clean_settings(command, address)
    assert str(problem.value) == told


@pytest.fixture
def api(setup, monkeypatch):
    import routes.project_thread_routes as routes
    who = {"name": "me"}
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: True)
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=setup[0]))
    with TestClient(app) as client:
        yield client, who, f"/api/project-threads/projects/{setup[1]['id']}"


def test_the_user_saves_how_the_page_starts(api, setup):
    client, who, project = api
    store = setup[0].store
    shown = client.get(project).json()["project"]
    assert (shown["page_command"], shown["page_address"]) == ("", "")
    saved = client.put(f"{project}/page-check", json={"command": " npm run dev ", "address": "http://localhost:5173"})
    assert saved.status_code == 200 and (saved.json()["page_command"], saved.json()["page_address"]) == ("npm run dev", "http://localhost:5173/")
    kept = store.get_project(setup[1]["id"])
    assert (kept["page_command"], kept["page_address"]) == ("npm run dev", "http://localhost:5173/")
    wrong = client.put(f"{project}/page-check", json={"command": "npm run dev", "address": "https://example.com/"})
    assert wrong.status_code == 400 and wrong.json()["detail"] == "The address must start with http://localhost, such as http://localhost:5173/"
    assert client.put(f"{project}/page-check", json={"command": "x" * 501, "address": "http://localhost/"}).status_code == 422
    assert store.get_project(setup[1]["id"])["page_command"] == "npm run dev"
    who["name"] = "other"
    assert client.put(f"{project}/page-check", json={"command": "", "address": ""}).status_code == 404
    who["name"] = "me"
    emptied = client.put(f"{project}/page-check", json={})
    assert emptied.status_code == 200 and (emptied.json()["page_command"], emptied.json()["page_address"]) == ("", "")


# The whole way: a real thread, the real box and a real browser

@pytest.fixture
def box(places):
    """The box without a network, with the short folder for temporary files that the real one has."""
    short = short_folder.make("t")
    os.makedirs(f"{places}/threads", exist_ok=True)
    os.makedirs(f"{places}/run/offline", exist_ok=True)
    process = subprocess.Popen([sys.executable, "-I", box_server.__file__, f"{places}/threads", f"{places}/run/offline", "", short],
                               stdout=subprocess.PIPE, text=True, cwd="/")
    assert process.stdout.readline() == "Ready for commands\n"
    yield short
    process.kill()
    process.wait()
    process.stdout.close()
    remove_folder(short)


def put_site(repo):  # noqa: F811
    (repo / "index.html").write_text(
        "<!doctype html><title>Space game</title><style>body { margin: 0; background: #102040; color: white }</style>\n"
        "<button id=\"again\">Start again</button> <button id=\"start\">Start</button>\n<script type=\"module\" src=\"game.js\"></script>\n")
    (repo / "game.js").write_text(
        "import { colour } from './colour.js';\ndocument.querySelector('#start').addEventListener('click', () => {\n"
        "  document.title = 'Started ' + colour;\n  const player = undefined;\n  player.position.x = 1;\n});\n")
    (repo / "colour.js").write_text("export const colour = 'blue';\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a small game")


@needs_box
@needs_browser
async def test_a_real_thread_checks_a_real_page_in_the_real_box(thread, repo, box):  # noqa: F811
    runner, project, fake = thread
    put_site(repo)
    fake.script["thread"] = [[call("check_page", click=["Start"], wait=0.3)], [{"delta": "The game stops with an error after Start."}]]
    chat = runner.start_thread(project, "Look", "look at the page")
    await settle(runner)
    messages = runner.store.list_messages(chat["id"])
    found = result_of(messages)
    assert found["meta"]["ok"], found["content"]
    first, *rest = found["content"].split("\n")
    assert first.startswith("[Checked the page in ") and first.endswith(" s: index.html, served from your copy of the code]")
    assert rest == ["Title: Started blue", "Clicked: Start", "Text on the page: Start again Start", "Console: 1 error",
                    "- TypeError: Cannot read properties of undefined (reading 'position') (game.js:5)", SEES]
    assert found["meta"]["page"] == {"address": "index.html", "clicked": ["Start"], "missed": "", "count": 1, "errors": [
        {"text": "TypeError: Cannot read properties of undefined (reading 'position')", "place": "game.js:5"}]}
    kept, = runner.store.list_shown_files(project["id"])
    with open(runner.store.shown_path(kept["id"]), "rb") as file:
        seen = Image.open(file)
        seen.load()
    assert (kept["kind"], kept["name"], seen.format, seen.size) == ("seen", "page.png", "PNG", page_probe.SIZE)
    # The page is dark blue, so the browser really drew it.
    red, green, blue = seen.convert("RGB").getpixel((640, 600))
    assert blue > red and blue > 40
    url = parts_of(fake.requests[1][1])[-1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,") and runner.store.get_chat(chat["id"])["status"] == "done"
    # Nothing is left behind: not in the copy of the thread, not in its home, not in the folder for temporary files.
    copy = f"{runner.store.folder}/threads/{project['id']}/{chat['id']}"
    assert sorted(name for name in os.listdir(f"{copy}/repo") if name != ".git") == ["app.py", "colour.js", "game.js", "index.html"]
    assert os.listdir(f"{copy}/home") == [] and os.listdir(f"{box}/tmp") == []


@needs_box
@needs_browser
async def test_a_real_page_that_the_project_starts_itself(thread, repo, box):  # noqa: F811
    runner, project, fake = thread
    put_site(repo)
    with __import__("socket").socket() as place:
        place.bind(("127.0.0.1", 0))
        port = place.getsockname()[1]
    runner.store.update_project(project["id"], page_command=f"python3 -m http.server {port} --bind 127.0.0.1", page_address=f"http://localhost:{port}/")
    fake.script["thread"] = [[call("check_page", wait=0.3, size="390x844")], [call("check_page", page="nothing.html", wait=0.3)], [{"delta": "Seen."}]]
    chat = runner.start_thread(project, "Look", "look at the page")
    await settle(runner)
    first, second = (message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "check_page")
    assert first["meta"]["ok"], first["content"]
    assert first["content"].split("\n")[1:] == ["Title: Space game", "Text on the page: Start again Start", "Console: no errors", SEES]
    assert first["content"].split("\n")[0].endswith(f" s: http://localhost:{port}/]")
    assert first["meta"]["page"] == {"address": f"http://localhost:{port}/", "clicked": [], "missed": "", "count": 0, "errors": []}
    # The first page ended with its check, so the second one could start at the same address.
    assert second["meta"]["ok"], second["content"]
    assert "The server answered 404 for this page." in second["content"] and second["meta"]["page"]["address"] == f"http://localhost:{port}/nothing.html"
    sizes = []
    for kept in runner.store.list_shown_files(project["id"]):
        with open(runner.store.shown_path(kept["id"]), "rb") as file:
            sizes.append(Image.open(file).size)
    assert sorted(sizes) == [(390, 844), page_probe.SIZE]


def test_server_errors_extracts_tracebacks_and_ignores_normal_logs(tmp_path):
    log = tmp_path / "start.log"
    log.write_text('Serving HTTP on 127.0.0.1 port 8000\n127.0.0.1 - "GET / HTTP/1.1" 200 -\n127.0.0.1 - "GET /none HTTP/1.1" 404 -\n')
    assert page_probe._server_errors(str(log)) == ""

    trace = (
        "Server listening on :5000\n"
        "ok request\n"
        '127.0.0.1 - "GET /api/data HTTP/1.1" 500 -\n'
        "Traceback (most recent call last):\n"
        '  File "app.py", line 14, in get_data\n'
        "    return 1 / 0\n"
        "ZeroDivisionError: division by zero\n"
    )
    log.write_text(trace)
    extracted = page_probe._server_errors(str(log))
    assert "Traceback (most recent call last):" in extracted and "ZeroDivisionError: division by zero" in extracted

    long_trace = "Traceback (most recent call last):\n" + "".join(f'  File "f.py", line {i}\n' for i in range(80)) + "ValueError: boom\n"
    log.write_text(long_trace)
    capped = page_probe._server_errors(str(log))
    assert len(capped) <= page_probe.MAX_SERVER_ERROR_CHARS and capped.endswith("ValueError: boom")


def test_heard_records_non_document_http_errors_except_favicon():
    heard = page_probe.Heard()
    heard.new_page("http://localhost:5000/")
    heard.note({"method": "Network.requestWillBeSent", "params": {"type": "Document", "requestId": "doc1"}})
    heard.note({"method": "Network.responseReceived", "params": {
        "type": "Document", "requestId": "doc1", "response": {"status": 200, "url": "http://localhost:5000/"}}})
    heard.note({"method": "Network.responseReceived", "params": {
        "type": "Fetch", "requestId": "r1", "response": {"status": 200, "url": "http://localhost:5000/api/ok"}}})
    heard.note({"method": "Network.responseReceived", "params": {
        "type": "Image", "requestId": "r2", "response": {"status": 404, "url": "http://localhost:5000/favicon.ico"}}})
    heard.note({"method": "Network.responseReceived", "params": {
        "type": "XHR", "requestId": "r3", "response": {"status": 500, "url": "http://localhost:5000/api/items?page=1"}}})
    heard.note({"method": "Network.responseReceived", "params": {
        "type": "Script", "requestId": "r4", "response": {"status": 403, "url": "https://cdn.example.com/lib.js"}}})
    assert heard.status == 200 and heard.outside is True
    assert heard.errors == [
        {"text": "HTTP 500 for /api/items?page=1", "place": "items"},
        {"text": "HTTP 403 for cdn.example.com/lib.js", "place": "cdn.example.com/lib.js"},
    ]


def test_read_result_and_tell_handle_server_errors_page_text_and_fills():
    found = read_result(printed(
        filled=["Name", "Email"], missed_fill="Phone", page_text="Welcome   Alice\n\nScore:  10",
        server_errors="Traceback (most recent call last):\n  File \"app.py\", line 3\nRuntimeError: db down\x07",
        errors=[], error_count=0, clicked=[], title="App"))
    assert found["filled"] == ["Name", "Email"] and found["missed_fill"] == "Phone"
    assert found["page_text"] == "Welcome Alice\nScore: 10"
    assert found["server_errors"] == 'Traceback (most recent call last):\n  File "app.py", line 3\nRuntimeError: db down'
    told = tell(found, True)
    assert "Filled: Name, Email" in told
    assert 'Not filled: "Phone". Nothing visible has that placeholder, label, or selector.' in told
    assert "Text on the page:\nWelcome Alice\nScore: 10" in told
    assert 'Server output:\nTraceback (most recent call last):\n  File "app.py", line 3\nRuntimeError: db down' in told

    capped = read_result(printed(page_text="p" * 1_200, server_errors="s" * 2_000, filled=[f"f{i}" for i in range(20)]))
    assert len(capped["page_text"]) == page_probe.MAX_PAGE_TEXT_CHARS
    assert len(capped["server_errors"]) == page_probe.MAX_SERVER_ERROR_CHARS
    assert len(capped["filled"]) == page_probe.MAX_FILLS


@pytest.mark.asyncio
async def test_fill_validation_and_forwarding(checked):
    runner, project, _, box = checked
    for bad in (
        {"fill": "no_equals_here"},
        {"fill": [{"selector": "#a", "text": "x"}] * 11},
        {"fill": [{"selector": "  ", "text": "x"}]},
        {"fill": [{"selector": "#a", "text": 123}]},
        {"fill": [{"selector": "#a", "text": "x" * 501}]},
        {"fill": [42]},
    ):
        assert "fill must be a list of at most 10 items with selector and text" == await refused(checked, **bad)
    assert not box.asked

    box.answers = [printed(filled=["Name", "Email"], errors=[], error_count=0)]
    _, messages = await run(checked, [call("check_page", fill=[{"selector": "Name", "text": "Alice"}, "#email=a@b.com"])], [{"delta": "Filled."}])
    assert sent(box)[1]["fill"] == [{"selector": "Name", "text": "Alice"}, {"selector": "#email", "text": "a@b.com"}]
    found = result_of(messages)
    assert "Filled: Name, Email" in found["content"]
    assert found["meta"]["page"]["filled"] == ["Name", "Email"]


@needs_browser
def test_real_browser_fills_reads_page_text_and_reports_api_and_server_errors(tmp_path):
    with __import__("socket").socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server_script = tmp_path / "srv.py"
    server_script.write_text(
        "import http.server, sys, traceback\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        if self.path == '/api/fail':\n"
        "            try:\n"
        "                1 / 0\n"
        "            except Exception:\n"
        "                traceback.print_exc(file=sys.stderr)\n"
        "                sys.stderr.flush()\n"
        "            self.send_response(500)\n"
        "            self.end_headers()\n"
        "            self.wfile.write(b'err')\n"
        "            return\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'text/html')\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b'<!doctype html><title>Form</title><label for=\"n\">Name</label>"
        "<input id=\"n\"><input id=\"em\" placeholder=\"Email\"><button id=\"go\">Submit</button><div id=\"out\"></div>"
        "<script>document.querySelector(\"#go\").onclick = () => { "
        "document.querySelector(\"#out\").textContent = \"Hi \" + document.querySelector(\"#n\").value + \" \" + document.querySelector(\"#em\").value; "
        "fetch(\"/api/fail\"); };</script>')\n"
        "    def log_message(self, *args): pass\n"
        f"http.server.HTTPServer(('127.0.0.1', {port}), H).serve_forever()\n"
    )
    old = os.getcwd()
    os.chdir(tmp_path)
    try:
        res = page_probe.look({
            "command": f"{sys.executable} srv.py",
            "address": f"http://127.0.0.1:{port}/",
            "fill": [{"selector": "Name", "text": "Alice"}, "#em=a@b.com"],
            "click": ["Submit"],
            "wait": 0.4,
        })
    finally:
        os.chdir(old)
    assert res["ok"] is True
    assert res["filled"] == ["Name", "Email"] and res["missed_fill"] == ""
    assert res["clicked"] == ["Submit"] and res["missed"] == ""
    assert "Hi Alice a@b.com" in res["page_text"]
    assert any(err["text"] == "HTTP 500 for /api/fail" for err in res["errors"])
    assert "ZeroDivisionError: division by zero" in res["server_errors"]

