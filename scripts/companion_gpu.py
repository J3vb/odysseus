"""See which programs use the graphics memory of the laptop. Only for Windows.

nvidia-smi knows how much memory is in use, but on Windows not by which program.
Windows itself does count that, in the same counters Task Manager shows.
"""

import ctypes
import re

COUNTER = r"\GPU Process Memory(*)\Dedicated Usage"
PDH_FMT_LARGE = 0x400
PDH_MORE_DATA = 0x800007D2
PROCESS = re.compile(r"pid_(\d+)_")
SMALL_BYTES = 100 * 1000**2
# What Windows itself needs to draw the screen.
WINDOWS = ("dwm", "explorer", "csrss", "shellhost", "searchhost", "startmenuexperiencehost")


class CounterValue(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("bytes", ctypes.c_int64)]


class CounterItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", CounterValue)]


def read_processes():
    """Return the graphics memory of each process number, or None when Windows does not say."""
    pdh = ctypes.WinDLL("pdh")
    for name in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW"):
        getattr(pdh, name).restype = ctypes.c_uint32
    query, counter = ctypes.c_void_p(), ctypes.c_void_p()
    if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
        return None
    try:
        if pdh.PdhAddEnglishCounterW(query, COUNTER, None, ctypes.byref(counter)):
            return None
        if pdh.PdhCollectQueryData(query):
            return None
        length, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ask = (counter, PDH_FMT_LARGE, ctypes.byref(length), ctypes.byref(count))
        if pdh.PdhGetFormattedCounterArrayW(*ask, None) != PDH_MORE_DATA:
            return None
        room = ctypes.create_string_buffer(length.value)
        if pdh.PdhGetFormattedCounterArrayW(*ask, room):
            return None
        items = ctypes.cast(room, ctypes.POINTER(CounterItem))
        return add_up((items[index].name, items[index].value.bytes) for index in range(count.value))
    finally:
        pdh.PdhCloseQuery(query)


def add_up(items):
    """A process has one line for each graphics chip."""
    found = {}
    for name, size in items:
        if match := PROCESS.match(name or ""):
            pid = int(match[1])
            found[pid] = found.get(pid, 0) + max(0, size)
    return found


def split(processes, program_of, ours, hermes):
    """Divide the memory over our own models, Hermes and the names of other programs."""
    result = {"ours": 0, "hermes": 0}
    others = {}
    for pid, size in processes.items():
        path = program_of(pid)
        if path and path.is_relative_to(ours):
            result["ours"] += size
        elif path and path.is_relative_to(hermes):
            result["hermes"] += size
        else:
            # Windows does not tell which program its own protected processes are.
            name = "Windows" if not path or path.stem.lower() in WINDOWS else path.stem
            others[name] = others.get(name, 0) + size
    biggest = sorted(others.items(), key=lambda item: -item[1])
    result["others"] = [{"name": name, "bytes": size} for name, size in biggest[:3] if size >= SMALL_BYTES]
    return result
