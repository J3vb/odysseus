"""What commands of threads can reach at home, and the keys they get for it.

The addresses count for every project, because all commands that can reach something at home run in
one container. Each project has its own switch and its own keys. home_gate.py opens the addresses.
"""
from __future__ import annotations

import json
import logging
import os

from .box_server import _KEY_NAME, _environment
from .home_gate import LAPTOP, LAPTOP_NAME, NAME, read_address
from .store import Store

logger = logging.getLogger(__name__)

MAX_ADDRESSES, MAX_KEYS = 50, 20
_MIN_KEY_CHARS, _MAX_KEY_CHARS = 8, 4_000
LAPTOP_WORDS = "this laptop"
_TAKEN = frozenset(_environment("/", "/")) | {"LD_PRELOAD", "LD_LIBRARY_PATH", "BASH_ENV", "ENV", "IFS", "SHELLOPTS"}


def clean_addresses(items: list[dict]) -> list[dict]:
    """The list as the user typed it. Raises ValueError with what is wrong."""
    found: dict[str, dict] = {}
    for item in items:
        address, name = str(item.get("address", "")).strip(), str(item.get("name", "")).strip()
        if address == LAPTOP:
            found[LAPTOP] = {"address": LAPTOP, "name": ""}
            continue
        network = read_address(address)
        if name and not NAME.fullmatch(name):
            raise ValueError(f"Use only letters, digits, dots and dashes in the name: {name[:60]}")
        if name and network.prefixlen < 32:
            raise ValueError("Only one device can have a name, not a whole network")
        if name.lower() in ("localhost", LAPTOP_NAME):
            raise ValueError(f"{name} is already the name of something else")
        address = str(network.network_address) if network.prefixlen == 32 else str(network)
        found[address] = {"address": address, "name": name}
    if len(found) > MAX_ADDRESSES:
        raise ValueError(f"The list can have {MAX_ADDRESSES} addresses at most")
    return list(found.values())


class Home:
    def __init__(self, store: Store) -> None:
        self._store = store
        self._folder = os.path.join(store.folder, "run", "gate")
        os.makedirs(self._folder, mode=0o700, exist_ok=True)
        self._tell_gate()

    def _tell_gate(self) -> None:
        path = os.path.join(self._folder, "addresses.json")
        with open(f"{path}.new", "w", encoding="utf-8") as handle:
            json.dump(self._store.home_addresses(), handle)
        os.replace(handle.name, path)

    def set_addresses(self, items: list[dict]) -> None:
        self._store.set_home_addresses(clean_addresses(items))
        self._tell_gate()

    def places(self, project: dict) -> list[str]:
        """What a command of this project can reach, in words for the user. Empty when that is nothing."""
        if not project["commands_home"]:
            return []
        return [LAPTOP_WORDS if item["address"] == LAPTOP else
                f"{item['address']} ({item['name']})" if item["name"] else item["address"]
                for item in self._store.home_addresses()]

    # Keys

    def save_key(self, project_id: str, name: str, value: str) -> None:
        from src.secret_storage import encrypt
        name, value = name.strip(), value.strip()
        if not _KEY_NAME.fullmatch(name):
            raise ValueError("Use capitals, digits and _ in the name, such as UNRAID_API_KEY")
        if name in _TAKEN:
            raise ValueError(f"{name} already means something else in a command")
        if not _MIN_KEY_CHARS <= len(value) <= _MAX_KEY_CHARS or not value.isprintable():
            raise ValueError(f"A key is one line with at least {_MIN_KEY_CHARS} characters")
        names = self._store.project_keys(project_id)
        if name not in names and len(names) >= MAX_KEYS:
            raise ValueError(f"A project can have {MAX_KEYS} keys at most")
        self._store.save_project_key(project_id, name, encrypt(value))

    def read_keys(self, project_id: str) -> dict[str, str]:
        from src.secret_storage import decrypt
        keys = {name: decrypt(secret) for name, secret in self._store.project_keys(project_id).items()}
        return {name: value for name, value in keys.items() if value}

    def prompt(self, project: dict, kind: str) -> list[str]:
        """What a chat has to know about this."""
        places = [f"{LAPTOP_NAME} (the computer of the user)" if place == LAPTOP_WORDS else place for place in self.places(project)]
        if not places:
            return []
        if kind == "main":
            return [f"Commands of threads can reach these places on the home network of the user: {', '.join(places)}."]
        text = ("A command with home=true can reach these places on the home network of the user: "
                f"{', '.join(places)}. Nothing else there can be reached, and a command without home=true reaches none of them. "
                "A command with home=true mostly waits for a yes of the user. After the first one that ran, this thread has no "
                "internet any more, not for commands and not for web_search or read_page, so install and look up what you need "
                "before your first command with home=true. "
                "Try your code against these places yourself, look at what comes back and repair it, instead of asking the user "
                "to run it. Only read there, unless the task asks for a change.")
        names = list(self._store.project_keys(project["id"]))
        if names:
            text += (f" With home=true these environment variables hold keys of the user: {', '.join(names)}. Let your code read "
                     "them from the environment. Never print them or write their value in a file.")
        return [text]
