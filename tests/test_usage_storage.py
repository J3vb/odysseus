"""Usage of the local models, the estimated savings, and the space on the disk."""
import json
import os
import sqlite3
import subprocess
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.usage_storage_routes import setup_usage_storage_routes
from scripts import laptop_meter
from src import storage_overview
from src.local_usage import LocalUsage
from src.project_threads.git_ops import Git
from src.project_threads.runner import Runner
from src.project_threads.store import Store

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc).timestamp()
MB = 1024**2


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "data" / "project_threads"))


def usage_of(store, chat_rows=lambda since: []):
    data = os.path.dirname(store.folder)
    return LocalUsage(os.path.join(data, "local_usage.db"), os.path.join(store.folder, "projects.db"), chat_rows)


def add_calls(store, project, *calls):
    chat = store.main_chat(project["id"])
    with sqlite3.connect(os.path.join(store.folder, "projects.db")) as db:
        for step, read, written, at in calls:
            db.execute("INSERT INTO usage (project_id, chat_id, model, is_local, step, tokens_in, tokens_out, created_at) "
                       "VALUES (?,?,'Qwen4',1,?,?,?,?)", (project["id"], chat["id"], step, read, written, at))


def chat_row(session="s1", read=1000, written=100, at="2026-12-23T08:00:00Z", **meta):
    data = {"input_tokens": read, "output_tokens": written, "model": "Qwen4", "timestamp": at, **meta}
    return {"session_id": session, "metadata": json.dumps(data), "owner": "jeroen", "model": "Qwen4",
            "timestamp": datetime(2026, 12, 23, 8, 0)}


def test_text_that_is_sent_again_counts_at_the_low_price(store):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project,
              (1, 10_000, 500, NOW - 5000),
              (2, 12_000, 500, NOW - 4000),   # same run, so still known after a slow answer
              (1, 15_000, 500, NOW - 3900),   # new question within five minutes
              (1, 16_000, 500, NOW - 100))    # much later, everything is new again
    usage = usage_of(store)
    usage.sync()
    total = usage.report("jeroen", "30", now=NOW, names={project["id"]: "Lamp"})["total"]
    new, repeated = 10_000 + 2_000 + 3_000 + 16_000, 10_000 + 12_000
    assert (total["calls"], total["read"], total["written"]) == (4, new + repeated, 2000)
    assert total["saved"]["sonnet"] == pytest.approx((new * 2.5 + repeated * 0.1 + 2000 * 10) / 1e6)
    assert total["every_token"]["sonnet"] == pytest.approx(((new + repeated) * 2 + 2000 * 10) / 1e6)
    assert total["saved"]["sonnet"] < total["every_token"]["sonnet"]


def test_shorter_history_never_gives_negative_numbers(store):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project, (1, 20_000, 10, NOW - 60), (2, 5_000, 10, NOW - 30))
    usage = usage_of(store)
    usage.sync()
    assert usage.report("jeroen", "7", now=NOW)["total"]["read"] == 25_000


def test_haiku_costs_more_for_a_long_prompt(store):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project, (1, 200_000, 1000, NOW - 60))
    usage = usage_of(store)
    usage.sync()
    saved = usage.report("jeroen", "7", now=NOW)["total"]["saved"]
    assert saved["haiku"] == pytest.approx((200_000 * 0.625 + 1000 * 2.5) / 1e6)
    assert saved["sonnet"] == pytest.approx((200_000 * 2.5 + 1000 * 10) / 1e6)


def test_numbers_stay_after_a_project_is_gone_and_are_copied_once(store):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project, (1, 1000, 100, NOW - 60))
    usage = usage_of(store)
    usage.sync()
    usage.sync()
    with sqlite3.connect(os.path.join(store.folder, "projects.db")) as db:
        db.execute("DELETE FROM usage")
    usage.sync()
    report = usage.report("jeroen", "30", now=NOW, names={})
    assert [(row["kind"], row["calls"]) for row in report["where"]] == [("deleted", 1)]
    assert usage.report("someone else", "30", now=NOW)["total"]["calls"] == 0


def test_chats_count_once_after_rewriting_and_copying(store):
    rows = [chat_row()]
    usage = usage_of(store, lambda since: rows)
    usage.sync()
    rows.append(chat_row(session="copy"))
    rows.append(chat_row(session="s2", read=9000, written=300, at="2026-12-23T08:01:00Z",
                         request_context_tokens=4000, round_texts=["a", "b", "c"]))
    rows.append({**chat_row(), "metadata": "not json"})
    rows.append(chat_row(read=None, written=None))
    usage.sync()
    report = usage.report("jeroen", "7", now=NOW)
    assert [(row["kind"], row["calls"], row["read"]) for row in report["where"]] == [("chats", 4, 10_000)]
    assert report["total"]["saved"]["sonnet"] == pytest.approx((5000 * 2.5 + 5000 * 0.1 + 400 * 10) / 1e6)


def test_a_source_that_fails_does_not_stop_the_other(store):
    def broken(since):
        raise RuntimeError("no database")

    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project, (1, 1000, 100, NOW - 60))
    usage = usage_of(store, broken)
    usage.sync()
    assert usage.report("jeroen", "7", now=NOW)["total"]["calls"] == 1


def test_bars_follow_the_day_of_the_user(store):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    late = datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc).timestamp()  # already the 22nd in Brussels
    add_calls(store, project, (1, 1000, 100, late))
    usage = usage_of(store)
    usage.sync()

    def busy_days(zone):
        chart = usage.report("jeroen", "7", zone, now=NOW)["chart"]
        assert len(chart) == 7 and chart[-1]["day"] == "2026-12-23"
        return [bar["day"] for bar in chart if bar["saved"]["sonnet"]]

    assert busy_days("Europe/Brussels") == ["2026-12-22"]
    assert busy_days("") == busy_days("No/Such_Place") == ["2026-12-21"]


@pytest.mark.parametrize("days,size,bars", [(0, 1, 1), (30, 1, 31), (31, 7, 5), (365, 7, 53), (400, 28, 15)])
def test_all_time_uses_wider_bars_when_there_is_more(store, days, size, bars):
    project = store.create_project("jeroen", "Lamp", "/code", "main")
    add_calls(store, project, (1, 1000, 100, NOW - days * 86400), (1, 1000, 100, NOW))
    usage = usage_of(store)
    usage.sync()
    report = usage.report("jeroen", "all", now=NOW)
    assert (report["days_per_bar"], len(report["chart"])) == (size, bars)
    assert sum(bar["saved"]["sonnet"] for bar in report["chart"]) == pytest.approx(report["total"]["saved"]["sonnet"])


# Storage


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def place(tmp_path, store):
    """A project with four threads: untouched, with an ignored file, with work, and busy."""
    code = tmp_path / "code"
    code.mkdir()
    git(code, "init", "-q", "-b", "main")
    (code / ".gitignore").write_text("secret.txt\n")
    (code / "big.bin").write_bytes(os.urandom(MB))
    git(code, "add", ".")
    git(code, "commit", "-qm", "start")
    runner = Runner(store, Git(store.folder))
    project = store.create_project("jeroen", "Lamp", str(code), "main")
    chats = {}
    for name in ("nothing", "ignored", "work", "busy"):
        chat = store.create_thread(project["id"], name)
        clone = runner.clone_path(chat)
        start = runner.git.clone_for_thread(str(code), "main", clone, f"odysseus/{name}")
        store.update_chat(chat["id"], base_commit=start, head_commit=start, status="done")
        if name == "ignored":
            with open(os.path.join(clone, "secret.txt"), "w") as handle:
                handle.write("not saved anywhere else")
        if name == "work":
            with open(os.path.join(clone, "new.txt"), "w") as handle:
                handle.write("work")
            store.update_chat(chat["id"], head_commit=runner.git.commit_all(clone, "work"))
        if name == "busy":
            store.update_chat(chat["id"], status="running")
        chats[name] = store.get_chat(chat["id"])
    app = FastAPI()
    data = os.path.dirname(store.folder)
    app.include_router(setup_usage_storage_routes(usage_of(store), lambda: runner, data))
    return namedtuple("Place", "client runner chats data project")(TestClient(app), runner, chats, data, project)


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr("routes.usage_storage_routes.require_user", lambda request: "jeroen")
    monkeypatch.setattr("routes.usage_storage_routes.owner_is_admin_or_single_user", lambda owner: True)


def test_storage_shows_each_part_once(place):
    report = place.client.get("/api/usage-storage/storage").json()
    project = report["projects"][0]
    assert {thread["title"]: thread["state"] for thread in project["threads"]} == {
        "nothing": "nothing", "ignored": "kept", "work": "kept", "busy": "working"}
    assert report["spare"]["count"] == 1 and report["spare"]["size"] >= 2 * MB
    assert project["copies"] == sum(thread["size"] for thread in project["threads"]) >= 8 * MB
    assert 2 * MB <= report["parts"]["code"] < 3 * MB
    assert report["parts"]["rest"] < MB
    assert report["parts"]["backups"] is None
    assert report["disk"]["from_laptop"] is False


def test_two_projects_on_one_folder_count_the_code_once(place):
    before = place.client.get("/api/usage-storage/storage?fresh=true").json()["parts"]["code"]
    place.runner.store.create_project("jeroen", "Second", place.project["repo_path"], "main")
    report = place.client.get("/api/usage-storage/storage?fresh=true").json()
    assert report["parts"]["code"] == before
    assert sorted(project["shared"] for project in report["projects"]) == [False, True]


def test_clean_up_only_removes_copies_that_changed_nothing(place):
    report = place.client.post("/api/usage-storage/storage/clean-up").json()
    left = {name for name, chat in place.chats.items() if os.path.isdir(place.runner.clone_path(chat))}
    assert report["removed"] == 1 and report["spare"]["count"] == 0
    assert left == {"ignored", "work", "busy"}
    assert place.runner.store.get_chat(place.chats["nothing"]["id"])
    assert os.listdir(os.path.dirname(place.runner.clone_path(place.chats["nothing"]))) == []
    gits = os.path.join(place.runner.store.folder, "gits")
    assert sorted(os.listdir(gits)) == sorted(place.chats[name]["id"] for name in left)


def test_what_a_command_makes_by_itself_can_go(place):
    chat = place.chats["nothing"]
    clone = place.runner.clone_path(chat)
    place.runner.git.show_git(clone, chat["base_commit"])
    for folder in ("node_modules/a", "src/__pycache__"):
        os.makedirs(os.path.join(clone, folder))
        with open(os.path.join(clone, folder, "x"), "w") as handle:
            handle.write("made")
    assert place.runner.git.is_untouched(clone, chat["base_commit"])
    assert place.client.post("/api/usage-storage/storage/clean-up").json()["removed"] == 1


@pytest.mark.parametrize("command", [
    ("stash", "-u"), ("switch", "-qc", "other"), ("checkout", "-q", "--detach"), ("tag",), ("init", "-q", "inner")])
def test_work_that_a_command_hid_in_the_copy_stays(place, command):
    chat = place.chats["nothing"]
    clone = place.runner.clone_path(chat)
    place.runner.git.show_git(clone, chat["base_commit"])
    if command[0] != "init":
        with open(os.path.join(clone, "draft.txt"), "w") as handle:
            handle.write("work")
    if command[0] in ("stash", "init"):
        git(clone, *command)
    else:
        branch = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()
        if command[0] != "tag":
            git(clone, *command)
        git(clone, "add", "draft.txt")
        git(clone, "commit", "-qm", "hidden")
        if command[0] == "tag":
            git(clone, "tag", "keep")
            git(clone, "reset", "-q", "--hard", chat["base_commit"])
        elif command[0] == "switch":
            git(clone, "switch", "-q", branch)
        else:
            os.unlink(os.path.join(clone, "draft.txt"))
    assert not place.runner.git.is_untouched(clone, chat["base_commit"])
    assert place.client.post("/api/usage-storage/storage/clean-up").json()["removed"] == 0


@pytest.mark.parametrize("status", ["waiting", "asking"])
def test_a_thread_that_waits_for_an_answer_keeps_its_copy(place, status):
    place.runner.store.update_chat(place.chats["nothing"]["id"], status=status)
    report = place.client.post("/api/usage-storage/storage/clean-up").json()
    assert report["removed"] == 0
    assert "waiting" in {thread["state"] for thread in report["projects"][0]["threads"]}


def test_clean_up_leaves_a_thread_that_just_started(place):
    place.runner._tasks[place.chats["nothing"]["id"]] = object()
    assert place.client.post("/api/usage-storage/storage/clean-up").json()["removed"] == 0


def test_only_admins(place, monkeypatch):
    monkeypatch.setattr("routes.usage_storage_routes.owner_is_admin_or_single_user", lambda owner: False)
    for path in ("usage", "storage"):
        assert place.client.get(f"/api/usage-storage/{path}").status_code == 403
    assert place.client.post("/api/usage-storage/storage/clean-up").status_code == 403


def test_usage_route_names_the_projects(place):
    add_calls(place.runner.store, place.project, (1, 1000, 100, datetime.now().timestamp()))
    report = place.client.get("/api/usage-storage/usage?period=7&zone=Europe/Brussels").json()
    assert report["where"][0]["name"] == "Lamp"
    desk = place.runner.store.create_project("jeroen", "Dashboard", place.data, "main", is_dashboard=1)
    add_calls(place.runner.store, desk, (1, 9000, 100, datetime.now().timestamp()))
    report = place.client.get("/api/usage-storage/usage?period=7&zone=Europe/Brussels").json()
    assert {item["name"] for item in report["where"]} == {"Lamp", "Dashboard"}
    assert place.client.get("/api/usage-storage/usage?period=9").status_code == 422


def test_free_space_is_that_of_windows_when_it_is_smaller(tmp_path):
    path = tmp_path / "laptop-meter.json"
    path.write_text(json.dumps({"disk": {"free": 1000, "total": 5000, "backups": 70}}))
    assert storage_overview.disk_space(str(tmp_path)) == {"free": 1000, "total": 5000, "from_laptop": True}
    os.utime(path, (NOW - 10**7, NOW - 10**7))
    assert storage_overview.disk_space(str(tmp_path))["from_laptop"] is False
    path.write_text(json.dumps({"disk": {"free": "much", "total": True}}))
    assert storage_overview.disk_space(str(tmp_path))["from_laptop"] is False


def test_models_and_backups_come_from_the_companion(place):
    os.makedirs(os.path.join(place.data, "laptop-models"))
    with open(os.path.join(place.data, "laptop-models", "state.json"), "w") as handle:
        json.dump({"models": [{"size": 3000}, {"size": None}, "odd"]}, handle)
    with open(os.path.join(place.data, "laptop-meter.json"), "w") as handle:
        json.dump({"disk": {"free": 1, "total": 2, "backups": 70}}, handle)
    report = place.client.get("/api/usage-storage/storage").json()
    assert (report["parts"]["models"], report["model_count"], report["parts"]["backups"]) == (3000, 1, 70)


def test_companion_measures_the_disk_and_the_backups(tmp_path):
    output = tmp_path / "odysseus" / "data" / "laptop-meter.json"
    output.parent.mkdir(parents=True)
    assert laptop_meter.read_disk(output)["backups"] == 0
    (tmp_path / "odysseus-backups").mkdir()
    (tmp_path / "odysseus-backups" / "update-1.tar").write_bytes(b"12345")
    disk = laptop_meter.read_disk(output)
    assert disk["backups"] == 5 and 0 < disk["free"] <= disk["total"]


def test_the_page_writes_numbers_the_same_way_everywhere():
    source = (Path(__file__).resolve().parents[1] / "static/js/usageStorage.js").read_text(encoding="utf-8")
    helpers = source[source.index("function money("):source.index("// ── Loading ──")]
    script = helpers + """
    const GB = 1024 ** 3;
    console.log(JSON.stringify([
      [0, 0.004, 0.019, 1234.5].map(money), [0.004, 0.015, 0.15].map(axisMoney),
      [0, 999, 1000, 999_400, 999_600, 31_100_000].map(tokens),
      [0, 1000, 5 * 1024 ** 2, 0.97 * GB, 52 * GB, 953 * GB].map(size),
      [0, 0.003, 1.18, 1.6, 9, 10].map(roundTop),
      [barLabel('2026-12-20', 1), barLabel('2026-10-28', 7)],
    ]));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    cash, axis, count, disk, top, day = json.loads(result.stdout)
    assert cash == ["$0.00", "less than $0.01", "$0.02", "$1,234.50"]
    assert axis == ["$0.004", "$0.015", "$0.15"]
    assert count == ["0", "999", "1K", "999K", "1.0M", "31.1M"]
    assert disk == ["0 MB", "less than 1 MB", "5 MB", "1.0 GB", "52.0 GB", "953 GB"]
    assert top == pytest.approx([1, 0.003, 1.5, 2, 10, 10])
    assert day == ["Sun 20 Dec", "28 Oct to 3 Nov"]


def test_every_new_file_reaches_the_container():
    root = Path(__file__).resolve().parents[1]
    mounts = (root / "docker-compose.override.yml").read_text(encoding="utf-8")
    page = (root / "static/index.html").read_text(encoding="utf-8")
    for name in ("src/local_usage.py", "src/storage_overview.py", "routes/usage_storage_routes.py",
                 "static/js/usageStorage.js", "static/css/usage-storage.css"):
        assert (root / name).is_file() and f"./{name}:/app/{name}:ro" in mounts
    assert "/static/js/usageStorage.js" in page and 'id="usage-storage-btn"' in page and 'id="rail-usage-storage"' in page
