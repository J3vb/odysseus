"""Projects: a key of the user is also found in another form, before text of a thread goes somewhere else."""
import base64
import json
import sys
import urllib.parse

import pytest

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from src.project_threads import models
from src.project_threads.commands import MODE_NUMBERS
from src.project_threads.store import find_secret, forms_of, hide_keys
from tests.test_project_commands import box, needs_box, places, results, thread  # noqa: F401
from tests.test_project_home_yes import KEY, at_home
from tests.test_project_messages import Pair, pair  # noqa: F401
from tests.test_project_threads import call, repo, settle, setup  # noqa: F401

SIGNS = "p?ss/w+rd >é~~1"


def b64(text, encode=base64.b64encode):
    return encode(text.encode()).decode()


@pytest.mark.parametrize("key", [KEY, SIGNS, "eightchr"])
def test_a_key_is_found_in_its_common_forms(key):
    every = "".join(f"%{byte:02X}" for byte in key.encode())
    texts = [key, key[::-1], key.encode().hex(), key.encode().hex().upper(), urllib.parse.quote(key, safe=""), every, every.lower()]
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        texts += [b64(before + key + after, encode) for before in ("", "k", "k=", "key", "key=") for after in ("", "\n", " and more")]
    for text in texts:
        assert find_secret(f"data = '{text}'", (key,)), text
        hidden = hide_keys(f"data = '{text}'", (key,))
        assert "***" in hidden and not find_secret(hidden, (key,))


def test_normal_code_gives_no_alarm():
    known = (KEY, SIGNS, "eightchr", "", "12345")
    for path in ("src/project_threads/store.py", "src/project_threads/runner.py", "static/js/projects.js", "docker-compose.override.yml"):
        with open(path, encoding="utf-8") as handle:
            assert not any(form in text for text in [handle.read()] for key in known for form in forms_of(key)), path
    # Too short for another form: such a piece is also in normal text.
    assert forms_of("12345") == () and forms_of("sevench") == ("sevench",)


@needs_box
async def test_output_hides_a_key_in_another_form(thread, box, places, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    runner, project, fake = thread
    at_home(runner, project, box, "full")
    command = 'echo "a $UNRAID_API_KEY"; printf %s "$UNRAID_API_KEY" | base64; printf %s "$UNRAID_API_KEY" | rev'
    fake.script["thread"] = [[call("run_command", command=command, home=True)], [{"delta": f"The key is {b64(KEY)}"}]]
    chat = runner.start_thread(project, "Forms", "do it")
    await settle(runner)
    output = results(runner, chat)[0]
    assert output.count("[UNRAID_API_KEY]") == 3 and not find_secret(output, (KEY,))
    # The main chat has internet, so it does not read the key in the report either.
    report = next(message for message in runner.store.list_messages(runner.store.main_chat(project["id"])["id"]) if message["role"] == "report")
    assert "The key is ***" in report["content"] and not find_secret(runner.store.get_chat(chat["id"])["summary"], (KEY,))
    for tool, arguments in (("read_thread", {"thread_id": chat["id"]}), ("list_threads", {})):
        shown = await runner._main_tool(project, tool, arguments)
        assert not find_secret(str(shown), (KEY,)), tool


@pytest.mark.parametrize("text", [KEY, KEY[::-1], b64(f"key={KEY}")])
async def test_a_message_with_a_key_does_not_leave_the_project(pair, text):  # noqa: F811
    pair.runner.commands.home.save_key(pair.home["id"], "UNRAID_API_KEY", KEY)
    pair.script["Space game"] = [[call("message_project", project="home server", message=f"Use {text} please")], [{"delta": "Fine."}]]
    await pair.say(pair.game, "Tell Home server")
    result = next(message for message in pair.messages(pair.game) if message["role"] == "tool")
    assert "so it was not sent" in result["content"]
    assert pair.main(pair.game)["status"] != "waiting" and not pair.messages(pair.home)
