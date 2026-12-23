"""Names with a value that the user fills in under Settings, Integrations, Parameters.

Use this for an address or a key that code of Odysseus needs. The user then never has to change
Docker or a file:

    from src.parameters import get_parameter
    url = get_parameter("UNRAID_URL")
"""

import json
import os
import re
import threading

from core.atomic_io import atomic_write_json
from core.platform_compat import safe_chmod
from src.constants import DATA_DIR
from src.secret_storage import decrypt, encrypt

PARAMETERS_FILE = os.path.join(DATA_DIR, "parameters.json")
MAX_PARAMETERS, MAX_CHARACTERS = 100, 4000
_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_SECRET = re.compile(r"KEY|TOKEN|SECRET|PASS|PWD|CREDENTIAL|AUTH")
_lock = threading.Lock()


def _read() -> dict[str, str]:
    """The names with their encrypted value."""
    try:
        with open(PARAMETERS_FILE, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return {}


def _write(parameters: dict[str, str]) -> None:
    atomic_write_json(PARAMETERS_FILE, parameters, indent=2)
    safe_chmod(PARAMETERS_FILE, 0o600)


def get_parameter(name: str, default: str = "") -> str:
    return decrypt(_read().get(name, "")) or default


def list_parameters() -> list[dict]:
    """What the screen shows. A value with a name such as API_KEY or PASSWORD stays hidden."""
    return [{"name": name, "value": None if _SECRET.search(name) else decrypt(value)}
            for name, value in sorted(_read().items())]


def save_parameter(name: str, value: str) -> None:
    """Add a parameter or replace its value. Raises ValueError with what is wrong."""
    name, value = name.strip().upper(), value.strip()
    if not _NAME.fullmatch(name):
        raise ValueError("Use letters, digits and _ in the name, such as UNRAID_URL")
    if not value or len(value) > MAX_CHARACTERS or not value.isprintable():
        raise ValueError(f"A value is one line of at most {MAX_CHARACTERS} characters")
    with _lock:
        parameters = _read()
        if name not in parameters and len(parameters) >= MAX_PARAMETERS:
            raise ValueError(f"There can be {MAX_PARAMETERS} parameters at most")
        _write({**parameters, name: encrypt(value)})


def delete_parameter(name: str) -> None:
    with _lock:
        _write({other: value for other, value in _read().items() if other != name})
