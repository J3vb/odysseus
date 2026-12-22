"""Git work for project threads. Only this module runs git, never the model."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

_TIMEOUT_S = 300
_MAX_DIFF_CHARS = 400_000

_GLOBAL_CONFIG = """[safe]
\tdirectory = *
[user]
\tname = Odysseus
\temail = odysseus@localhost
"""

# Given on every call, because a setting in the repository itself would
# otherwise win and could start a program.
_FORCED = (
    "-c", f"core.hooksPath={os.devnull}",
    "-c", "core.fsmonitor=false",
    "-c", "commit.gpgsign=false",
    "-c", "merge.verifySignatures=false",
    "-c", "gc.auto=0",
)


class GitError(RuntimeError):
    pass


class MergeConflict(GitError):
    def __init__(self, files: list[str]) -> None:
        self.files = files
        super().__init__("Conflict in: " + ", ".join(files))


class Git:
    def __init__(self, folder: str) -> None:
        os.makedirs(folder, exist_ok=True)
        config = os.path.join(folder, "gitconfig")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(_GLOBAL_CONFIG)
        self._env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": folder,
            "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_GLOBAL": config,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
        }
        if os.name == "nt":
            self._env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")

    def run(self, cwd: str, *args: str, ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        try:
            result = subprocess.run(
                ["git", *_FORCED, *args], cwd=cwd, env=self._env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT_S)
        except FileNotFoundError as exc:
            raise GitError("Git or the folder was not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {' '.join(args)[:80]} took longer than {_TIMEOUT_S} seconds") from exc
        if result.returncode not in ok_codes:
            detail = (result.stderr or result.stdout).strip()[-1000:]
            raise GitError(f"git {' '.join(args)[:80]} failed: {detail or result.returncode}")
        return result

    def out(self, cwd: str, *args: str) -> str:
        return self.run(cwd, *args).stdout.strip()

    def create_repo(self, folder: str) -> str:
        os.makedirs(folder)
        self.run(folder, "init", "-q", "-b", "main")
        self.run(folder, "commit", "-q", "--allow-empty", "-m", "Start of the project")
        return "main"

    def inspect(self, folder: str) -> str:
        """Check that this is the top folder of a repository and return its branch."""
        try:
            top = self.out(folder, "rev-parse", "--show-toplevel")
        except GitError as exc:
            raise GitError("This folder is not a git repository") from exc
        if os.path.realpath(top) != os.path.realpath(folder):
            raise GitError(f"Choose the top folder of the repository: {top}")
        branch = self.run(folder, "symbolic-ref", "-q", "--short", "HEAD", ok_codes=(0, 1)).stdout.strip()
        if not branch:
            raise GitError("The repository is not on a branch")
        self.head(folder, branch)
        return branch

    def head(self, folder: str, branch: str = "") -> str:
        ref = f"refs/heads/{branch}" if branch else "HEAD"
        try:
            return self.out(folder, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
        except GitError as exc:
            raise GitError(f"Branch {branch or 'HEAD'} has no commits") from exc

    def clone_for_thread(self, repo: str, base_branch: str, target: str, branch: str) -> str:
        """Make a separate copy. Returns the commit it starts from."""
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        temporary = os.path.join(parent, f".clone-{uuid.uuid4().hex}")
        try:
            self.run(parent, "clone", "-q", "--no-hardlinks", "--single-branch", "--no-tags",
                     "--branch", base_branch, "--", repo, temporary)
            self.run(temporary, "remote", "remove", "origin")
            self.run(temporary, "checkout", "-q", "-b", branch)
            start = self.head(temporary)
            os.rename(temporary, target)
            return start
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def commit_all(self, clone: str, message: str) -> str:
        """Commit everything that changed. Returns the commit, or '' without changes."""
        self.run(clone, "add", "-A")
        if self.run(clone, "diff", "--cached", "--quiet", ok_codes=(0, 1)).returncode == 0:
            return ""
        self.run(clone, "commit", "-q", "-m", message)
        return self.head(clone)

    def is_ignored(self, clone: str, path: str) -> bool:
        return self.run(clone, "--no-literal-pathspecs", "check-ignore", "-q", "--", f"./{path}",
                        ok_codes=(0, 1)).returncode == 0

    def changed_files(self, clone: str, base_commit: str, head: str) -> list[dict]:
        files = []
        for line in self.out(clone, "diff", "--no-ext-diff", "--no-renames", "--numstat",
                             base_commit, head).splitlines():
            added, removed, name = line.split("\t", 2)
            files.append({"path": name, "added": added, "removed": removed})
        return files

    def count_changes(self, clone: str, base_commit: str, head: str) -> str:
        """Files, added lines and removed lines as '2 64 3', or '' without changes."""
        files = self.changed_files(clone, base_commit, head)
        # git writes a dash instead of a number for a file that is not text
        added, removed = (sum(int(item[key]) for item in files if item[key].isdigit()) for key in ("added", "removed"))
        return f"{len(files)} {added} {removed}" if files else ""

    def changes(self, clone: str, base_commit: str) -> dict:
        head = self.head(clone)
        spec = (base_commit, head)
        files = self.changed_files(clone, *spec)
        diff = self.run(clone, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", *spec).stdout
        return {"head_commit": head, "files": files, "diff": diff[:_MAX_DIFF_CHARS],
                "truncated": len(diff) > _MAX_DIFF_CHARS}

    def _checked_out_in(self, repo: str, branch: str) -> list[str]:
        folders, current = [], ""
        for line in self.out(repo, "worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                current = line[9:]
            elif line == f"branch refs/heads/{branch}":
                folders.append(current)
        return folders

    def _checkout_options(self, repo: str) -> tuple[str, ...]:
        """A Windows checkout has CRLF files that look changed from inside a container."""
        for options in ((), ("-c", "core.autocrlf=true")):
            if not self.out(repo, *options, "status", "--porcelain", "--untracked-files=no"):
                return options
        raise GitError("Your code folder has changes that are not committed. Commit them first, then merge again.")

    def merge(self, repo: str, base_branch: str, clone: str, branch: str,
              expected_head: str, message: str) -> str:
        """Merge exactly expected_head into the base branch, or change nothing."""
        if not re.fullmatch(r"[0-9a-f]{40,64}", expected_head or "") or self.head(clone) != expected_head:
            raise GitError("The thread changed after you looked at it. Check the changes again.")
        temporary_ref = f"refs/odysseus/{uuid.uuid4().hex}"
        self.run(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--",
                 clone, f"refs/heads/{branch}:{temporary_ref}")
        try:
            if self.out(repo, "rev-parse", temporary_ref) != expected_head:
                raise GitError("The thread changed after you looked at it. Check the changes again.")
            base = self.head(repo, base_branch)
            if self.run(repo, "merge-base", "--is-ancestor", expected_head, base, ok_codes=(0, 1)).returncode == 0:
                return base
            attempt = self.run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                               base, expected_head, ok_codes=(0, 1))
            tree, *conflicts = attempt.stdout.strip().splitlines()
            if attempt.returncode:
                raise MergeConflict(sorted(set(filter(None, conflicts))))

            folders = self._checked_out_in(repo, base_branch)
            if not folders:
                commit = self.out(repo, "commit-tree", tree, "-p", base, "-p", expected_head, "-m", message)
                self.run(repo, "update-ref", f"refs/heads/{base_branch}", commit, base)
                return commit
            if [os.path.realpath(folder) for folder in folders] != [os.path.realpath(repo)]:
                raise GitError(f"Branch {base_branch} is open in another folder: {folders[0]}")
            options = self._checkout_options(repo)
            try:
                self.run(repo, *options, "merge", "-q", "--no-ff", "--no-edit", "-m", message, expected_head)
            except GitError:
                self.run(repo, *options, "merge", "--abort", ok_codes=(0, 128))
                raise
            return self.head(repo, base_branch)
        finally:
            self.run(repo, "update-ref", "-d", temporary_ref, ok_codes=(0, 1, 128))
