"""Keeps the commands with internet away from the home network and from this computer.

The container with those commands has the network of this one, see docker-compose.override.yml. A command
with internet may fetch packages. It may not reach the devices at home, the other programs of this computer
or Docker's other networks: for that the user opens the home network of a project, see home_gate.py. This
program refuses the addresses of a home network in the table of ways, and the address of the way out itself.
The internet stays open. Only this container has the right to change that, the commands do not.

It uses only the standard library and is never imported by the rest of Odysseus, except by tests.

    python -I online_gate.py
"""
from __future__ import annotations

import fcntl
import ipaddress
import socket
import struct
import time

ROUTES = "/proc/net/route"
# The addresses of a home network, those of Tailscale, and those that a device gives itself.
REFUSED = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")))
_ADD = 0x890B
_UP, _REFUSES = 0x0001, 0x0200
_ANY = ipaddress.IPv4Network("0.0.0.0/0")

Route = tuple[ipaddress.IPv4Network, str, bool]


def read_routes(text: str) -> list[Route]:
    """Every way in the table: where to, through which address, and if it refuses."""
    found = []
    for line in text.splitlines()[1:]:
        _, target, via, flags, _, _, _, mask = line.split()[:8]
        target, via, mask = (socket.inet_ntoa(struct.pack("=L", int(value, 16))) for value in (target, via, mask))
        found.append((ipaddress.IPv4Network(f"{target}/{mask}"), via, bool(int(flags, 16) & _REFUSES)))
    return found


def missing(routes: list[Route]) -> set[ipaddress.IPv4Network]:
    """What still has to be refused: the home networks, and the computer that is the way out."""
    out = {ipaddress.IPv4Network(via) for network, via, refuses in routes if network == _ANY and not refuses}
    return {*REFUSED, *out} - {network for network, _, refuses in routes if refuses}


def _refuse(network: ipaddress.IPv4Network) -> None:
    def address(value) -> bytes:
        return struct.pack("=HH4s8x", socket.AF_INET, 0, socket.inet_aton(str(value)))

    entry = struct.pack("@L16s16s16sHhLPhPLLH", 0, address(network.network_address), address("0.0.0.0"), address(network.netmask),
                        _UP | _REFUSES, 0, 0, 0, 0, 0, 0, 0, 0)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        fcntl.ioctl(sock, _ADD, entry.ljust(120, b"\0"))


def main() -> None:
    said = ""
    while True:
        try:
            with open(ROUTES, encoding="ascii") as handle:
                todo = sorted(missing(read_routes(handle.read())))
            for network in todo:
                _refuse(network)
            now = f"Refused: {', '.join(map(str, todo))}" if todo else said
        except (OSError, ValueError) as exc:
            now = f"Could not change the network: {exc}"
        if now != said:
            said = now
            print(now, flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()
