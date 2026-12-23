"""Decides which addresses at home the commands of threads can reach.

The container with those commands has the network of this one, see docker-compose.override.yml. This
program takes away the way out and leaves only a way to the addresses that the user chose. There is
no way to the internet, not to the other devices at home, and names on the internet are not found.
Only this container has the right to change that, the commands do not.

It uses only the standard library and is never imported by the rest of Odysseus, except by tests.

    python -I home_gate.py <file with the addresses>
"""
from __future__ import annotations

import ctypes
import fcntl
import ipaddress
import json
import re
import socket
import struct
import sys
import time

LAPTOP, LAPTOP_NAME = "laptop", "host.docker.internal"
HOSTS, ROUTES = "/etc/hosts", "/proc/net/route"
NAME = re.compile(r"(?=.{1,200}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*")
# The addresses of a home network, and those of Tailscale.
PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")))
WIDEST = 16
_ADD, _REMOVE = 0x890B, 0x890C
_UP, _VIA = 1, 2
_MARK = "# from Odysseus"
_DIRECT = "0.0.0.0"
_ANY = ipaddress.IPv4Network("0.0.0.0/0")

Route = tuple[ipaddress.IPv4Network, str, str]


def read_address(text: str) -> ipaddress.IPv4Network:
    """One device or a part of a home network. Raises ValueError with what is wrong."""
    try:
        network = ipaddress.IPv4Network(text.strip())
    except ValueError as exc:
        raise ValueError(f"This is not an address such as 192.168.1.10: {text.strip()[:60]}") from exc
    if not any(network.subnet_of(own) for own in PRIVATE):
        raise ValueError(f"{network.network_address} is not an address of a home network")
    if network.prefixlen < WIDEST:
        raise ValueError(f"{network} is too wide, use /{WIDEST} or a smaller part")
    return network


def read_routes(text: str) -> list[Route]:
    found = []
    for line in text.splitlines()[1:]:
        device, target, via, _, _, _, _, mask = line.split()[:8]
        target, via, mask = (socket.inet_ntoa(struct.pack("=L", int(value, 16))) for value in (target, via, mask))
        found.append((ipaddress.IPv4Network(f"{target}/{mask}"), via, device))
    return found


def _routes() -> list[Route]:
    with open(ROUTES, encoding="ascii") as handle:
        return read_routes(handle.read())


def _change(request: int, route: Route) -> None:
    def address(value) -> bytes:
        return struct.pack("=HH4s8x", socket.AF_INET, 0, socket.inet_aton(str(value)))

    network, via, device = route
    name = ctypes.create_string_buffer(device.encode())
    entry = struct.pack(
        "@L16s16s16sHhLPhPLLH", 0, address(network.network_address), address(via), address(network.netmask),
        _UP | (_VIA if via != _DIRECT else 0), 0, 0, 0, 0, ctypes.addressof(name), 0, 0, 0)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        fcntl.ioctl(sock, request, entry.ljust(120, b"\0"))


class Gate:
    def __init__(self, routes: list[Route], hosts: str) -> None:
        """Called before anything is closed, so the ways that Docker made are all there."""
        _, self.via, self.device = next(route for route in routes if route[0] == _ANY)
        self.own = [route for route in routes if route[1] == _DIRECT and route[0] != _ANY]
        self.hosts = hosts
        self.laptop = next((line.split()[0] for line in hosts.splitlines()
                            if LAPTOP_NAME in line.split()[1:] and ":" not in line.split()[0]), "")

    def wanted(self, chosen: list[dict]) -> tuple[set[Route], str]:
        """The ways that should be open, and the names of the devices. Leaves out what is not right."""
        routes, names = set(), ""
        for item in chosen:
            address, name = str(item.get("address", "")), str(item.get("name", ""))
            try:
                network = ipaddress.IPv4Network(self.laptop) if address == LAPTOP else read_address(address)
            except ValueError:
                continue
            # Docker's own network has other programs of this computer in it.
            if any(network.overlaps(own[0]) for own in self.own):
                continue
            routes.add((network, self.via, self.device))
            if name and address != LAPTOP and network.prefixlen == 32 and NAME.fullmatch(name):
                names += f"{network.network_address}\t{name}\t{_MARK}\n"
        return routes, names

    def apply(self, chosen: list[dict]) -> None:
        wanted, names = self.wanted(chosen)
        now = set(_routes())
        missing = wanted - now
        # A new way can only be made while the way to Docker's own network is there.
        for route in self.own if missing else ():
            if route not in now:
                _change(_ADD, route)
        for route in missing:
            _change(_ADD, route)
        for route in _routes():
            if route not in wanted:
                _change(_REMOVE, route)
        with open(HOSTS, "r+", encoding="utf-8") as handle:
            if handle.read() != self.hosts + names:
                # Written in place, because the other container has this same file.
                handle.seek(0)
                handle.write(self.hosts + names)
                handle.truncate()


def read_choice(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            chosen = json.load(handle)
    except (OSError, ValueError):
        return []
    return [item for item in chosen if isinstance(item, dict)] if isinstance(chosen, list) else []


def main(path: str) -> None:
    with open(HOSTS, encoding="utf-8") as handle:
        hosts = "".join(line for line in handle if _MARK not in line)
    gate = Gate(_routes(), hosts)
    shown = None
    while True:
        chosen = read_choice(path)
        try:
            gate.apply(chosen)
            if chosen != shown:
                shown = chosen
                print(f"Open: {', '.join(str(route[0]) for route in sorted(gate.wanted(chosen)[0])) or 'nothing'}", flush=True)
        except OSError as exc:
            print(f"Could not change the network: {exc}", flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main(sys.argv[1])
