"""Projects: a yes of the user counts for one command, the one that was shown."""
import json
import os
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from tests.test_project_commands import box, needs_box, places, results, thread  # noqa: F401
from tests.test_project_threads import call, repo, settle  # noqa: F401


def no_id(name, **arguments):
    return {"type": "tool_calls", "calls": [{"id": "", "name": name, "arguments": json.dumps(arguments)}]}


def same_id(name, **arguments):
    return {"type": "tool_calls", "calls": [{"id": "call_0", "name": name, "arguments": json.dumps(arguments)}]}


@needs_box
@pytest.mark.parametrize("make", [no_id, same_id, call], ids=["no ids", "the same id in every answer", "own ids"])
async def test_a_yes_does_not_count_for_a_later_command(thread, box, places, make):  # noqa: F811
    runner, project, fake = thread
    fake.script["thread"] = [
        [make("read_file", path="app.py")],
        [make("run_command", command="touch first.txt")],
        [make("run_command", command="touch second.txt", internet=True)],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Twice", "do it")
    await settle(runner)
    asked = runner.commands.asked(runner.store.get_chat(chat["id"]))
    assert asked["command"] == "touch first.txt"
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    state = runner.store.get_chat(chat["id"])
    asked = runner.commands.asked(state)
    assert state["status"] == "waiting" and asked["command"] == "touch second.txt" and not asked.get("answer")
    clone = runner.clone_path(chat)
    assert os.path.exists(f"{clone}/first.txt") and not os.path.exists(f"{clone}/second.txt")


@needs_box
async def test_every_call_in_a_chat_has_its_own_id(thread, box, places):  # noqa: F811
    runner, project, fake = thread
    two = {"type": "tool_calls", "calls": [made["calls"][0] for made in (same_id("read_file", path="app.py"), same_id("list_files"))]}
    fake.script["thread"] = [[two], [no_id("read_file", path="app.py")], [same_id("read_file", path="app.py")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Ids", "do it")
    await settle(runner)
    messages = runner.store.list_messages(chat["id"])
    ids = [item["id"] for message in messages for item in message["meta"].get("tool_calls", [])]
    assert len(ids) == 4 and len(set(ids)) == 4 and all(ids)
    assert [message["meta"]["call_id"] for message in messages if message["role"] == "tool"] == ids


@needs_box
async def test_a_yes_to_something_else_is_no_yes_to_a_command(thread, box, places):  # noqa: F811
    runner, project, fake = thread
    fake.script["thread"] = [[call("run_command", command="touch first.txt")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Other", "do it")
    await settle(runner)
    asked = runner.commands.asked(runner.store.get_chat(chat["id"]))
    # The same call id, but the user saw and allowed another command, or a question of another kind.
    for other in ({**asked, "command": "echo fine", "answer": "once"}, {**asked, "internet": True, "box": "online", "answer": "once"},
                  {**asked, "kind": "setting", "answer": "yes"}):
        runner.store.update_chat(chat["id"], asked=json.dumps(other))
        with pytest.raises(Exception) as caught:
            await runner.commands.call(project, runner.store.get_chat(chat["id"]),
                                       {"id": asked["call_id"]}, {"command": "touch first.txt"})
        assert caught.type.__name__ == "WaitForUser"
