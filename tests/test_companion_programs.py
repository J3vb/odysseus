"""Which programs run on the laptop: reading the list of Windows, sorting it, and the page."""

import json
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import companion_programs as companion

from routes.laptop_meter_routes import Downloads
from routes.laptop_programs_routes import add_up, setup_laptop_programs_routes

GB = 1 << 30
LOCAL = r"C:\Users\me\AppData\Local\Odysseus"
UNREAL = r"C:\Epic\UnrealEditor-Cmd.exe"


def record(name, pid, parent, memory, created, following):
    """One process the way Windows writes it, with its name behind it."""
    text = name.encode("utf-16-le")
    body = bytearray(256)
    struct.pack_into("<IIq", body, 0, following, 1, memory)
    struct.pack_into("<qqq", body, 32, created, 30, 12)
    struct.pack_into("<HHIQ", body, 56, len(text), len(text), 0, 0)
    struct.pack_into("<QQ", body, 80, pid, parent)
    return body, text


def test_the_list_of_windows_is_read():
    address, content = 0x7000_0000, bytearray()
    for name, pid, last in (("", 0, False), ("claude.exe", 40, False), ("vmmemWSL", 52, True)):
        body, text = record(name, pid, 4, pid * 1000, pid * 7, 0)
        if text:
            struct.pack_into("<Q", body, 64, address + len(content) + 256)
        block = body + text
        block += bytes(-len(block) % 8)
        struct.pack_into("<I", block, 0, 0 if last else len(block))
        content += block
    found = companion.parse_processes(bytes(content), address)
    assert [item["name"] for item in found] == ["claude.exe", "vmmemWSL"]
    assert found[0] == {"pid": 40, "parent": 4, "name": "claude.exe", "memory": 40_000, "created": 280, "busy": 42}


def test_the_busiest_engine_of_the_chip_counts():
    lines = [
        ("pid_12_luid_0x0_0x1_phys_0_eng_0_engtype_3D", 10.0),
        ("pid_12_luid_0x0_0x1_phys_0_eng_1_engtype_Cuda", 70.0),
        ("pid_9_luid_0x0_0x1_phys_0_eng_0_engtype_3D", 3.0),
        ("nonsense", 5.0),
    ]
    assert companion.busiest(lines) == {12: 70.0, 9: 3.0}


class Laptop:
    """A small made-up laptop."""

    def __init__(self, tmp_path):
        self.about, self.processes, self.marked = {}, [], set()
        self.programs = companion.Programs(tmp_path, local=LOCAL, windows=r"C:\Windows", own=70, ask=self.about.get,
                                           from_claude=lambda pid: pid in self.marked)

    def add(self, pid, name, parent, memory=0, path="", command="", description="", created=None, busy=0):
        self.about[pid] = {"path": path, "command": command, "description": description}
        self.processes.append(
            {"pid": pid, "parent": parent, "name": name, "memory": memory, "created": created or pid, "busy": busy}
        )

    def look(self, now=0.0, gpu_memory=None, gpu=None, windows=()):
        groups = self.programs.look(self.processes, now, 10, gpu_memory or {}, gpu or {}, set(windows))
        return {group["id"]: group for group in groups}


@pytest.fixture
def laptop(tmp_path):
    laptop = Laptop(tmp_path)
    laptop.add(4, "System", 0, GB)
    laptop.add(10, "explorer.exe", 5, GB, r"C:\Windows\explorer.exe")
    laptop.add(20, "claude.exe", 10, GB, r"C:\Apps\claude.exe")
    laptop.add(21, "bash.exe", 20, 10 << 20, r"C:\Git\bash.exe")
    laptop.add(22, "bash.exe", 21, 10 << 20, r"C:\Git\bash.exe")
    laptop.add(23, "UnrealEditor-Cmd.exe", 22, 4 * GB, UNREAL, rf'"{UNREAL}" "D:\Games\Call of ProMod.uproject" -key=secret')
    laptop.add(30, "chrome.exe", 10, 2 * GB, r"C:\Chrome\chrome.exe", description="Google Chrome")
    laptop.add(31, "chrome.exe", 30, GB, r"C:\Chrome\chrome.exe", description="Google Chrome")
    laptop.add(40, "tiny.exe", 10, 5 << 20, r"C:\Tiny\tiny.exe", description="Tiny Tool")
    laptop.add(50, "llama-server.exe", 3, GB, LOCAL + r"\llama.cpp\13654\llama-server.exe")
    laptop.add(51, "pythonw.exe", 3, GB, r"C:\Python\pythonw.exe", r"pythonw \\wsl\scripts\companion_voice_engine.py")
    laptop.add(52, "vmmemWSL", 4, 2 * GB)
    laptop.add(70, "pythonw.exe", 10, 50 << 20, r"C:\Python\pythonw.exe")
    return laptop


def test_programs_land_in_the_right_group(laptop):
    groups = laptop.look(gpu_memory={50: 31 * GB}, gpu={50: 72.0}, windows={20, 30})
    ours = {program["name"]: program for program in groups["odysseus"]["programs"]}
    assert set(ours) == {"models", "voice", "linux", "companion"}
    assert ours["models"]["gpu_memory"] == 31 * GB and ours["models"]["gpu"] == 72
    assert groups["windows"]["memory"] == 2 * GB and groups["windows"]["programs"] == []
    chrome = groups["other"]["programs"][0]
    assert (chrome["name"], chrome["processes"], chrome["window"], chrome["chain"]) == ("Chrome", 2, True, [])
    assert [program["name"] for program in groups["other"]["small"]] == ["Tiny Tool"]


def test_a_hidden_program_shows_who_started_it_and_no_command_line(laptop):
    groups = laptop.look(windows={20})
    unreal = groups["claude"]["programs"][0]
    assert unreal["name"] == "Unreal Editor" and unreal["project"] == "Call of ProMod" and unreal["window"] is False
    assert unreal["chain"] == ["Claude", "Bash", "Unreal Editor"]
    assert [program["name"] for program in groups["claude"]["small"]] == ["Bash"]
    assert "secret" not in json.dumps(groups)


def test_a_parent_that_is_gone_is_still_known(laptop):
    laptop.look()
    laptop.processes = [process for process in laptop.processes if process["pid"] not in (20, 21, 22)]
    assert laptop.look(3.0)["claude"]["programs"][0]["chain"] == ["Claude", "Bash", "Unreal Editor"]
    laptop.processes = [process for process in laptop.processes if process["pid"] != 23]
    assert laptop.look(6.0)["claude"]["programs"] == []
    assert not any(key[0] in (20, 21, 22, 23) for key in laptop.programs._known)


def test_git_bash_loses_the_parents_but_not_claude(tmp_path):
    laptop = Laptop(tmp_path)
    # The setting shows in what a wrapper of Git Bash started, but not in the wrapper itself.
    laptop.marked = {80, 82}
    laptop.add(79, "timeout.exe", 78, 1, r"C:\Git\timeout.exe")
    laptop.add(80, "python.exe", 79, 1, r"C:\Python\python.exe")
    laptop.add(82, "UnrealInsights.exe", 80, 2 * GB, r"C:\Epic\UnrealInsights.exe", description="Hub for UE5 " + "x" * 80)
    laptop.add(83, "docker-agent.exe", 1, GB, r"C:\Docker\docker-agent.exe")
    groups = laptop.look()
    assert groups["claude"]["programs"][0]["chain"] == ["Claude", "Python", "Unreal Insights"]
    assert groups["odysseus"]["programs"][0]["name"] == "linux"


def test_a_long_command_line_takes_no_time(laptop):
    laptop.about[40]["command"] = "a" * 30_000
    before = time.perf_counter()
    laptop.look()
    assert time.perf_counter() - before < 0.5
    assert "a" * 100 not in str(laptop.programs._known)
    assert companion.unreal_project('x.exe -project=C:/Games/My Game.UProject -log') == "My Game"


def test_a_reused_number_is_not_the_parent(tmp_path):
    laptop = Laptop(tmp_path)
    laptop.add(60, "claude.exe", 1, GB, r"C:\Apps\claude.exe", created=900)
    laptop.add(61, "game.exe", 60, GB, r"C:\Game\game.exe", created=100)
    assert laptop.look()["other"]["programs"][0]["chain"] == []


def test_processor_time_is_the_share_of_the_whole_laptop(laptop):
    laptop.look(100.0)
    laptop.processes[6]["busy"] += 2 * 10 * companion.TICKS
    assert laptop.look(104.0)["other"]["programs"][0]["cpu"] == 50


def test_windows_gets_the_rest_of_the_memory():
    groups = [{"id": "odysseus", "memory": GB, "gpu_memory": GB}, {"id": "windows", "memory": GB, "gpu_memory": 0}]
    meter = {"available": True, "stale": False, "ram": {"used_mb": 5 * 1024}, "gpu": {"used_mb": 512}}
    report = add_up({"available": True, "groups": groups}, meter)
    assert report["groups"][1]["memory"] == 4 * GB and report["groups"][1]["gpu_memory"] == 0
    assert add_up({"available": False}, {"available": False})["groups"] == []


def test_downloads_come_from_every_part(tmp_path):
    def write(name, content):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"time": 1, **content}))

    now = [0.0]
    downloads = Downloads(tmp_path, lambda: now[0])
    assert downloads.read() == []
    moving = {"done": 7, "total": 17, "seconds_left": 60}
    write("laptop-models/state.json", {"models": [
        {"id": "Waiting", "status": "downloading", "progress": None},
        {"id": "Coder", "status": "downloading", "progress": moving},
        {"id": "Qwen4", "status": "loaded"},
    ]})  # fmt: skip
    write("laptop-voice/state.json", {"status": "installing", "progress": {"done": 0, "total": 5}})
    write("laptop-pictures/state.json", {"status": "ready"})
    (tmp_path / "odysseus-update.json").write_text(json.dumps({"run": {"status": "running", "step": 1}}))
    found = downloads.read()
    assert [item["name"] for item in found] == ["Update of Odysseus", "Coder", "Waiting", "Voice for voice chat"]
    assert found[0]["step"] == 2 and found[0]["text"] == "Back up your data"
    assert found[1]["done"] == 7 and found[1]["seconds_left"] == 60
    now[0] = 60
    assert [item["kind"] for item in downloads.read()] == ["update"]


def test_only_a_person_who_is_admin_sees_the_programs(tmp_path):
    route = setup_laptop_programs_routes(tmp_path).routes[-1]
    assert [part.call.__name__ for part in route.dependant.dependencies] == ["require_admin", "require_person"]


def run(tmp_path, source, expression):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    lines = (ROOT / "static/js" / source).read_text(encoding="utf-8").splitlines()
    (tmp_path / "part.mjs").write_text("\n".join(line for line in lines if not line.startswith("import ")), encoding="utf-8")
    script = f"import * as part from './part.mjs'; console.log(JSON.stringify({expression}));"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script], cwd=tmp_path, capture_output=True, text=True, check=True, timeout=30
    )
    return json.loads(result.stdout)


def test_the_page_says_what_happens(tmp_path):
    model = {"kind": "model", "done": 7 * GB, "total": 17 * GB, "seconds_left": 360}
    update = {"kind": "update", "step": 2, "steps": 4, "text": "Back up your data"}
    texts = run(tmp_path, "laptopPrograms.js", f"{json.dumps([model, {**model, 'done': 0}, update])}.map(part.downloadText)")
    assert texts == ["7.0 of 17.0 GB, about 6 min left", "Waiting", "Step 2 of 4: Back up your data"]
    assert run(tmp_path, "laptopPrograms.js", f"[0, 5 << 20, {4.6 * GB}].map(part.memory)") == ["–", "5 MB", "4.6 GB"]
    hidden = {"window": False, "chain": ["Claude", "Bash", "Unreal Editor"], "started": 1798112520, "processes": 1}
    now = "new Date(1798113000 * 1000)"
    assert run(tmp_path, "laptopPrograms.js", f"part.about({json.dumps(hidden)}, {now})").startswith("No window. Started by Claude at ")


def test_the_meter_has_one_line_for_all_downloads(tmp_path):
    model = {"kind": "model", "done": 41, "total": 100}
    update = {"kind": "update", "step": 2, "steps": 4}
    found = run(tmp_path, "laptopMeter.js", f"{json.dumps([[], [model, model], [update]])}.map(part.describeDownloads)")
    assert found == [
        None,
        {"text": "Downloading 1 of 2", "value": "41%", "percent": 41},
        {"text": "Updating Odysseus", "value": "2/4", "percent": 50},
    ]


def test_the_steps_of_an_update_have_the_same_names():
    from routes.laptop_meter_routes import UPDATE_STEPS

    page = (ROOT / "static/js/odysseusUpdate.js").read_text(encoding="utf-8")
    assert f"const STEPS = [{', '.join(repr(step) for step in UPDATE_STEPS)}];" in page
