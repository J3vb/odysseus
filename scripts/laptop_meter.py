#!/usr/bin/env python3
"""Write CPU, RAM and GPU use of this Windows PC to a file Odysseus can read.

Odysseus runs in Docker and only sees the memory of WSL, not that of Windows or
the GPU. This helper runs on Windows itself and needs nothing but Python and
nvidia-smi. It also shows an icon next to the Windows clock. Start it with
scripts/install-laptop-meter.ps1. While the icon shows, it also looks for updates of
Odysseus (companion_updates.py), runs the local models (companion_models.py) and voice
(companion_voice.py), shows notifications about threads and keeps the laptop awake while
they work (companion_projects.py).
"""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

INTERVAL_SECONDS = 3
HISTORY_POINTS = 100
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "data" / "laptop-meter.json"
GPU_QUERY = [
    "nvidia-smi",
    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
    "--format=csv,noheader,nounits",
]
CREATE_NO_WINDOW = 0x08000000


class FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    def ticks(self):
        return (self.high << 32) | self.low


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("load", ctypes.c_uint32),
        ("total_physical", ctypes.c_uint64),
        ("available_physical", ctypes.c_uint64),
        ("total_page_file", ctypes.c_uint64),
        ("available_page_file", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64),
        ("available_virtual", ctypes.c_uint64),
        ("available_extended", ctypes.c_uint64),
    ]


def read_cpu_times():
    idle, kernel, user = FileTime(), FileTime(), FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        raise OSError("GetSystemTimes failed")
    # Windows counts idle time as part of kernel time.
    return idle.ticks(), kernel.ticks() + user.ticks()


def cpu_percent(before, after):
    idle, total = after[0] - before[0], after[1] - before[1]
    if total <= 0:
        return 0
    return max(0, min(100, round(100 * (total - idle) / total)))


def read_ram():
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    total = status.total_physical // 1048576
    return {"used_mb": total - status.available_physical // 1048576, "total_mb": total}


def parse_gpu(text):
    """Return the first real GPU; the NPU is listed too, but without memory."""
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 5:
            continue
        try:
            percent, used, total = (round(float(part)) for part in parts[1:4])
        except ValueError:
            continue
        if total <= 0:
            continue
        try:
            temperature = round(float(parts[4]))
        except ValueError:
            temperature = None
        return {
            "name": parts[0],
            "percent": percent,
            "used_mb": used,
            "total_mb": total,
            "temperature": temperature,
        }
    return None


def read_gpu():
    try:
        result = subprocess.run(
            GPU_QUERY,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_gpu(result.stdout) if result.returncode == 0 else None


def share(part):
    return round(100 * part["used_mb"] / part["total_mb"]) if part else None


def build_stats(cpu, ram, gpu, history):
    values = {
        "cpu": cpu,
        "gpu": gpu["percent"] if gpu else None,
        "ram": share(ram),
        "gpu_memory": share(gpu),
    }
    for name, value in values.items():
        history[name].append(value)
    return {
        "time": round(time.time(), 1),
        "interval": INTERVAL_SECONDS,
        "cpu": {"percent": cpu, "cores": os.cpu_count()},
        "ram": {**ram, "percent": values["ram"]},
        "gpu": {**gpu, "memory_percent": values["gpu_memory"]} if gpu else None,
        "history": {name: list(points) for name, points in history.items()},
    }


def new_history():
    return {
        name: deque(maxlen=HISTORY_POINTS)
        for name in ("cpu", "gpu", "ram", "gpu_memory")
    }


def write_stats(path, stats):
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(stats, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        # Odysseus can be reading the file at this moment; the next round retries.
        pass


def measure(output, once=False, on_stats=None):
    history = new_history()
    before = read_cpu_times()
    while True:
        time.sleep(INTERVAL_SECONDS)
        after = read_cpu_times()
        stats = build_stats(cpu_percent(before, after), read_ram(), read_gpu(), history)
        before = after
        write_stats(output, stats)
        if on_stats:
            on_stats(stats)
        if once:
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--url", default="http://localhost:7011", help="page the icon opens")
    parser.add_argument("--no-icon", action="store_true", help="do not show a tray icon")
    parser.add_argument("--once", action="store_true", help="measure once and stop")
    args = parser.parse_args()

    from companion_models import Models
    from companion_projects import Projects
    from companion_updates import Updates
    from companion_voice import Voice
    from laptop_meter_tray import Tray, claim_single_instance, release_single_instance

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.once or args.no_icon:
        measure(args.output, once=args.once)
        return

    instance = claim_single_instance()
    if not instance:
        return
    projects = Projects(args.output.parent, args.url)
    tray = Tray(args.url, lambda: projects.note)
    threading.Thread(
        target=measure, args=(args.output,), kwargs={"on_stats": tray.update}, daemon=True
    ).start()
    projects.start()
    new_version = threading.Event()

    def make_way():
        new_version.set()
        tray.close()

    Updates(Path(__file__).resolve().parent, args.output.parent, make_way).start()
    for part in (Models, Voice):
        try:
            part(args.output.parent).run()
        except OSError:
            # The meter and the updates must keep working when the models cannot.
            pass
    tray.run()
    if new_version.is_set():
        release_single_instance(instance)
        subprocess.Popen([sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
