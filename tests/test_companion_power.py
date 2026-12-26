"""What Odysseus Companion tells about the screen and the power of the laptop."""

import ctypes
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import companion_models as companion
import companion_power as power


def told(value, length=4):
    setting = power.Setting()
    setting.length, setting.value = length, value
    return setting


@pytest.mark.parametrize(("value", "screen"), [(0, "off"), (1, "on"), (2, "on"), (7, None)])
def test_windows_tells_the_screen_as_a_number(value, screen):
    assert power.screen_of(power.PBT_POWERSETTINGCHANGE, told(value)) == screen


def test_other_news_of_windows_says_nothing_about_the_screen():
    assert power.screen_of(0x0004, told(0)) is None
    assert power.screen_of(power.PBT_POWERSETTINGCHANGE, told(0, length=0)) is None


def test_the_number_is_where_windows_puts_it():
    # POWERBROADCAST_SETTING: a GUID of 16 bytes, the length, and then the data.
    assert (ctypes.sizeof(power.Guid), power.Setting.length.offset, power.Setting.value.offset) == (16, 16, 20)
    first, second, third, rest = power.DISPLAY_STATE
    guid = power.Guid(first, second, third, (ctypes.c_ubyte * 8)(*rest))
    assert bytes(guid).hex() == "5695e66f4a70a0478f24c28d936fda47"


def test_the_last_thing_windows_told_is_what_the_screen_is():
    laptop = power.Power(power=lambda: "mains")
    assert laptop.state() == {"screen": None, "power": "mains"}
    for value, screen in ((1, "on"), (0, "off"), (9, "off"), (2, "on")):
        setting = told(value)
        assert laptop._changed(None, power.PBT_POWERSETTINGCHANGE, ctypes.addressof(setting)) == 0
        assert laptop.state()["screen"] == screen
    assert laptop._changed(None, power.PBT_POWERSETTINGCHANGE, None) == 0
    assert laptop.state()["screen"] == "on"


def test_outside_windows_nothing_is_known_and_nothing_breaks():
    laptop = power.Power()
    laptop.watch()
    assert laptop.state() == {"screen": None, "power": None}


def test_odysseus_hears_the_screen_and_the_power_with_the_models(tmp_path):
    class Laptop:
        def state(self):
            return {"screen": "off", "power": "battery"}

    class Server:
        def pid(self):
            return None

        def build(self):
            return None

    folder = tmp_path / "own"
    folder.mkdir()
    models = companion.Models(tmp_path / "data", folder, tmp_path / "hermes", Server(), lambda: 0, lambda: 0, Laptop())
    state = models.state()
    assert (state["screen"], state["power"], state["port"]) == ("off", "battery", 18460)
