"""Projects: a command with internet stays away from the home network and from this computer."""
import ipaddress
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from src.project_threads import box_server, online_gate
from src.project_threads.box_server import is_kept_away
from src.project_threads.tools import ToolError
from tests.test_project_commands import box, needs_box, places, run  # noqa: F401
from tests.test_project_home import DOCKER, HEAD

ROOT = Path(__file__).resolve().parent.parent
# What the gate adds to the table of Docker, as the kernel shows it.
REFUSED = ("*\t0000000A\t00000000\t0201\t0\t0\t0\t000000FF\t0\t0\t0\n"
           "*\t00004064\t00000000\t0201\t0\t0\t0\t0000C0FF\t0\t0\t0\n"
           "*\t0000FEA9\t00000000\t0201\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
           "*\t000010AC\t00000000\t0201\t0\t0\t0\t0000F0FF\t0\t0\t0\n"
           "*\t0000A8C0\t00000000\t0201\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
OUT = "*\t010012AC\t00000000\t0205\t0\t0\t0\tFFFFFFFF\t0\t0\t0\n"
ON_LO = "0" * 32 + " 00 " + "0" * 32 + " 00 " + "0" * 32 + " ffffffff 00000001 00000000 00200200       lo\n"


def test_gate_refuses_the_home_networks_and_the_way_out_itself():
    todo = online_gate.missing(online_gate.read_routes(DOCKER))
    assert sorted(map(str, todo)) == ["10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12", "172.18.0.1/32", "192.168.0.0/16"]
    # The internet stays: nothing that is refused holds an address outside a home network.
    assert not any(ipaddress.IPv4Address(address) in network for network in todo for address in ("8.8.8.8", "140.82.121.4", "172.32.0.1"))
    assert online_gate.missing(online_gate.read_routes(DOCKER + REFUSED)) == {ipaddress.IPv4Network("172.18.0.1/32")}
    assert online_gate.missing(online_gate.read_routes(DOCKER + REFUSED + OUT)) == set()
    assert online_gate.missing(online_gate.read_routes(HEAD)) == set(online_gate.REFUSED)


def test_the_box_knows_if_it_is_kept_away():
    assert is_kept_away(DOCKER + REFUSED + OUT, "") and is_kept_away(DOCKER + REFUSED + OUT, ON_LO)
    assert not is_kept_away(DOCKER, "") and not is_kept_away(HEAD, "")
    # One part missing is enough to say no: a home network, the way out itself, or any IPv6 outside the box.
    assert not is_kept_away(DOCKER + REFUSED, "")
    for number in range(5):
        lines = REFUSED.splitlines(keepends=True)
        assert not is_kept_away(DOCKER + "".join(lines[:number] + lines[number + 1:]) + OUT, "")
    assert not is_kept_away(DOCKER + REFUSED + OUT, ON_LO.replace("lo", "eth0"))
    assert not is_kept_away(DOCKER + REFUSED + OUT, "fe80" + "0" * 28 + " 40 " + "0" * 32 + " 00 " + "0" * 32 + " 00000100 00000001 00000000 00000001 eth0\n")


@needs_box
async def test_without_its_gate_the_box_with_internet_runs_nothing(places):  # noqa: F811
    """This computer has no gate, so its table of ways is as open as that of a new container."""
    os.makedirs(f"{places}/threads/p1/c1/repo")
    os.makedirs(f"{places}/run/online")
    process = subprocess.Popen([sys.executable, "-I", box_server.__file__, f"{places}/threads", f"{places}/run/online", "online", "/none"],
                               stdout=subprocess.PIPE, text=True, cwd="/")
    try:
        assert process.stdout.readline() == "Ready for commands\n"
        with pytest.raises(ToolError, match="not closed off yet for a command with internet"):
            await run(places, "echo hi", box="online")
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


def test_the_box_with_internet_has_the_network_of_its_gate():
    from scripts.odysseus_update import BOXES

    with open(ROOT / "docker-compose.override.yml", encoding="utf-8") as handle:
        compose = yaml.safe_load(handle)
    services = compose["services"]
    commands, gate = services["thread-commands-online"], services["thread-online-gate"]
    assert commands["network_mode"] == "service:thread-online-gate" and "networks" not in commands
    assert commands["entrypoint"][-1] == "online" and commands["depends_on"] == ["thread-online-gate"]
    # The gate can change the network and nothing else, and no command runs in it.
    assert gate["cap_drop"] == ["ALL"] and gate["cap_add"] == ["NET_ADMIN"] and gate["read_only"] is True
    assert gate["security_opt"] == ["no-new-privileges:true"] and gate["volumes"] == ["./src/project_threads:/box:ro"]
    assert gate["entrypoint"] == ["python", "-I", "/box/online_gate.py"]
    # Nothing else is in the network of the gate, and it has no IPv6.
    assert [name for name, service in services.items() if "thread-commands" in service.get("networks", [])] == ["thread-online-gate"]
    assert compose["networks"]["thread-commands"] == {"enable_ipv6": False}
    assert BOXES.index("thread-online-gate") < BOXES.index("thread-commands-online")


def test_the_home_box_cannot_ask_the_internet_for_names():
    """Docker's own name server asks the internet from outside the container, so closing the network of the gate does not stop
    it. Only a name server where nothing answers does. Measured with Docker 29: without this line a name is found."""
    with open(ROOT / "docker-compose.override.yml", encoding="utf-8") as handle:
        services = yaml.safe_load(handle)["services"]
    assert services["thread-home-gate"]["dns"] == ["192.0.2.1"]
    assert services["thread-commands-home"]["network_mode"] == "service:thread-home-gate"
