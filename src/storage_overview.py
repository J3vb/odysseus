"""What Odysseus takes on the disk, and which copies of threads can go without losing work."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from typing import Optional

from src.project_threads.git_ops import GitError, remove_folder
from src.project_threads.runner import MIN_FREE_BYTES
from src.project_threads.store import ACTIVE_STATUSES, OPEN_STATUSES

LAPTOP_FILE = "laptop-meter.json"
MODELS_FILE = os.path.join("laptop-models", "state.json")
STALE_SECONDS = 24 * 3600
CACHE_SECONDS = 60
TRASH = ".removed-"


def folder_size(folder: str, skip: frozenset[str] = frozenset()) -> int:
    """Space on the disk, without following links and without counting a file twice."""
    total, seen, waiting = 0, set(), [folder]
    while waiting:
        try:
            entries = list(os.scandir(waiting.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                is_folder = entry.is_dir(follow_symlinks=False)
                if is_folder and skip and os.path.realpath(entry.path) in skip:
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if is_folder:
                waiting.append(entry.path)
            elif info.st_nlink > 1:
                if (info.st_dev, info.st_ino) in seen:
                    continue
                seen.add((info.st_dev, info.st_ino))
            total += info.st_blocks * 512 if hasattr(info, "st_blocks") else info.st_size
    return total


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            content = json.load(handle)
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def _size(value) -> Optional[int]:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def laptop_disk(data_dir: str) -> dict:
    """What Odysseus Companion last wrote about the Windows drive. Empty when that is unknown or old."""
    path = os.path.join(data_dir, LAPTOP_FILE)
    disk = _read_json(path).get("disk")
    try:
        old = time.time() - os.path.getmtime(path) > STALE_SECONDS
    except OSError:
        return {}
    if old or not isinstance(disk, dict) or _size(disk.get("free")) is None or not _size(disk.get("total")):
        return {}
    return {"free": _size(disk["free"]), "total": _size(disk["total"]), "backups": _size(disk.get("backups"))}


def disk_space(data_dir: str) -> dict:
    """The smallest free space counts: WSL has its own disk, that grows inside the Windows drive."""
    here = shutil.disk_usage(data_dir)
    laptop = laptop_disk(data_dir)
    if laptop:
        return {"free": min(here.free, laptop["free"]), "total": laptop["total"], "from_laptop": True}
    return {"free": here.free, "total": here.total, "from_laptop": False}


class Storage:
    def __init__(self, data_dir: str, runner) -> None:
        self._data = data_dir
        self._runner = runner
        self._lock = asyncio.Lock()
        self._sizes: Optional[tuple[float, dict]] = None

    def _folders(self, project: dict) -> list[str]:
        return list(dict.fromkeys(os.path.realpath(code["repo_path"]) for code in self._runner().store.code_folders(project)))

    def _threads(self, project_id: str) -> str:
        return os.path.join(self._runner().store.folder, "threads", project_id)

    def _copy_size(self, project_id: str, chat: dict) -> int:
        """The files of a thread and its git data, which sits in a folder of its own."""
        git = self._runner().git.git_folder(self._runner().clone_path(chat))
        return folder_size(os.path.join(self._threads(project_id), chat["id"])) + (folder_size(git) if git else 0)

    def _measure(self, projects: list[dict], chats: dict[str, list[dict]]) -> dict:
        store = self._runner().store
        repos = {path for project in projects for path in self._folders(project)}
        code = {path: folder_size(path, frozenset(repos - {path})) for path in repos}
        copies = {chat["id"]: self._copy_size(project_id, chat)
                  for project_id, items in chats.items() for chat in items if chat["kind"] == "thread"}
        downloads = os.path.realpath(os.path.join(self._data, "huggingface"))
        copied = {os.path.realpath(os.path.join(store.folder, name)) for name in ("threads", "gits")}
        skip = frozenset({downloads, *copied, *repos})
        return {"code": code, "copies": copies, "downloads": folder_size(downloads),
                "rest": folder_size(self._data, skip)}

    async def sizes(self, projects: list[dict], chats: dict[str, list[dict]], fresh: bool = False) -> dict:
        async with self._lock:
            if fresh or self._sizes is None or time.monotonic() - self._sizes[0] > CACHE_SECONDS:
                self._sizes = (time.monotonic(), await asyncio.to_thread(self._measure, projects, chats))
            return self._sizes[1]

    def _busy(self, chat: dict) -> bool:
        return chat["status"] in OPEN_STATUSES or self._runner().is_working(chat["id"])

    def _changed_nothing(self, chat: dict) -> bool:
        """Look at the copy itself. A file that git ignores was never saved anywhere, so it counts as work.

        Only what a command makes by itself, such as node_modules, does not count.
        """
        runner = self._runner()
        clone = runner.clone_path(chat)
        if not chat["base_commit"] or chat["head_commit"] != chat["base_commit"] or not os.path.isdir(clone):
            return False
        try:
            return runner.git.is_untouched(clone, chat["base_commit"])
        except (GitError, OSError):
            return False

    async def report(self, owner: str, fresh: bool = False) -> dict:
        store = self._runner().store
        projects = store.list_projects(owner)
        chats = {project["id"]: store.list_chats(project["id"]) for project in projects}
        sizes = await self.sizes(projects, chats, fresh)
        shown, counted = [], set()
        for project in projects:
            threads = []
            for chat in chats[project["id"]]:
                size = sizes["copies"].get(chat["id"], 0)
                if chat["kind"] != "thread" or not size or not os.path.isdir(self._runner().clone_path(chat)):
                    continue
                state = "waiting" if chat["status"] in OPEN_STATUSES and chat["status"] not in ACTIVE_STATUSES else \
                    "working" if self._busy(chat) else \
                    "nothing" if await asyncio.to_thread(self._changed_nothing, chat) else "kept"
                threads.append({"id": chat["id"], "title": chat["title"], "state": state, "size": size})
            paths = self._folders(project)
            shown.append({"id": project["id"], "name": project["name"], "code": sum(sizes["code"].get(path, 0) for path in paths),
                          "shared": counted.issuperset(paths), "threads": sorted(threads, key=lambda item: -item["size"]),
                          "copies": sum(item["size"] for item in threads)})
            counted.update(paths)
        laptop = laptop_disk(self._data)
        models = [size for item in _read_json(os.path.join(self._data, MODELS_FILE)).get("models") or []
                  if isinstance(item, dict) and (size := _size(item.get("size")))]
        spare = [thread for project in shown for thread in project["threads"] if thread["state"] == "nothing"]
        parts = {
            "models": sum(models) + sizes["downloads"],
            "code": sum(sizes["code"].get(path, 0) for path in counted),
            "copies": sum(project["copies"] for project in shown),
            "backups": laptop.get("backups"),
            "rest": sizes["rest"],
        }
        return {"disk": disk_space(self._data), "parts": parts, "used": sum(size or 0 for size in parts.values()),
                "model_count": len(models), "projects": shown, "least_free": MIN_FREE_BYTES,
                "spare": {"count": len(spare), "size": sum(thread["size"] for thread in spare)}}

    async def clean_up(self, owner: str) -> dict:
        """Remove the copies of threads that changed nothing. Each one is checked again right before."""
        runner = self._runner()
        removed = 0
        for project in runner.store.list_projects(owner):
            for chat in runner.store.list_chats(project["id"]):
                if chat["kind"] != "thread" or self._busy(chat):
                    continue
                if not await asyncio.to_thread(self._changed_nothing, chat):
                    continue
                # No await between this check and the rename, so the thread cannot start in between.
                current = runner.store.get_chat(chat["id"])
                if not current or self._busy(current) or current["head_commit"] != chat["head_commit"]:
                    continue
                clone = runner.clone_path(chat)
                gone = []
                for folder in (clone, runner.git.git_folder(clone)):
                    trash = os.path.join(os.path.dirname(folder), TRASH + uuid.uuid4().hex)
                    try:
                        os.rename(folder, trash)
                    except OSError:
                        break
                    gone.append(trash)
                for folder in gone:
                    await asyncio.to_thread(remove_folder, folder)
                if not gone:
                    continue
                runner.store.log(project["id"], chat["id"], "copy removed", commit=chat["base_commit"])
                removed += 1
        return {"removed": removed, **await self.report(owner, fresh=True)}
