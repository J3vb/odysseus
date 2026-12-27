"""Projects API: projects, their main chat and their threads."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Callable, Literal, Optional, Union

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from routes.laptop_pictures_routes import open_laptop
from src.auth_helpers import require_user
from src.constants import DATA_DIR, PROJECT_THREADS_DIR
from src.project_threads import basis, code_folders, commands, done_check, exam_view, home, library, memory, models, normal_chat, page_check, schedules, timing
from src.project_threads.exam import MAX_ROUNDS, ROUNDS
from src.project_threads.exam_runner import Exam
from src.project_threads.git_ops import Git, GitError, MergeConflict
from src.project_threads.github import Github, GithubError, clean_repo
from src.project_threads.laptop import LaptopNews
from src.project_threads.pulls import MERGEABLE, RETRY, MakersBranch
from src.project_threads.runner import ARCHIVED, JPEG, MAX_OVERVIEW_CHARS, PNG, Busy, Runner
from src.project_threads.store import ASKING, CODE_FIELDS, OPEN_STATUSES, WAITING, Store, is_resolved, redact
from src.project_threads.tools import ToolError
from src.project_threads.web import remember_typed
from src.tool_security import owner_is_admin_or_single_user

_MAX_TEXT = 100_000
_MAX_PICTURE_BYTES = 5_000_000
MAX_GOAL_CHARS = 4_000
NOT_FOUND = "This repository was not found. For a private one, connect GitHub in the settings of Odysseus first."


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    goal: str = Field(default="", max_length=MAX_GOAL_CHARS)
    repo_path: str = Field(default="", max_length=1000)
    branch: str = Field(default="", max_length=200)
    endpoint_id: str = Field(default="", max_length=100)
    model: str = Field(default="", max_length=300)


class ProposedProject(BaseModel):
    message_id: int
    name: str = Field(min_length=1, max_length=80)
    goal: str = Field(default="", max_length=MAX_GOAL_CHARS)
    first_task: str = Field(default="", max_length=8_000)
    code: str = Field(default="", max_length=1000)


class PassedAnswer(BaseModel):
    chat_id: str = Field(max_length=64)
    message_id: int
    answer: str = Field(min_length=1, max_length=8_000)


Effort = Literal["on", "off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    main_endpoint_id: Optional[str] = Field(default=None, max_length=100)
    main_model: Optional[str] = Field(default=None, max_length=300)
    thread_endpoint_id: Optional[str] = Field(default=None, max_length=100)
    thread_model: Optional[str] = Field(default=None, max_length=300)
    checker_endpoint_id: Optional[str] = Field(default=None, max_length=100)
    checker_model: Optional[str] = Field(default=None, max_length=300)
    main_thinking: Optional[Effort] = None
    thread_thinking: Optional[Effort] = None
    checker_thinking: Optional[Union[Effort, Literal[""]]] = None
    goal: Optional[str] = Field(default=None, max_length=MAX_GOAL_CHARS)
    instructions: Optional[str] = Field(default=None, max_length=MAX_OVERVIEW_CHARS)
    overview: Optional[str] = Field(default=None, max_length=MAX_OVERVIEW_CHARS)


class ProjectOrder(BaseModel):
    ids: list[str] = Field(max_length=1000)


class FolderAdd(BaseModel):
    repo_path: str = Field(min_length=1, max_length=1000)
    branch: str = Field(default="", max_length=200)


class RepoLink(BaseModel):
    repo: str = Field(max_length=300)
    branch: str = Field(default="", max_length=200)


class MergeRules(BaseModel):
    auto_merge: Optional[bool] = None
    ignored_checks: Optional[list[str]] = Field(default=None, max_length=200)


class PullAction(BaseModel):
    action: Literal["retry", "close"]
    head_commit: str = Field(default="", max_length=64)


class CommandRules(BaseModel):
    on: Optional[bool] = None
    mode: Optional[Literal["ask", "approve", "full"]] = None
    home: Optional[bool] = None
    home_always: Optional[bool] = None
    always: Optional[list[str]] = Field(default=None, max_length=commands.MAX_RULES)
    never: Optional[list[str]] = Field(default=None, max_length=commands.MAX_RULES)


class PageSettings(BaseModel):
    command: str = Field(default="", max_length=page_check.MAX_COMMAND_CHARS)
    address: str = Field(default="", max_length=page_check.MAX_ADDRESS_CHARS)


class HomeAddress(BaseModel):
    address: str = Field(max_length=100)
    name: str = Field(default="", max_length=200)


class HomeAddresses(BaseModel):
    addresses: list[HomeAddress] = Field(max_length=home.MAX_ADDRESSES)


class ProjectKey(BaseModel):
    name: str = Field(max_length=100)
    value: str = Field(max_length=10_000)


class WithoutPictures(BaseModel):
    id: str = Field(max_length=64)


class CommandAnswer(BaseModel):
    id: str = Field(max_length=64)
    answer: Literal["once", "always", "no"]


class RunAnswer(CommandAnswer):
    """For a command there are two more: the home network and the keys always for this thread, or for the whole project."""
    answer: Literal["once", "always", "no", "thread", "project"]


class ExamOrder(BaseModel):
    do: Literal["start", "stop"]
    rounds: int = Field(default=ROUNDS, ge=1, le=MAX_ROUNDS)
    model: str = Field(default="", max_length=300)
    again: bool = False


class BasisChoice(BaseModel):
    basis: Literal["old", "new"]


class SettingAnswer(BaseModel):
    id: str = Field(max_length=64)
    answer: Literal["yes", "no"]


class ConnectionChoice(BaseModel):
    id: str = Field(max_length=100)
    on: bool


class Suggestion(BaseModel):
    message_id: int
    index: Optional[int] = None


class OwnWork(BaseModel):
    send: bool = False


class Picture(BaseModel):
    name: str = Field(max_length=200)
    data: str = Field(max_length=_MAX_PICTURE_BYTES * 4 // 3 + 8)

    def read(self) -> tuple[str, bytes]:
        try:
            content = base64.b64decode(self.data, validate=True)
        except (binascii.Error, ValueError):
            content = b""
        extension = ".png" if content.startswith(PNG) else ".jpg" if content.startswith(JPEG) else ""
        if not extension:
            raise HTTPException(400, "Only .png and .jpg pictures can be sent")
        name = os.path.splitext(os.path.basename(self.name.replace("\\", "/")))[0].strip()[:60]
        return (name or "picture") + extension, content


Pictures = Annotated[list[Picture], Field(default_factory=list, max_length=4)]


class ThreadCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    task: str = Field(min_length=1, max_length=_MAX_TEXT)
    endpoint_id: str = Field(default="", max_length=100)
    model: str = Field(default="", max_length=300)
    folder: str = Field(default="", max_length=64)
    pictures: Pictures


class MovedChat(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    folder: str = Field(default="", max_length=64)


class ChatUpdate(BaseModel):
    endpoint_id: Optional[str] = Field(default=None, max_length=100)
    model: Optional[str] = Field(default=None, max_length=300)
    title: Optional[str] = Field(default=None, max_length=80)
    resolved: Optional[bool] = None
    home_always: Optional[bool] = None
    thinking: Optional[Union[Effort, Literal[""]]] = None


class Schedule(BaseModel):
    task: str = Field(max_length=_MAX_TEXT)
    repeat: str = Field(max_length=40)
    at: str = Field(default="", max_length=5)
    day: str = Field(default="", max_length=10)
    zone: str = Field(max_length=100)
    target: str = Field(pattern=r"^(thread|main|chat:[0-9a-f]{32})$")

    @field_validator("repeat")
    @classmethod
    def check_repeat(cls, value: str) -> str:
        if value in schedules.REPEATS:
            return value
        try:
            return schedules.clean_interval(value)
        except ToolError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def check_at(self) -> "Schedule":
        if schedules.interval_seconds(self.repeat) is not None:
            self.at = self.at or "00:00"
        if not re.fullmatch(r"\d\d:\d\d", self.at):
            raise ValueError("at must be HH:MM")
        return self


class Switch(BaseModel):
    on: bool


class Message(BaseModel):
    text: str = Field(default="", max_length=_MAX_TEXT)
    pictures: Pictures
    zone: str = Field(default="", max_length=100)


class Note(BaseModel):
    text: str = Field(max_length=2_000)


class SkillChoice(BaseModel):
    name: str = Field(max_length=200)
    on: bool


class Answer(BaseModel):
    message_id: int
    option: int = Field(ge=0, le=3)


class Merge(BaseModel):
    head_commit: str = Field(min_length=40, max_length=64)


def around(content: str, text: str, room: int = 60) -> str:
    """The part of a message where the text is."""
    content = " ".join(content.split())
    start = max(0, content.lower().find(text.lower()) - room)
    end = start + len(text) + 4 * room
    return ("…" if start else "") + content[start:end] + ("…" if end < len(content) else "")


def setup_project_thread_routes(folder: Optional[str] = None, runner: Optional[Runner] = None) -> APIRouter:
    router = APIRouter(prefix="/api/project-threads", tags=["project-threads"])
    pages = APIRouter(tags=["project-threads"])
    created: dict[str, Runner] = {"runner": runner} if runner else {}
    wishes: list[Callable[[Runner], None]] = []
    creating = threading.Lock()
    making = asyncio.Lock()

    def service() -> Runner:
        with creating:
            if "runner" not in created:
                from src.storage_overview import disk_space
                target = folder or PROJECT_THREADS_DIR
                new = Runner(Store(target), Git(target), free_space=lambda: disk_space(DATA_DIR)["free"],
                             find_checker=models.find_checker)
                new.pictures.laptop = open_laptop()
                new.store.prune_log()
                new.recover()
                new.github_login.clean_up()
                for wish in wishes:
                    wish(new)
                created["runner"] = new
            return created["runner"]

    def used_store() -> Optional[Store]:
        """The projects, or None when nobody has used them yet."""
        used = "runner" in created or os.path.exists(os.path.join(folder or PROJECT_THREADS_DIR, "projects.db"))
        return service().store if used else None

    laptop_news = LaptopNews(used_store, Path(folder or DATA_DIR))
    exam = Exam(lambda: service() if used_store() else None, os.path.join(folder or PROJECT_THREADS_DIR, "exam"))
    laptop_news.also_busy = lambda: exam.is_running

    def user(request: Request) -> str:
        owner = require_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(403, "Projects are only for admins")
        return owner

    def check_archive(request: Request, project: dict) -> dict:
        """An archived project can only be read."""
        if project["archived_at"] and request.method != "GET":
            raise HTTPException(409, ARCHIVED)
        return project

    def project_for(request: Request, project_id: str, also_archived: bool = False) -> dict:
        project = service().store.get_project(project_id, user(request))
        if project is None:
            raise HTTPException(404, "Project not found")
        return project if also_archived else check_archive(request, project)

    def normal_project_for(request: Request, project_id: str, also_archived: bool = False) -> dict:
        """The chat on the dashboard is a project too, but it has no threads and always stays."""
        project = project_for(request, project_id, also_archived)
        if project["is_dashboard"]:
            raise HTTPException(400, "This does not work for the chat on the dashboard")
        return project

    def chat_for(request: Request, chat_id: str) -> tuple[dict, dict]:
        owner = user(request)
        chat = service().store.get_chat(chat_id)
        project = service().store.code_of(chat) if chat else None
        if project is None or project["owner"] != owner:
            raise HTTPException(404, "Chat not found")
        return check_archive(request, project), chat

    def code_for(request: Request, project_id: str, folder: str) -> dict:
        """The project with the code folder that this is about."""
        code = service().store.in_folder(project_for(request, project_id), folder)
        if code is None:
            raise HTTPException(404, "This code folder is not in the project")
        return code

    def check_model(owner: str, endpoint_id: str, model: str) -> None:
        if endpoint_id or model:
            known = {(item["endpoint_id"], item["model"]) for item in models.list_models(owner)}
            if (endpoint_id, model) not in known:
                raise HTTPException(400, "This model is not available now")

    def show_code(name: str, code: dict) -> dict:
        return {"id": code["folder"], "name": name, "removed": bool(code["removed_at"]), "repo_path": shown_folder(code["repo_path"]),
                **{key: code[key] for key in ("base_branch", "github_repo", "github_note", "github_problem")},
                "auto_merge": bool(code["auto_merge"]), "github_public": bool(code["github_public"]),
                "known_checks": json.loads(code["known_checks"]), "ignored_checks": json.loads(code["ignored_checks"])}

    def show_project(project: dict) -> dict:
        always, never = commands.rules_of(project)
        folders = code_folders.named(service().store.code_folders(project, also_removed=True))
        shown = [show_code(name, code) for name, code in folders.items()]
        return {**{key: value for key, value in project.items() if not key.startswith(("commands_", "connections", "messages_"))},
                **{key: shown[0][key] for key in CODE_FIELDS}, "folders": shown,
                "commands": {"on": bool(project["commands_on"]), "mode": commands.mode_of(project),
                             "always": always, "never": never, "home": bool(project["commands_home"]),
                             "home_always": bool(project["commands_home_always"]),
                             "addresses": service().store.home_addresses(),
                             "keys": list(service().store.project_keys(project["id"]))},
                "skills": memory.chosen_skills(project)}

    def shown_folder(folder: str) -> str:
        """The name of a folder on the computer itself. In Docker it has another name for Odysseus."""
        from src.workspace_paths import workspace_mount_pairs
        for outside, inside in workspace_mount_pairs():
            if folder == inside or folder.startswith(inside + "/"):
                return outside + folder[len(inside):]
        return folder

    def show_pull(chat: dict) -> Optional[dict]:
        project = service().store.code_of(chat)
        if not project["github_repo"] or not chat["pr_state"]:
            return None
        number = chat["pr_number"]
        return {"number": number, "state": chat["pr_state"], "note": chat["pr_note"], "problem": chat["pr_problem"], "failure": chat["pr_failure"],
                "url": f"https://github.com/{project['github_repo']}/pull/{number}" if number else "",
                "checks": json.loads(chat["pr_checks"]), "can_merge": chat["pr_state"] in MERGEABLE,
                "can_retry": chat["pr_state"] in RETRY}

    def show_chat(chat: dict) -> dict:
        shown = {key: chat[key] for key in (
            "id", "kind", "title", "error", "endpoint_id", "model", "thinking", "folder", "branch", "summary", "change_count",
            "head_commit", "created_at", "updated_at")}
        shown["status"] = service().display_status(chat)
        shown["has_changes"] = bool(chat["base_commit"]) and chat["head_commit"] != chat["base_commit"]
        shown["resolved"] = is_resolved(chat)
        shown["pull"] = show_pull(chat)
        shown["done_check"] = done_check.show(chat)
        asked = commands.Commands.asked(chat)
        shown["asked"] = {key: asked[key] for key in ("id", "command", "internet", "always", "since")} | {
            "home": asked.get("home", []), "access": bool(asked.get("access")), "once": bool(asked.get("once", True)),
            "keys": asked.get("keys", [])} if chat["status"] == WAITING and asked and not asked.get("kind") else None
        shown["after_home"], shown["home_always"] = bool(chat["home_since"]), bool(chat["home_always"])
        shown["memory"] = service().pictures.shown(chat)
        shown["connection"] = service().connections.question(chat)
        shown["outgoing"] = service().messages.question(chat)
        shown["setting"] = service().settings.question(chat)
        shown["question"] = service().question(chat["id"]) if chat["status"] == ASKING else None
        shown["inbox"] = [{"text": item["text"], "from": item["meta"].get("from", ""), "project": item["meta"].get("project"),
                           "pictures": [picture["name"] for picture in item["meta"].get("pictures", [])]}
                          for item in json.loads(chat["inbox"])]
        live = service().live.get(chat["id"])
        shown["live"] = {"activity": live["activity"], "since": live["since"]} if live else None
        return shown

    @router.get("/models")
    def list_models(request: Request):
        owner = user(request)
        return {"models": models.list_models(owner), "checker": done_check.name_of(service().find_checker(owner)[1])}

    def show_file(item: dict) -> dict:
        return {key: item[key] for key in ("id", "chat_id", "name", "kind", "size", "created_at")}

    # GitHub

    @router.get("/github")
    async def github_state(request: Request):
        return await service().github_login.check(user(request))

    @router.post("/github/login")
    async def github_start(request: Request):
        try:
            return await service().github_login.start(user(request))
        except GithubError as exc:
            raise HTTPException(502, str(exc)) from exc

    @router.delete("/github")
    async def github_forget(request: Request):
        owner = user(request)
        await service().github_login.cancel(owner)
        service().store.forget_github_login(owner)
        return service().github_login.state(owner)

    def github_for(owner: str, repo: str = "") -> Github:
        """The connection of this user. Without a login it can still read public repositories with git."""
        return service().pulls.client({"owner": owner, "github_repo": ""}, repo or "-") or Github("", repo)

    @router.get("/github/repositories")
    async def github_repositories(request: Request):
        owner = user(request)
        if not service().store.github_login(owner):
            return {"repositories": []}
        try:
            return {"repositories": await asyncio.to_thread(github_for(owner).repositories)}
        except GithubError as exc:
            raise HTTPException(502, str(exc)) from exc

    def projects_folder() -> str:
        """Where a repository from GitHub is put: the folder that Odysseus shares with the computer."""
        shared = os.environ.get("ODYSSEUS_HOST_WORKSPACE_MOUNT", "")
        if shared and os.path.isdir(shared) and os.access(shared, os.W_OK):
            return shared
        return os.path.join(service().store.folder, "repos")

    @router.get("/github/branches")
    async def github_branches(request: Request, repo: str):
        owner = user(request)
        try:
            name = clean_repo(repo)
            github = github_for(owner, name)
            names, first = await asyncio.to_thread(service().git.branches, github.git_url, github.git_config())
        except GithubError as exc:
            raise HTTPException(400, str(exc)) from exc
        except GitError as exc:
            offline = any(word in str(exc) for word in ("resolve host", "connect to", "timed out", "took longer"))
            raise HTTPException(400, "GitHub could not be reached" if offline else NOT_FOUND) from exc
        folder = os.path.join(projects_folder(), name.split("/")[1])
        current = await branch_here(folder, name)
        return {"repo": name, "branches": names, "default": current if current in names else first,
                "folder": shown_folder(folder), "exists": bool(current)}

    async def branch_here(folder: str, name: str) -> str:
        """The branch of a folder that already holds this repository, or ''."""
        try:
            current = await asyncio.to_thread(service().git.inspect, folder)
            return current if name.casefold() in {repo.casefold() for repo in await repos_of(folder)} else ""
        except GitError:
            return ""

    def is_link(text: str) -> bool:
        return "github.com/" in text and not os.path.isabs(text.strip())

    async def get_from_github(owner: str, link: str, branch: str) -> tuple[str, str, str]:
        """Put a repository in the projects folder. Returns its name, folder and branch. Never overwrites a folder."""
        git, name = service().git, clean_repo(link)
        github = github_for(owner, name)
        names, first = await asyncio.to_thread(git.branches, github.git_url, github.git_config())
        parent = projects_folder()
        os.makedirs(parent, exist_ok=True)
        folder = os.path.join(parent, name.split("/")[1])
        branch = branch.strip() or await branch_here(folder, name) or first
        if branch not in names:
            raise GitError(f"{name} has no branch {branch}")
        if service().store.github_login(owner):
            try:
                await service().pulls.about(owner, name, branch)
            except MakersBranch:
                raise
            except GithubError:
                pass  # code of someone else can still be cloned
        if os.path.lexists(folder) and (not os.path.isdir(folder) or os.listdir(folder)):
            current = await asyncio.to_thread(git.inspect, folder)
            if name.casefold() not in {repo.casefold() for repo in await repos_of(folder)}:
                raise GitError(f"{shown_folder(folder)} already exists and holds something else")
            if current != branch:
                raise GitError(f"{shown_folder(folder)} already exists and is on branch {current}. Choose that branch, "
                               "or give the folder another name first.")
        else:
            await asyncio.to_thread(git.clone_from_github, github.git_url, github.git_config(), branch, folder)
        return name, folder, branch

    async def repos_of(folder: str, branch: str = "") -> list[str]:
        """The GitHub repositories that belong to a folder, the most likely one first."""
        found = []
        for address in await asyncio.to_thread(service().git.remotes, folder, branch):
            if "github.com" in address:
                try:
                    found.append(clean_repo(address))
                except GithubError:
                    pass
        return list(dict.fromkeys(found))

    async def same_code(project: dict, repo: str) -> None:
        """A folder with other code can never send its work to this repository."""
        git, base = service().git, project["base_branch"]
        await service().pulls.about(project["owner"], repo, base)
        github = github_for(project["owner"], repo)
        if not await asyncio.to_thread(github.branch_head, base):
            return  # linking tells what is wrong
        newest = await asyncio.to_thread(git.fetch_commit, project["repo_path"], github.git_url, github.git_config(), base)
        if not await asyncio.to_thread(git.share_history, project["repo_path"], f"refs/heads/{base}", newest):
            raise GitError(f"The code folder of this project holds something else than {repo}. "
                           "Make a new project with the link of the repository.")

    @router.get("/projects/{project_id}/github")
    async def repositories_of_project(request: Request, project_id: str, folder: str = ""):
        project = code_for(request, project_id, folder)
        try:
            return {"repositories": await repos_of(project["repo_path"], project["base_branch"]),
                    "no_code": await service().has_no_code(project)}
        except GitError as exc:
            raise HTTPException(400, redact(str(exc))) from exc

    @router.post("/projects/{project_id}/github")
    async def link_repository(request: Request, project_id: str, body: RepoLink, folder: str = ""):
        project = code_for(request, project_id, folder)
        try:
            repo = clean_repo(body.repo)
            if await service().has_no_code(project):
                repo, path, branch = await get_from_github(project["owner"], repo, body.branch)
                await service().pulls.link({**project, "base_branch": branch}, repo)
                service().store.move_project(project_id, path, branch)
            else:
                await same_code(project, repo)
                await service().pulls.link(project, repo)
        except (GitError, GithubError) as exc:
            raise HTTPException(400, redact(str(exc))) from exc
        if project["github_repo"] and service().store.fresh(project)["github_repo"] != project["github_repo"]:
            service().store.forget_pulls(project_id, folder)
        return show_project(service().store.get_project(project_id))

    @router.delete("/projects/{project_id}/github")
    async def unlink_repository(request: Request, project_id: str, folder: str = ""):
        project, store = code_for(request, project_id, folder), service().store
        store.forget_pulls(project_id, folder)
        store.update_code(project, github_repo="", github_note="", github_problem="", auto_merge=0,
                          known_checks="[]", ignored_checks="[]")
        return show_project(store.get_project(project_id))

    @router.get("/projects/{project_id}/own-work")
    async def own_work(request: Request, project_id: str, folder: str = ""):
        project = code_for(request, project_id, folder)
        try:
            return await service().pulls.own_work(project)
        except (GitError, GithubError) as exc:
            raise HTTPException(409, redact(str(exc))) from exc

    @router.post("/projects/{project_id}/own-work")
    async def solve_own_work(request: Request, project_id: str, body: OwnWork, folder: str = ""):
        project = code_for(request, project_id, folder)
        try:
            return {"branch": await service().pulls.solve(project, body.send)}
        except (GitError, GithubError) as exc:
            raise HTTPException(409, redact(str(exc))) from exc

    @router.patch("/projects/{project_id}/merging")
    async def change_merging(request: Request, project_id: str, body: MergeRules, folder: str = ""):
        project = code_for(request, project_id, folder)
        if body.auto_merge and not project["github_repo"]:
            raise HTTPException(400, "Choose a GitHub repository first")
        fields = {}
        if body.auto_merge is not None:
            fields["auto_merge"] = int(body.auto_merge)
        if body.ignored_checks is not None:
            fields["ignored_checks"] = json.dumps(sorted({name[:300] for name in body.ignored_checks}))
        if fields:
            service().store.update_code(project, **fields)
        service().pulls.wake()
        return show_project(service().store.get_project(project_id))

    @router.get("/projects/{project_id}/commands")
    async def commands_ready(request: Request, project_id: str):
        """If commands can run on this computer now, without and with internet."""
        project_for(request, project_id)
        boxes = service().commands.boxes
        return {"ready": await boxes.ready(), "internet_ready": await boxes.ready(commands.ONLINE),
                "home_ready": await boxes.ready(commands.AT_HOME)}

    @router.patch("/projects/{project_id}/commands")
    async def change_commands(request: Request, project_id: str, body: CommandRules):
        project_for(request, project_id)
        fields = {}
        if body.on is not None:
            fields["commands_on"] = int(body.on)
        if body.mode is not None:
            fields["commands_ask"] = commands.MODE_NUMBERS[body.mode]
        if body.home is not None:
            fields["commands_home"] = int(body.home)
        if body.home_always is not None:
            fields["commands_home_always"] = int(body.home_always)
        if body.home_always and not fields.get("commands_home", service().store.get_project(project_id)["commands_home"]):
            raise HTTPException(400, "Open the home network for this project first")
        try:
            for name in ("always", "never"):
                if getattr(body, name) is not None:
                    fields[f"commands_{name}"] = json.dumps(commands.clean_rules(getattr(body, name)))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        service().store.update_project(project_id, **fields)
        if body.home is False:
            service().commands.close_home(project_id)
        service().commands.ask_again(project_id)
        return show_project(service().store.get_project(project_id))

    @router.put("/projects/{project_id}/page-check")
    async def change_page_check(request: Request, project_id: str, body: PageSettings):
        """How a thread starts the page of this project to look at it. Both empty: the files are shown as they are."""
        normal_project_for(request, project_id)
        try:
            command, address = page_check.clean_settings(body.command, body.address)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        service().store.update_project(project_id, page_command=command, page_address=address)
        return show_project(service().store.get_project(project_id))

    @router.put("/projects/{project_id}/home")
    async def change_home(request: Request, project_id: str, body: HomeAddresses):
        """The addresses at home that commands can reach. They count for every project."""
        project = project_for(request, project_id)
        try:
            service().commands.home.set_addresses([item.model_dump() for item in body.addresses])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return show_project(project)

    @router.post("/projects/{project_id}/keys")
    async def save_key(request: Request, project_id: str, body: ProjectKey):
        project = project_for(request, project_id)
        try:
            service().commands.home.save_key(project_id, body.name, body.value)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return show_project(project)

    @router.delete("/projects/{project_id}/keys/{name}")
    async def forget_key(request: Request, project_id: str, name: str):
        project = project_for(request, project_id)
        service().store.forget_project_key(project_id, name)
        return show_project(project)

    @router.post("/chats/{chat_id}/command")
    async def answer_command(request: Request, chat_id: str, body: RunAnswer):
        project, _ = chat_for(request, chat_id)
        try:
            service().commands.answer(project, chat_id, body.id, body.answer)
        except (Busy, GitError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.get("/chats/{chat_id}/connections")
    def list_connections(request: Request, chat_id: str):
        _, chat = chat_for(request, chat_id)
        return {"connections": service().connections.shown(chat)}

    @router.put("/chats/{chat_id}/connections")
    def choose_connection(request: Request, chat_id: str, body: ConnectionChoice):
        _, chat = chat_for(request, chat_id)
        try:
            return {"connections": service().connections.choose(chat, body.id, body.on)}
        except GitError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/chats/{chat_id}/connection")
    async def answer_connection(request: Request, chat_id: str, body: CommandAnswer):
        project, _ = chat_for(request, chat_id)
        try:
            service().connections.answer(project, chat_id, body.id, body.answer)
        except (Busy, GitError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.get("/projects/{project_id}/connections")
    def allowed_changes(request: Request, project_id: str):
        """The changes in connections that never ask any more."""
        return {"always": service().connections.always(project_for(request, project_id))}

    @router.delete("/projects/{project_id}/connections")
    def forget_allowed_change(request: Request, project_id: str, server: str = Query(max_length=100),
                              tool: str = Query(max_length=300)):
        project_for(request, project_id)
        service().connections.forget_always(project_id, server, tool)
        return {"always": service().connections.always(service().store.get_project(project_id))}

    @router.post("/chats/{chat_id}/outgoing")
    async def answer_outgoing(request: Request, chat_id: str, body: CommandAnswer):
        """The user decides about a message to another project."""
        project, _ = chat_for(request, chat_id)
        try:
            service().messages.answer(project, chat_id, body.id, body.answer)
        except (Busy, GitError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.post("/chats/{chat_id}/setting")
    async def answer_setting(request: Request, chat_id: str, body: SettingAnswer):
        """The user decides about a change that the chat wants to make in the settings."""
        project, _ = chat_for(request, chat_id)
        try:
            service().settings.answer(project, chat_id, body.id, body.answer)
        except (Busy, GitError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.post("/chats/{chat_id}/messages/{message_id}/undo")
    async def undo_setting(request: Request, chat_id: str, message_id: int):
        """Put back what a chat changed in the settings."""
        project, chat = chat_for(request, chat_id)
        try:
            return service().settings.undo(project, chat, message_id)
        except GitError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/projects/{project_id}/messages")
    def message_rules(request: Request, project_id: str):
        """If this project and the others can write to each other, and which ones never ask any more."""
        return service().messages.shown(project_for(request, project_id))

    @router.put("/projects/{project_id}/messages")
    def switch_messages(request: Request, project_id: str, body: Switch):
        service().messages.switch(project_for(request, project_id), body.on)
        return service().messages.shown(project_for(request, project_id))

    @router.delete("/projects/{project_id}/messages/{other_id}")
    def forget_allowed_project(request: Request, project_id: str, other_id: str):
        service().messages.forget_always(project_for(request, project_id), other_id)
        return service().messages.shown(project_for(request, project_id))

    @router.post("/projects/{project_id}/suggestions")
    async def start_suggestion(request: Request, project_id: str, body: Suggestion):
        """Start one thread that the main chat proposed, or all of them."""
        project = project_for(request, project_id)
        try:
            return service().start_suggested(project, body.message_id, body.index)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/projects/{project_id}/archive")
    async def archive_project(request: Request, project_id: str, body: Switch):
        try:
            await service().archive_project(normal_project_for(request, project_id, also_archived=True), body.on)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_project(service().store.get_project(project_id))

    @router.post("/chats/{chat_id}/without-pictures")
    async def go_on_without_pictures(request: Request, chat_id: str, body: WithoutPictures):
        chat_for(request, chat_id)
        try:
            service().pictures.go_on_without(chat_id, body.id)
        except (Busy, GitError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.post("/chats/{chat_id}/pull-request")
    async def pull_request(request: Request, chat_id: str, body: PullAction):
        project, chat = chat_for(request, chat_id)
        if chat["kind"] != "thread" or not project["github_repo"]:
            raise HTTPException(400, "This thread has no pull request")
        if chat["status"] in OPEN_STATUSES:
            raise HTTPException(409, "This thread is still working, or waits for your answer")
        try:
            if body.action == "retry":
                await service().pulls.retry(project, chat_id, body.head_commit)
            else:
                await service().pulls.close(project, chat_id)
        except (Busy, GitError, GithubError) as exc:
            raise HTTPException(409, redact(str(exc))) from exc
        return show_chat(service().store.get_chat(chat_id))

    @router.get("/projects")
    async def list_projects(request: Request):
        owner = user(request)
        # After a restart the first visit makes Odysseus follow the open pull requests again.
        service().pulls.wake()
        return {"projects": [{**{key: item[key] for key in ("id", "name", "active", "working", "ready")},
                              "archived": bool(item["archived_at"])} for item in service().store.list_projects(owner)]}

    @router.get("/search")
    def search_projects(request: Request, q: str = Query(default="", max_length=200)):
        owner, text = user(request), " ".join(q.split())
        store = service().store
        found = store.search(owner, text) if text else []
        return {"results": [{**item, "text": around(item["text"], text),
                             "chat": show_chat(store.get_chat(item["chat_id"])) if item["kind"] == "thread" else None}
                            for item in found]}

    @router.put("/projects/order")
    async def order_projects(request: Request, body: ProjectOrder):
        service().store.order_projects(user(request), body.ids)
        return await list_projects(request)

    async def find_code(owner: str, text: str, branch: str) -> tuple[str, str, str]:
        """The GitHub repository when it was a link, the folder and the branch."""
        if is_link(text):
            return await get_from_github(owner, text, branch)
        from src.tool_execution import vet_workspace
        from src.workspace_paths import backend_workspace_path
        repo = vet_workspace(backend_workspace_path(text))
        if repo is None:
            raise HTTPException(400, "Odysseus cannot use this folder. In Docker the folder must be "
                                     "visible in the container, see docker/host-workspace.yml.")
        return "", repo, await asyncio.to_thread(service().git.inspect, repo)

    async def link_itself(project: dict, linked: str) -> None:
        """Connect a new code folder to its GitHub repository when that is possible."""
        if not service().store.github_login(project["owner"]):
            return
        for candidate in [linked] if linked else await repos_of(project["repo_path"], project["base_branch"]):
            try:
                await service().pulls.link(project, candidate)
                break
            except GithubError as exc:
                # The project works without pull requests too, so this only leaves a note.
                if linked:
                    service().store.update_code(project, github_note=redact(str(exc)))

    @router.post("/projects/{project_id}/folders")
    async def add_folder(request: Request, project_id: str, body: FolderAdd):
        project, store = project_for(request, project_id), service().store
        try:
            linked, repo, branch = await find_code(project["owner"], body.repo_path, body.branch)
        except (GitError, GithubError) as exc:
            raise HTTPException(400, redact(str(exc))) from exc
        if repo in [os.path.realpath(code["repo_path"]) for code in store.code_folders(project)]:
            raise HTTPException(400, "This folder is already in the project")
        code = store.add_folder(project, repo, branch)
        if not code["github_repo"]:
            await link_itself(code, linked)
        return show_project(store.get_project(project_id))

    @router.delete("/projects/{project_id}/folders/{folder}")
    async def take_folder_out(request: Request, project_id: str, folder: str):
        """The folder itself and GitHub stay as they are, and threads that work in it can finish."""
        code_for(request, project_id, folder)
        service().store.take_folder_out(folder)
        return show_project(service().store.get_project(project_id))

    async def make_project(owner: str, body: ProjectCreate) -> dict:
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Give the project a name")
        await asyncio.to_thread(check_model, owner, body.endpoint_id, body.model)
        project_id, linked = uuid.uuid4().hex, ""
        try:
            if body.repo_path.strip():
                linked, repo, branch = await find_code(owner, body.repo_path, body.branch)
            else:
                repo = os.path.join(service().store.folder, "repos", project_id)
                branch = await asyncio.to_thread(service().git.create_repo, repo)
        except (GitError, GithubError) as exc:
            raise HTTPException(400, redact(str(exc))) from exc
        project = service().store.create_project(
            owner, name, repo, branch, project_id, goal=body.goal.strip(),
            commands_ask=commands.MODE_NUMBERS[commands.APPROVE],
            main_endpoint_id=body.endpoint_id, main_model=body.model,
            thread_endpoint_id=body.endpoint_id, thread_model=body.model)
        await link_itself(project, linked)
        return service().store.get_project(project_id)

    @router.post("/projects")
    async def create_project(request: Request, body: ProjectCreate):
        project = await make_project(user(request), body)
        remember_typed(service().store, project["id"], body.goal)
        if body.goal.strip() and body.model:
            service().begin(project)
        return show_project(service().store.get_project(project["id"]))

    # The chat on the dashboard, see src/project_threads/dashboard.py

    async def dashboard_for(request: Request) -> dict:
        return await asyncio.to_thread(service().dashboard.open, user(request))

    @router.get("/dashboard")
    async def get_dashboard(request: Request):
        return {"project_id": (await dashboard_for(request))["id"]}

    @router.get("/dashboard/now")
    async def dashboard_now(request: Request):
        owner = user(request)
        service().pulls.wake()
        return await asyncio.to_thread(service().dashboard.now, owner)

    @router.post("/dashboard/answers")
    async def pass_answer_on(request: Request, body: PassedAnswer):
        asking, _ = chat_for(request, body.chat_id)
        if not body.answer.strip():
            raise HTTPException(400, "The answer is empty")
        remember_typed(service().store, asking["id"], body.answer)
        project = await dashboard_for(request)
        try:
            return service().dashboard.answered(project, body.chat_id, body.message_id, body.answer)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/dashboard/projects")
    async def create_proposed_project(request: Request, body: ProposedProject):
        """The user pressed the button below a project that the chat on the dashboard proposed."""
        project = await dashboard_for(request)
        async with making:
            try:
                message = service().dashboard.proposal(project, body.message_id)
            except Busy as exc:
                raise HTTPException(409, str(exc)) from exc
            except ToolError as exc:
                raise HTTPException(404, str(exc)) from exc
            endpoint_id, model = project["main_endpoint_id"], project["main_model"]
            if await asyncio.to_thread(models.is_cloud, endpoint_id):
                # A cloud model here is not a choice for the threads of every new project.
                endpoint_id, model = await asyncio.to_thread(service().dashboard.local_model, project["owner"])
            new = await make_project(project["owner"], ProjectCreate(
                name=body.name, goal=body.goal, repo_path=body.code, endpoint_id=endpoint_id, model=model))
            return service().dashboard.made(project, message, new, body.model_dump(exclude={"message_id"}))

    @router.get("/projects/{project_id}")
    async def get_project(request: Request, project_id: str):
        project = project_for(request, project_id)
        store = service().store
        return {"project": show_project(project), "chats": [show_chat(chat) for chat in store.list_chats(project_id)],
                "files": [show_file(item) for item in store.list_shown_files(project_id)],
                "documents": [show_document(item) for item in store.list_documents(project_id)],
                "schedules": store.list_schedules(project_id)}

    # Files that the user adds

    def show_document(item: dict) -> dict:
        return {key: item[key] for key in ("id", "name", "kind", "size", "created_at")}

    @router.post("/projects/{project_id}/documents")
    async def add_document(request: Request, project_id: str, name: str = Query(max_length=1000)):
        project_for(request, project_id)
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > library.MAX_FILE_BYTES:
                raise HTTPException(413, f"A file can be {library.MAX_FILE_BYTES // 1_000_000} MB at most")
        try:
            service().check_space()
            return show_document(await asyncio.to_thread(library.add, service().store, project_id, name, bytes(content)))
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.delete("/projects/{project_id}/documents")
    def delete_documents(request: Request, project_id: str, name: str = Query(max_length=1000)):
        project_for(request, project_id)
        return {"deleted": service().store.delete_documents(project_id, name)}

    @router.get("/documents/{document_id}")
    def get_document(request: Request, document_id: str):
        owner = user(request)
        item = service().store.get_document(document_id)
        if item is None or service().store.get_project(item["project_id"], owner) is None:
            raise HTTPException(404, "File not found")
        return FileResponse(service().store.document_path(document_id), media_type="application/octet-stream",
                            filename=item["name"].rsplit("/", 1)[-1], headers={"X-Content-Type-Options": "nosniff"})

    # Scheduled tasks

    def schedule_for(request: Request, schedule_id: int) -> dict:
        owner = user(request)
        item = service().store.get_schedule(schedule_id)
        project = service().store.get_project(item["project_id"], owner) if item else None
        if project is None:
            raise HTTPException(404, "This scheduled task does not exist")
        check_archive(request, project)
        return item

    def save_schedule(project_id: str, body: Schedule, schedule_id: int = 0) -> dict:
        if not body.task.strip():
            raise HTTPException(400, "Write what has to be done")
        if body.target.startswith(schedules.THREAD):
            chat = service().store.get_chat(body.target[len(schedules.THREAD):])
            if chat is None or chat["project_id"] != project_id or chat["kind"] != "thread":
                raise HTTPException(400, "This thread is not in this project")
        try:
            saved = service().schedules.save(project_id, schedule_id, **{**body.model_dump(), "task": body.task.strip()})
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc
        remember_typed(service().store, project_id, body.task)
        return saved

    @router.post("/projects/{project_id}/schedules")
    async def add_schedule(request: Request, project_id: str, body: Schedule):
        project_for(request, project_id)
        return save_schedule(project_id, body)

    @router.put("/schedules/{schedule_id}")
    async def change_schedule(request: Request, schedule_id: int, body: Schedule):
        return save_schedule(schedule_for(request, schedule_id)["project_id"], body, schedule_id)

    @router.patch("/schedules/{schedule_id}")
    async def switch_schedule(request: Request, schedule_id: int, body: Switch):
        try:
            return service().schedules.switch(schedule_for(request, schedule_id), body.on)
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/schedules/{schedule_id}/run")
    async def run_schedule(request: Request, schedule_id: int):
        try:
            return {"chat_id": service().schedules.run_now(schedule_for(request, schedule_id))}
        except (ToolError, Busy, GitError) as exc:
            raise HTTPException(409, f"Not started: {exc}") from exc

    @router.delete("/schedules/{schedule_id}")
    async def delete_schedule(request: Request, schedule_id: int):
        service().store.delete_schedule(schedule_for(request, schedule_id)["id"])
        return {"deleted": schedule_id}

    @router.get("/projects/{project_id}/memory")
    def get_memory(request: Request, project_id: str):
        project = project_for(request, project_id)
        return {"notes": service().store.list_notes(project_id), "skills": memory.list_skills(project)}

    def save_note(request: Request, project_id: str, text: str, replaces: Optional[int] = None) -> dict:
        project_for(request, project_id)
        try:
            return memory.save_note(service().store, project_id, text, memory.BY_USER, replaces)
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/projects/{project_id}/memory")
    def add_note(request: Request, project_id: str, body: Note):
        note = save_note(request, project_id, body.text)
        remember_typed(service().store, project_id, body.text)
        return note

    @router.put("/projects/{project_id}/memory/{note_id}")
    def change_note(request: Request, project_id: str, note_id: int, body: Note):
        return save_note(request, project_id, body.text, note_id)

    @router.delete("/projects/{project_id}/memory/{note_id}")
    def delete_note(request: Request, project_id: str, note_id: int):
        project_for(request, project_id)
        service().store.delete_note(project_id, note_id)
        return {"deleted": note_id}

    @router.put("/projects/{project_id}/skills")
    def choose_skill(request: Request, project_id: str, body: SkillChoice):
        project = project_for(request, project_id)
        chosen = set(memory.chosen_skills(project)) - {body.name}
        if body.on:
            if body.name not in [skill["name"] for skill in memory.list_skills(project)]:
                raise HTTPException(404, "This skill does not exist")
            chosen.add(body.name)
        service().store.update_project(project_id, skills=json.dumps(sorted(chosen)))
        return {"skills": sorted(chosen)}

    @router.get("/projects/{project_id}/usage")
    def get_usage(request: Request, project_id: str):
        project_for(request, project_id)
        return {"usage": service().store.usage(project_id)}

    def shown_file_for(request: Request, file_id: str) -> tuple[dict, str]:
        owner = user(request)
        item = service().store.get_shown_file(file_id)
        if item is None or service().store.get_project(item["project_id"], owner) is None:
            raise HTTPException(404, "File not found")
        path = service().store.shown_path(item["id"])
        if not os.path.isfile(path):
            raise HTTPException(404, "File not found")
        return item, path

    @router.get("/files/{file_id}")
    def get_file(request: Request, file_id: str):
        item, path = shown_file_for(request, file_id)
        # Always a download. The browser window decides how to show it, so a page never runs on this address.
        return FileResponse(path, media_type="application/octet-stream", filename=item["name"],
                            headers={"X-Content-Type-Options": "nosniff"})

    # The security middleware sets no rules on /api/tools/.../render, so this page brings its own: it has no address of its
    # own, no cookies and no network. It runs its own scripts only after the user pressed a button for that, because a script
    # can still send something out with WebRTC. A page of a thread that can know a key never runs them.
    @pages.get("/api/tools/project-pages/{file_id}/render")
    def show_page(request: Request, file_id: str, scripts: bool = False):
        item, path = shown_file_for(request, file_id)
        if item["kind"] != "page":
            raise HTTPException(404, "File not found")
        chat = service().store.get_chat(item["chat_id"]) if scripts else None
        if scripts and (chat is None or chat["home_since"]):
            raise HTTPException(403, "This page runs no scripts, because its thread used your home network and keys")
        return FileResponse(path, media_type="text/html; charset=utf-8", headers={
            "Content-Security-Policy": ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; " if scripts
                                        else "sandbox; default-src 'none'; ") +
                                       "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
                                       "media-src data: blob:; form-action 'none'; base-uri 'none'; "
                                       "frame-ancestors 'self'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    @router.patch("/projects/{project_id}")
    async def update_project(request: Request, project_id: str, body: ProjectUpdate):
        project = project_for(request, project_id, also_archived=set(body.model_fields_set) == {"name"})
        fields = {key: value.strip() for key, value in body.model_dump(exclude_none=True).items()}
        if fields.get("name") == "":
            raise HTTPException(400, "Give the project a name")
        for kind in ("main", "thread", "checker"):
            if kind == "checker" and fields.get("checker_model") == done_check.OFF:
                fields["checker_endpoint_id"] = ""
                continue
            keys = (f"{kind}_endpoint_id", f"{kind}_model")
            if any(key in fields for key in keys):
                await asyncio.to_thread(
                    check_model, project["owner"], *(fields.get(key, project[key]) for key in keys))
        service().store.update_project(project_id, **fields)
        return show_project(service().store.get_project(project_id))

    @router.delete("/projects/{project_id}")
    async def delete_project(request: Request, project_id: str):
        try:
            await service().delete_project(normal_project_for(request, project_id, also_archived=True))
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"deleted": project_id}

    @router.post("/projects/{project_id}/threads")
    async def create_thread(request: Request, project_id: str, body: ThreadCreate):
        project = normal_project_for(request, project_id)
        await asyncio.to_thread(check_model, project["owner"], body.endpoint_id, body.model)
        pictures = [picture.read() for picture in body.pictures]
        remember_typed(service().store, project_id, body.task)
        try:
            return show_chat(service().start_thread(
                project, body.title, body.task, body.endpoint_id, body.model, pictures, folder=body.folder))
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/projects/{project_id}/moved")
    async def move_chat(request: Request, project_id: str, body: MovedChat):
        """Copy a normal chat to a new thread. The page then puts the chat itself in the archive."""
        from src import agent_runs
        project = normal_project_for(request, project_id)
        owner, session_id = project["owner"], body.session_id
        title = await asyncio.to_thread(normal_chat.find, session_id, owner)
        if title is None:
            raise HTTPException(404, "This chat is not there any more")
        if agent_runs.is_active(session_id):
            raise HTTPException(409, "This chat is still answering. Wait until it is done.")
        messages = normal_chat.read(session_id, owner, getattr(request.app.state, "upload_handler", None))
        try:
            return show_chat(await asyncio.to_thread(service().move_here, project, title, messages, body.folder))
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get("/projects/{project_id}/log")
    def get_log(request: Request, project_id: str, chat_id: str = "", limit: int = 200):
        project_for(request, project_id)
        return {"events": service().store.list_log(project_id, chat_id, max(1, min(limit, 1000)))}

    @router.patch("/chats/{chat_id}")
    async def update_chat(request: Request, chat_id: str, body: ChatUpdate):
        project, chat = chat_for(request, chat_id)
        store = service().store
        if chat["kind"] != "thread" and (body.title is not None or body.resolved is not None or body.home_always is not None):
            raise HTTPException(400, "This is only for threads")
        if body.home_always is not None:
            try:
                service().commands.set_home_always(chat_id, body.home_always)
            except GitError as exc:
                raise HTTPException(400, str(exc)) from exc
        if body.endpoint_id is not None and body.model is not None:
            await asyncio.to_thread(check_model, project["owner"], body.endpoint_id, body.model)
            store.mark_chat(chat_id, endpoint_id=body.endpoint_id, model=body.model)
        if body.thinking is not None and chat["kind"] == "thread":
            store.mark_chat(chat_id, thinking=body.thinking)
        if body.title is not None:
            title = " ".join(body.title.split())
            if not title:
                raise HTTPException(400, "Give the thread a name")
            store.mark_chat(chat_id, title=title)
        if body.resolved is not None:
            try:
                service().resolve_thread(chat_id, body.resolved)
            except Busy as exc:
                raise HTTPException(409, str(exc)) from exc
        return show_chat(store.get_chat(chat_id))

    @router.delete("/chats/{chat_id}")
    async def delete_thread(request: Request, chat_id: str):
        project, chat = chat_for(request, chat_id)
        if chat["kind"] != "thread":
            raise HTTPException(400, "Only a thread can be deleted")
        try:
            await service().delete_thread(project, chat_id)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"deleted": chat_id}

    @router.get("/chats/{chat_id}/messages")
    async def get_messages(request: Request, chat_id: str, after: int = 0):
        _, chat = chat_for(request, chat_id)
        if chat["kind"] == "thread":
            laptop_news.looked_at(chat_id)
        live = service().live.get(chat_id)
        messages = service().store.list_messages(chat_id, after)
        for message in messages:
            message["meta"].pop("reasoning", None)  # only for the model, and it can be long
        return {"messages": messages, "chat": show_chat(chat),
                "text": live["text"] if live else ""}

    @router.post("/chats/{chat_id}/messages")
    async def send_message(request: Request, chat_id: str, body: Message):
        project, _ = chat_for(request, chat_id)
        if not body.text.strip() and not body.pictures:
            raise HTTPException(400, "The message is empty")
        pictures = [picture.read() for picture in body.pictures]
        remember_typed(service().store, project["id"], body.text)
        if body.zone and body.zone != project["zone"] and schedules.is_zone(body.zone):
            service().store.update_project(project["id"], zone=body.zone)
        try:
            return service().tell(chat_id, body.text.strip(), pictures=pictures) or {"waiting": True}
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/chats/{chat_id}/answer")
    async def answer_question(request: Request, chat_id: str, body: Answer):
        chat_for(request, chat_id)
        try:
            return service().answer(chat_id, body.message_id, body.option)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/chats/{chat_id}/stop")
    async def stop_chat(request: Request, chat_id: str):
        chat_for(request, chat_id)
        await service().stop(chat_id)
        return show_chat(service().store.get_chat(chat_id))

    @router.get("/chats/{chat_id}/timing")
    def get_timing(request: Request, chat_id: str):
        return timing.summary(service().store.timing(chat_for(request, chat_id)[1]["id"]))

    @router.get("/chats/{chat_id}/proof/{number}")
    async def get_proof(request: Request, chat_id: str, number: int):
        proof = done_check.proof_of(chat_for(request, chat_id)[1], number)
        if proof is None:
            raise HTTPException(404, "There is no proof of this point yet")
        return {key: proof[key] for key in ("command", "ok", "why", "output", "before")}

    @router.get("/chats/{chat_id}/changes")
    async def get_changes(request: Request, chat_id: str):
        _, chat = chat_for(request, chat_id)
        try:
            return await service().changes(chat)
        except GitError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/chats/{chat_id}/merge")
    async def merge_chat(request: Request, chat_id: str, body: Merge):
        project, chat = chat_for(request, chat_id)
        if chat["kind"] != "thread":
            raise HTTPException(400, "Only a thread can be merged")
        try:
            return {"commit": await service().merge(project, chat_id, body.head_commit)}
        except MergeConflict as exc:
            raise HTTPException(409, f"Nothing was merged. The same lines changed in {', '.join(exc.files)}.") from exc
        except (Busy, GitError, GithubError) as exc:
            raise HTTPException(409, redact(str(exc))) from exc

    # The exam on own tasks, on the screen under Second brain, Progress

    @router.get("/exam")
    async def get_exam(request: Request):
        owner = user(request)
        store = await asyncio.to_thread(used_store)
        state = await asyncio.to_thread(exam.state)
        local = [item["model"] for item in await asyncio.to_thread(models.list_models, owner) if item["where"] == models.LOCAL]
        used = [project["thread_model"] for project in store.all_projects()] if store else []
        last = (state.get("about") or {}).get("model")
        return {"exam": exam_view.shown(state, time.time()), "basis": basis.in_use(store.folder).name if store else basis.NOW.name,
                "models": list(dict.fromkeys(local)), "model": next((name for name in (last, *used, *local) if name in local), ""),
                "rounds": ROUNDS, "max_rounds": MAX_ROUNDS, "has_projects": bool(used)}

    @router.post("/exam")
    async def change_exam(request: Request, body: ExamOrder):
        user(request)
        await exam.do(body.do, body.rounds, body.model, body.again)
        return {"ok": True}

    @router.put("/exam/basis")
    async def choose_basis(request: Request, body: BasisChoice):
        user(request)
        store = await asyncio.to_thread(used_store)
        if store is None:
            raise HTTPException(409, "Make a project in Projects first")
        await asyncio.to_thread(basis.use, store.folder, body.basis)
        return {"basis": body.basis}

    @router.get("/exam/runs/{task}/{name}/{number}")
    async def get_exam_run(request: Request, task: str, name: str, number: int):
        user(request)
        kept = await asyncio.to_thread(exam.kept, task, name, number)
        if kept is None:
            raise HTTPException(404, "There is nothing to read about this run")
        return exam_view.run_shown(kept)

    async def stop_running_work() -> None:
        await exam.stop(8)
        if "runner" in created:
            await created["runner"].shutdown()

    both = APIRouter()
    both.include_router(router)
    both.include_router(pages)
    both.stop_running_work = stop_running_work
    both.runner = service
    both.laptop_news = laptop_news
    both.watch_exam = exam.watch
    both.used_store = used_store
    both.when_made = wishes.append
    both.watch_schedules = lambda: schedules.watch(lambda: service() if used_store() else None)
    return both
