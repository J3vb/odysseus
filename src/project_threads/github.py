"""The few GitHub calls that projects need. The key stays in this class and never reaches a model."""
from __future__ import annotations

import base64
import re
from typing import Any, Optional
from urllib.parse import quote

import httpx

API = "https://api.github.com"
_TIMEOUT_S = 30
_MAX_LOG_BYTES = 20_000_000
_MERGED_TO_CHECK = 10
_GOOD = frozenset({"success", "neutral", "skipped"})
# People who belong to the repository. On a public one everybody can write a comment.
_TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_ORDER = ("red", "wait", "ok", "skip")


class GithubError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def clean_repo(text: str) -> str:
    """Accept owner/name and the address of a repository, also the one that git uses."""
    name = re.sub(r"^(?:(?:https?|ssh)://)?(?:[^/@\s]*@)?(?:www\.)?github\.com[:/]", "", text.strip())
    name = re.sub(r"(?:\.git)?/*$", "", name)
    if not _REPO.fullmatch(name):
        raise GithubError("Write the repository as owner/name")
    return name


class Github:
    def __init__(self, key: str, repo: str = "", api: str = API,
                 transport: Optional[httpx.BaseTransport] = None) -> None:
        self.repo = repo
        self.git_url = f"https://github.com/{repo}.git"
        self._key = key
        self._api = api
        self._transport = transport

    def __repr__(self) -> str:
        return f"Github({self.repo})"

    def git_config(self) -> dict[str, str]:
        """Sign git in through its environment, so the key is not in the command or in a file."""
        if not self._key:
            return {}
        login = base64.b64encode(f"x-access-token:{self._key}".encode()).decode()
        return {"http.https://github.com/.extraheader": f"Authorization: Basic {login}"}

    def _send(self, method: str, path: str, **options: Any) -> httpx.Response:
        try:
            with httpx.Client(timeout=_TIMEOUT_S, transport=self._transport, follow_redirects=method == "GET") as client:
                response = client.request(method, self._api + path, headers={
                    "Authorization": f"Bearer {self._key}", "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "odysseus-projects"}, **options)
        except httpx.HTTPError as exc:
            raise GithubError("GitHub could not be reached") from exc
        if response.is_success:
            return response
        try:
            detail = str(response.json().get("message") or "")
        except (ValueError, AttributeError):
            detail = ""
        limited = response.headers.get("x-ratelimit-remaining") == "0" or response.status_code == 429
        if limited:
            text = "GitHub asks to wait a while, there were too many requests"
        elif response.status_code == 401:
            text = "GitHub no longer accepts the login. Sign in again in the settings of Odysseus, under Integrations"
        elif response.status_code == 403:
            text = f"The GitHub login may not do this: {detail}"
        else:
            text = f"GitHub answered {response.status_code}: {detail}"
        raise GithubError(text, 429 if limited else response.status_code)

    def _json(self, method: str, path: str, **options: Any) -> Any:
        try:
            return self._send(method, path, **options).json()
        except ValueError as exc:
            raise GithubError("GitHub gave an answer that is not readable") from exc

    def login(self) -> str:
        return self._json("GET", "/user")["login"]

    def repositories(self) -> list[str]:
        """Repositories the user may write to, last used first."""
        found = self._json("GET", "/user/repos", params={"per_page": 100, "sort": "pushed"})
        return [item["full_name"] for item in found if (item.get("permissions") or {}).get("push")]

    def repository(self) -> dict:
        try:
            return self._json("GET", f"/repos/{self.repo}")
        except GithubError as exc:
            if exc.status == 404:
                raise GithubError(f"{self.repo} was not found, or this login may not see it", 404) from exc
            raise

    def branch_head(self, branch: str) -> str:
        """The newest commit, or '' when GitHub does not have the branch."""
        try:
            return self._json("GET", f"/repos/{self.repo}/git/ref/heads/{quote(branch)}")["object"]["sha"]
        except GithubError as exc:
            if exc.status == 404:
                return ""
            raise

    def pull(self, number: int) -> dict:
        return self._json("GET", f"/repos/{self.repo}/pulls/{number}")

    def comments(self, number: int, after: str) -> list[dict]:
        """What people of this repository wrote on a pull request after a moment, oldest first: {at, author, where, text}."""
        found = []
        for path, moment in ((f"issues/{number}/comments", "created_at"), (f"pulls/{number}/comments", "created_at"),
                             (f"pulls/{number}/reviews", "submitted_at")):
            # Reviews do not know since, and give the oldest first.
            for page in range(1, 11):
                items = self._json("GET", f"/repos/{self.repo}/{path}", params={
                    "per_page": 100, "page": page, **({"since": after} if after and moment == "created_at" else {})})
                for item in items:
                    user, text = item.get("user") or {}, (item.get("body") or "").strip()
                    if text and (item.get(moment) or "") > after and user.get("type") == "User" and item.get("author_association") in _TRUSTED:
                        line = item.get("line") or item.get("original_line")
                        found.append({"at": item[moment], "author": user["login"], "text": text,
                                      "where": f"{item['path']}{f' line {line}' if line else ''}" if item.get("path") else ""})
                if len(items) < 100:
                    break
        return sorted(found, key=lambda item: item["at"])

    def open_pull(self, branch: str, base: str, title: str, body: str) -> dict:
        owner = self.repo.split("/")[0]
        known = self._json("GET", f"/repos/{self.repo}/pulls",
                           params={"head": f"{owner}:{branch}", "base": base, "state": "open"})
        if known:
            return known[0]
        return self._json("POST", f"/repos/{self.repo}/pulls",
                          json={"head": branch, "base": base, "title": title, "body": body})

    def close_pull(self, number: int) -> None:
        self._json("PATCH", f"/repos/{self.repo}/pulls/{number}", json={"state": "closed"})

    def merge(self, number: int, head: str, title: str) -> str:
        """Merge exactly this commit. GitHub refuses when the pull request has another one by now."""
        return self._json("PUT", f"/repos/{self.repo}/pulls/{number}/merge",
                          json={"sha": head, "merge_method": "merge", "commit_title": title})["sha"]

    def merged_heads(self, base: str) -> list[str]:
        """The commits of the pull requests that were merged last, newest first."""
        pulls = self._json("GET", f"/repos/{self.repo}/pulls", params={
            "state": "closed", "base": base, "sort": "updated", "direction": "desc", "per_page": 20})
        merged = [item for item in pulls if item.get("merged_at")]
        merged.sort(key=lambda item: item["merged_at"], reverse=True)
        return [item["head"]["sha"] for item in merged[:_MERGED_TO_CHECK]]

    def checks(self, head: str, known_jobs: Optional[dict] = None) -> list[dict]:
        """Every test of one commit, as {name, state, note, jobs}. A matrix counts as one test."""
        known_jobs = {} if known_jobs is None else known_jobs
        runs: dict[tuple, dict] = {}
        for run in self._json("GET", f"/repos/{self.repo}/actions/runs",
                              params={"head_sha": head, "per_page": 100})["workflow_runs"]:
            key = (run["workflow_id"], run["event"])
            if key not in runs or run["run_number"] > runs[key]["run_number"]:
                runs[key] = run
        found: dict[str, list[tuple[str, int]]] = {}
        for run in runs.values():
            stamp = (run["id"], run["updated_at"], run["status"])
            jobs = known_jobs.get(stamp)
            if jobs is None:
                jobs = self._json("GET", f"/repos/{self.repo}/actions/runs/{run['id']}/jobs",
                                  params={"per_page": 100})["jobs"]
                if run["status"] == "completed":
                    known_jobs[stamp] = jobs
            if not jobs:
                found.setdefault(run["name"], []).append((_state(run), 0))
            short = [re.sub(r" \([^()]*\)$", "", job["name"]) for job in jobs]
            for job, name in zip(jobs, short):
                found.setdefault(name if short.count(name) > 1 else job["name"], []).append((_state(job), job["id"]))
        checks = []
        for name, results in sorted(found.items(), key=lambda item: item[0].casefold()):
            states = [state for state, _ in results]
            state = next(item for item in _ORDER if item in states)
            note = f"{states.count(state)} of {len(states)}" if len(states) > 1 and state in ("red", "wait") else ""
            checks.append({"name": name, "state": state, "note": note,
                           "jobs": [job for result, job in results if result == "red" and job]})
        return checks

    def job_log(self, job_id: int) -> str:
        return self._send("GET", f"/repos/{self.repo}/actions/jobs/{job_id}/logs").content[-_MAX_LOG_BYTES:].decode(
            "utf-8", "replace")


def _state(item: dict) -> str:
    if item["status"] != "completed":
        # A run that waits for approval on GitHub does not start by itself.
        return "red" if item["status"] == "action_required" else "wait"
    if item["conclusion"] == "skipped":
        return "skip"
    return "ok" if item["conclusion"] in _GOOD else "red"


def shorten_log(log: str, limit: int = 6000) -> tuple[str, str]:
    """The part of a job log that tells what went wrong: a long version for the thread, a few lines for the user."""
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", line)).rstrip()
             for line in log.splitlines()]
    end = next((index for index, line in enumerate(lines) if line.startswith("##[error]Process completed")), len(lines))
    lines = lines[:end] or lines
    failures = next((index for index, line in enumerate(lines) if re.fullmatch(r"=+ (FAILURES|ERRORS) =+", line)), None)
    part = "\n".join(lines[failures:] if failures is not None else lines[-120:]).strip()
    if len(part) > limit:
        part = part[:limit // 2] + "\n[...]\n" + part[-limit // 2:]
    named = [line for line in lines if re.match(r"(FAILED|ERROR) |##\[error\]|E {2,}|\S+Error: ", line)]
    summary = [line for line in named if line.startswith(("FAILED", "ERROR"))] or named or lines[-8:]
    return part, "\n".join(line.replace("##[error]", "")[:300] for line in summary[:8]).strip()
