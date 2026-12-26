"""Projects: what commands of threads can reach at home, and the keys for it."""
import json
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from src.project_threads import home_gate
from src.project_threads.box_server import has_way_out
from src.project_threads.home import clean_addresses
from src.project_threads.home_gate import Gate, read_routes
from src.project_threads.commands import MODE_NUMBERS
from tests.test_project_commands import box, client, needs_box, places, results, run, thread  # noqa: F401
from tests.test_project_threads import call, repo, settle  # noqa: F401

HEAD = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
# What Docker makes: a way out by 172.18.0.1, and its own network 172.18.0.0/16.
DOCKER = (HEAD + "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
          "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
CLOSED = HEAD + "eth0\tD700A8C0\t010012AC\t0007\t0\t0\t0\tFFFFFFFF\t0\t0\t0\n"
HOSTS = "127.0.0.1\tlocalhost\n192.168.65.254\thost.docker.internal\n172.18.0.2\tbox\n"


# Addresses

def test_addresses_are_checked():
    assert clean_addresses([{"address": " 192.168.0.215 ", "name": "tower.local"}, {"address": "192.168.1.0/24"},
                            {"address": "laptop", "name": "x"}, {"address": "192.168.0.215/32", "name": "tower"}]) == [
        {"address": "192.168.0.215", "name": "tower"}, {"address": "192.168.1.0/24", "name": ""}, {"address": "laptop", "name": ""}]
    for address, name in (("8.8.8.8", ""), ("0.0.0.0/0", ""), ("10.0.0.0/8", ""), ("192.168.0.215/24", ""), ("tower", ""),
                          ("127.0.0.1", ""), ("169.254.169.254", ""), ("::1", ""), ("", ""), ("192.168.0.2", "a b"),
                          ("192.168.0.2", "x\n1.2.3.4 y"), ("192.168.0.0/24", "tower"), ("192.168.0.2", "host.docker.internal")):
        with pytest.raises(ValueError):
            clean_addresses([{"address": address, "name": name}])


def test_gate_opens_only_what_was_chosen():
    gate = Gate(read_routes(DOCKER), HOSTS)
    assert (gate.via, gate.device, gate.laptop) == ("172.18.0.1", "eth0", "192.168.65.254")
    routes, names = gate.wanted([
        {"address": "192.168.0.215", "name": "tower.local"}, {"address": "laptop"}, {"address": "8.8.8.8"}, {"address": "0.0.0.0/0"},
        {"address": "172.18.0.1"}, {"address": "192.168.0.9", "name": "x\n1.2.3.4 y"}, {}])
    assert sorted(str(network) for network, _, _ in routes) == ["192.168.0.215/32", "192.168.0.9/32", "192.168.65.254/32"]
    assert {via for _, via, _ in routes} == {"172.18.0.1"}
    assert names == "192.168.0.215\ttower.local\t# from Odysseus\n"
    assert gate.wanted([]) == (set(), "")


def test_broken_list_opens_nothing(tmp_path):
    for text in ("", "{", "{}", '["laptop"]', "null"):
        (tmp_path / "a.json").write_text(text)
        assert home_gate.read_choice(str(tmp_path / "a.json")) == []
    assert home_gate.read_choice(str(tmp_path / "none.json")) == []


def test_nothing_runs_while_there_is_a_way_out():
    refused = "0" * 32 + " 00 " + "0" * 32 + " 00 " + "0" * 32 + " ffffffff 00000001 00000000 00200200       lo\n"
    assert has_way_out(DOCKER, "") and has_way_out(CLOSED, refused.replace("lo", "eth0"))
    assert not has_way_out(CLOSED, refused) and not has_way_out(HEAD, "")


# Keys and threads

@needs_box
async def test_command_gets_the_keys(box, places):  # noqa: F811
    from tests.test_project_commands import copy
    copy(places, "c1")
    assert await run(places, "echo $UNRAID_API_KEY $HOME", keys={"UNRAID_API_KEY": "k' $(id)", "HOME": "/x"}) == (
        0, "", f"k' $(id) {places}/threads/p1/c1/home")
    code, _, text = await run(places, "env", keys={"A_KEY": "value-1"})
    assert text.count("value-1") == 1 and "BOX_KEYS" not in text
    assert "value-1" not in (await run(places, "env"))[2]
    from src.project_threads.tools import ToolError
    with pytest.raises(ToolError, match="keys are not valid"):
        await run(places, "id", keys={"bad name": "x"})


@needs_box
async def test_thread_reaches_home_with_a_key(thread, box, places):  # noqa: F811
    runner, project, fake = thread
    box("home")
    home, key = runner.commands.home, "abcdef0123456789"
    home.set_addresses([{"address": "192.168.0.215", "name": "tower"}, {"address": "laptop"}])
    assert json.load(open(f"{places}/run/gate/addresses.json"))[0]["address"] == "192.168.0.215"
    home.save_key(project["id"], "UNRAID_API_KEY", key)
    assert key not in str(runner.store.project_keys(project["id"])) and key in runner.known_secrets()

    # Switched off: no key, and nothing about it in the prompt.
    runner.store.update_project(project["id"], commands_ask=MODE_NUMBERS["full"])
    ask = [call("run_command", command="echo key=$UNRAID_API_KEY")]
    at_home = [call("run_command", command="echo key=$UNRAID_API_KEY", home=True)]
    fake.script["thread"] = [ask, at_home, [{"delta": "Done"}], ask, at_home, [{"delta": "Done"}]]
    first = runner.start_thread(project, "Off", "do it")
    await settle(runner)
    answers = results(runner, first)
    assert answers[0].endswith("\nkey=") and "did not open the home network" in answers[1]
    assert "192.168.0.215" not in fake.requests[0][1][0]["content"]

    # Switched on: only a command that asks for it gets the key.
    runner.store.update_project(project["id"], commands_home=1)
    second = runner.start_thread(project, "On", "do it")
    await settle(runner)
    answers = results(runner, second)
    assert answers[0].endswith("\nkey=") and answers[1].endswith("\nkey=[UNRAID_API_KEY]")
    prompt = fake.requests[-1][1][0]["content"]
    assert "192.168.0.215 (tower), host.docker.internal" in prompt and "UNRAID_API_KEY" in prompt and key not in prompt


@needs_box
async def test_question_says_what_can_be_reached(thread, box):  # noqa: F811
    runner, project, fake = thread
    runner.commands.home.set_addresses([{"address": "192.168.0.215"}, {"address": "laptop"}])
    runner.commands.home.save_key(project["id"], "SOME_KEY", "abcdef0123456789")
    runner.store.update_project(project["id"], commands_home=1)
    fake.script["thread"] = [[call("run_command", command="touch a.txt", home=True)],
                             [call("run_command", command="env", internet=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Ask", "do it")
    await settle(runner)
    asked = runner.commands.asked(runner.store.get_chat(chat["id"]))
    assert asked["home"] == ["192.168.0.215", "this laptop"] and asked["keys"] == ["SOME_KEY"] and asked["access"]
    runner.commands.answer(project, chat["id"], asked["id"], "no")
    await settle(runner)
    asked = runner.commands.asked(runner.store.get_chat(chat["id"]))
    assert asked["internet"] and asked["home"] == []
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    assert "SOME_KEY" not in results(runner, chat)[-1]


@needs_box
async def test_main_chat_gives_it_to_a_thread(thread):  # noqa: F811
    runner, project, fake = thread
    fake.script["main"] = [[{"delta": "Fine"}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "Test my script")
    await settle(runner)
    _, messages, names = fake.requests[0]
    assert "but a thread can" in messages[0]["content"] and "run_command" not in names


def test_home_api(client):  # noqa: F811
    api, _, project = client
    assert api.patch(f"{project}/commands", json={"home": True}).json()["commands"]["home"] is True
    good = api.put(f"{project}/home", json={"addresses": [{"address": "192.168.0.215", "name": "tower"}]})
    assert good.json()["commands"]["addresses"] == [{"address": "192.168.0.215", "name": "tower"}]
    assert api.put(f"{project}/home", json={"addresses": [{"address": "8.8.8.8"}]}).status_code == 400
    assert api.get(project).json()["project"]["commands"]["addresses"] == good.json()["commands"]["addresses"]
    answer = api.post(f"{project}/keys", json={"name": "UNRAID_API_KEY", "value": "abcdef0123456789"})
    assert answer.json()["commands"]["keys"] == ["UNRAID_API_KEY"] and "abcdef" not in answer.text
    for name, value in (("PATH", "abcdef0123"), ("a b", "abcdef0123"), ("X_KEY", "short"), ("X_KEY", "abcdef\n0123")):
        assert api.post(f"{project}/keys", json={"name": name, "value": value}).status_code == 400
    assert api.delete(f"{project}/keys/UNRAID_API_KEY").json()["commands"]["keys"] == []
