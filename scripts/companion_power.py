"""Odysseus Companion: is the screen of the laptop on, and is it on mains power?

With the screen off or on battery Windows slows the GPU down. A speed test in Odysseus
does not count then, so the test asks this. Windows tells the screen every time it changes.
"""

import ctypes
import sys

from companion_projects import PowerStatus

# GUID_CONSOLE_DISPLAY_STATE of Windows.
DISPLAY_STATE = (0x6FE69556, 0x704A, 0x47A0, (0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47))
DEVICE_NOTIFY_CALLBACK = 2
PBT_POWERSETTINGCHANGE = 0x8013
# 2 is dimmed, and then the screen is still on.
SCREENS = {0: "off", 1: "on", 2: "on"}
POWERS = {0: "battery", 1: "mains"}


class Guid(ctypes.Structure):
    _fields_ = [
        ("first", ctypes.c_uint32),
        ("second", ctypes.c_uint16),
        ("third", ctypes.c_uint16),
        ("rest", ctypes.c_ubyte * 8),
    ]


class Setting(ctypes.Structure):
    """POWERBROADCAST_SETTING of Windows, with room for the one number the screen gives."""

    _fields_ = [("setting", Guid), ("length", ctypes.c_uint32), ("value", ctypes.c_uint32)]


Callback = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
)


class Subscription(ctypes.Structure):
    """DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS of Windows."""

    _fields_ = [("callback", Callback), ("context", ctypes.c_void_p)]


def screen_of(kind, told):
    """Read what Windows tells about the screen, or None when it tells something else."""
    if kind != PBT_POWERSETTINGCHANGE or told.length < ctypes.sizeof(ctypes.c_uint32):
        return None
    return SCREENS.get(told.value)


def power_now():
    """Return "mains" or "battery", or None when Windows does not know."""
    if sys.platform != "win32":
        return None
    status = PowerStatus()
    try:
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
    except (OSError, AttributeError):
        return None
    return POWERS.get(status.ac_line)


class Power:
    def __init__(self, power=power_now):
        self._power = power
        self._screen = None
        # Windows calls these for as long as the program runs, so they have to stay.
        self._kept = None

    def _changed(self, context, kind, setting):
        try:
            screen = screen_of(kind, ctypes.cast(setting, ctypes.POINTER(Setting)).contents) if setting else None
        except (ValueError, OSError):
            screen = None
        if screen:
            self._screen = screen
        return 0

    def watch(self):
        """Ask Windows for every change of the screen. It tells how the screen is now right away."""
        if sys.platform != "win32" or self._kept:
            return
        try:
            register = ctypes.WinDLL("powrprof.dll").PowerSettingRegisterNotification
            register.argtypes = [ctypes.POINTER(Guid), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            register.restype = ctypes.c_uint32
            first, second, third, rest = DISPLAY_STATE
            guid = Guid(first, second, third, (ctypes.c_ubyte * 8)(*rest))
            callback = Callback(self._changed)
            subscription = Subscription(callback, None)
            handle = ctypes.c_void_p()
            self._kept = (callback, subscription, handle)
            if register(ctypes.byref(guid), DEVICE_NOTIFY_CALLBACK, ctypes.byref(subscription), ctypes.byref(handle)):
                self._kept = None
        except (OSError, AttributeError):
            # Odysseus then leaves the screen out of what it says about a test.
            self._kept = None

    def state(self):
        return {"screen": self._screen, "power": self._power()}
