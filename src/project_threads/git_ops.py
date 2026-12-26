"""Git work for project threads. Only this module runs git, never the model."""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import uuid
from typing import Optional

_TIMEOUT_S = 300
_MAX_DIFF_CHARS = 400_000

# What a command makes on the way and nobody wants in the result, also when the project has no .gitignore for it.
_LEFT_OUT = ("node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/")
_SHOWN_COMMITS = 20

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
    "-c", "core.quotepath=false",
)
# For the calls that sign in to GitHub: nothing in a repository may send the key elsewhere.
_NETWORK = (
    "-c", "http.sslVerify=true",
    "-c", "http.followRedirects=false",
    "-c", "credential.helper=",
)
_PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "GIT_SSL_CAINFO")


class GitError(RuntimeError):
    pass


def remove_folder(path: str) -> None:
    """Also a folder in which a command took away the right to write."""
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
        return
    shutil.rmtree(path, ignore_errors=True)
    if os.path.isdir(path):
        os.chmod(path, 0o700)
        for folder, names, _ in os.walk(path):
            for name in names:
                if not os.path.islink(os.path.join(folder, name)):
                    os.chmod(os.path.join(folder, name), 0o700)
        shutil.rmtree(path, ignore_errors=True)


class OutOfStep(GitError):
    """The code folder has work that GitHub does not have. The user can solve this in the project."""

    is_ahead = False  # it also has everything that GitHub has


class MergeConflict(GitError):
    def __init__(self, files: list[str]) -> None:
        self.files = files
        super().__init__("Conflict in: " + ", ".join(files))


class Git:
    def __init__(self, folder: str) -> None:
        os.makedirs(folder, exist_ok=True)
        self._folder = folder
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

    def git_folder(self, folder: str) -> str:
        """Where the git data of a thread's copy is, or '' for every other folder.

        A command of the thread can change everything in the copy. Git settings in there could start a program,
        so the real git data is somewhere else and the .git in the copy is never used here, see show_git.
        """
        for own in {os.path.abspath(self._folder), os.path.realpath(self._folder)}:
            parts = os.path.relpath(os.path.abspath(folder), own).split(os.sep)
            if len(parts) == 4 and parts[0] == "threads" and parts[3] == "repo":
                return os.path.join(own, "gits", parts[2])
        return ""

    def _own_git(self, cwd: str) -> dict[str, str]:
        own = self.git_folder(cwd)
        if not own:
            return {}
        inside = os.path.join(cwd, ".git")
        if not os.path.isdir(own) and os.path.isdir(inside) and not os.path.islink(inside):
            # A copy from before threads could run commands, so nothing touched its git data yet.
            self._take_git(inside, own)
        return {"GIT_DIR": own, "GIT_WORK_TREE": os.path.abspath(cwd)}

    @staticmethod
    def _take_git(inside: str, own: str) -> None:
        os.makedirs(os.path.dirname(own), mode=0o700, exist_ok=True)
        os.makedirs(os.path.join(inside, "info"), exist_ok=True)
        with open(os.path.join(inside, "info", "exclude"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(_LEFT_OUT) + "\n")
        os.rename(inside, own)

    def run(self, cwd: str, *args: str, ok_codes: tuple[int, ...] = (0,),
            extra_env: Optional[dict[str, str]] = None) -> subprocess.CompletedProcess:
        try:
            env = {**self._env, **self._own_git(cwd), **(extra_env or {})}
            result = subprocess.run(
                ["git", *_FORCED, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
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

    def text_at(self, repo: str, commit: str, name: str) -> str:
        """A text file as it is in one commit, or '' when that commit does not have it."""
        return self.run(repo, "show", f"{commit}:{name}", ok_codes=(0, 128)).stdout

    def unlock(self, clone: str) -> None:
        """Take away the lock of a git that was killed halfway. Only for a copy in which nothing runs."""
        with contextlib.suppress(OSError):
            os.remove(os.path.join(self.git_folder(clone) or os.path.join(clone, ".git"), "index.lock"))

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
            own = self.git_folder(target)
            if own:
                remove_folder(own)
                self._take_git(os.path.join(temporary, ".git"), own)
            os.rename(temporary, target)
            return start
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def start_from(self, clone: str, commit: str) -> None:
        """Move a new copy, in which nothing is done yet, to another commit."""
        self.run(clone, "reset", "-q", "--hard", commit)

    def last_change(self, repo: str, branch: str) -> str:
        return self.out(repo, "log", "-1", "--format=%cs", f"refs/heads/{branch}")

    def show_git(self, clone: str, base_commit: str) -> None:
        """Put a small git folder in a thread's copy, for its own commands to use and to change.

        Its last commit is where the thread started, so git diff shows all work of the thread.
        """
        own, inside = self.git_folder(clone), os.path.join(clone, ".git")
        note = os.path.join(own, "odysseus-shown")
        try:
            with open(note, encoding="ascii") as handle:
                if handle.read() == base_commit and os.path.isdir(inside):
                    return
        except FileNotFoundError:
            pass
        branch = self.out(clone, "symbolic-ref", "--short", "HEAD")
        self.run(clone, "update-ref", "refs/odysseus/shown", base_commit)
        remove_folder(inside)
        temporary = f"{own}.shown"
        remove_folder(temporary)
        here = {"GIT_DIR": temporary, "GIT_WORK_TREE": os.path.abspath(clone)}
        try:
            self.run(self._folder, "init", "-q", "-b", branch, extra_env=here)
            self.run(self._folder, "fetch", "-q", "--no-tags", "--depth", str(_SHOWN_COMMITS), "--update-head-ok", "--",
                     f"file://{own}", f"refs/odysseus/shown:refs/heads/{branch}", extra_env=here)
            self.run(self._folder, "config", "--unset", "core.worktree", ok_codes=(0, 5), extra_env=here)
            self.run(self._folder, "read-tree", "HEAD", extra_env=here)
            os.makedirs(os.path.join(temporary, "info"), exist_ok=True)
            shutil.copyfile(os.path.join(own, "info", "exclude"), os.path.join(temporary, "info", "exclude"))
            os.rename(temporary, inside)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        with open(note, "w", encoding="ascii") as handle:
            handle.write(base_commit)

    def branches(self, url: str, config: dict[str, str]) -> tuple[list[str], str]:
        """The branches of a repository on GitHub and the one it opens with."""
        names, first = [], ""
        for line in self._online(self._env["HOME"], url, config, "ls-remote", "--symref", "--", url,
                                 "HEAD", "refs/heads/*").stdout.splitlines():
            value, _, ref = line.partition("\t")
            if value.startswith("ref: refs/heads/") and ref == "HEAD":
                first = value.removeprefix("ref: refs/heads/")
            elif ref.startswith("refs/heads/"):
                names.append(ref.removeprefix("refs/heads/"))
        return names, first

    def remotes(self, folder: str, branch: str = "") -> list[str]:
        """The addresses that this repository knows. The one of this branch comes first, then origin."""
        lines = self.run(folder, "config", "--get-regexp", r"^remote\..*\.url$", ok_codes=(0, 1)).stdout.splitlines()
        known = [(key.removeprefix("remote.").removesuffix(".url"), url)
                 for key, _, url in (line.partition(" ") for line in lines) if url]
        own = self.run(folder, "config", "--get", f"branch.{branch}.remote", ok_codes=(0, 1)).stdout.strip() if branch else ""
        return [url for _, url in sorted(known, key=lambda item: (item[0] != own, item[0] != "origin"))]

    def is_empty(self, folder: str) -> bool:
        """No code in it yet, only the first commit that create_repo makes."""
        return set(os.listdir(folder)) <= {".git"} and not self.out(folder, "ls-tree", "HEAD")

    def share_history(self, folder: str, one: str, other: str) -> bool:
        return self.run(folder, "merge-base", one, other, ok_codes=(0, 1)).returncode == 0

    def clone_from_github(self, url: str, config: dict[str, str], branch: str, target: str) -> None:
        parent = os.path.dirname(target)
        temporary = os.path.join(parent, f".clone-{uuid.uuid4().hex}")
        try:
            self._online(parent, url, config, "clone", "-q", "--no-recurse-submodules", "--branch", branch, "--", url, temporary)
            os.rename(temporary, target)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def commit_all(self, clone: str, message: str) -> str:
        """Commit everything that changed. Returns the commit, or '' without changes."""
        # Git would look in a repository inside the copy with the settings of that repository, and those can start
        # a program. So the known ones are skipped, and new ones are left out of the result.
        known = self._repositories_inside(clone)
        if known:
            self.run(clone, "update-index", "--skip-worktree", "--", *known)
        self.run(clone, "add", "-A")
        new = [path for path in self._repositories_inside(clone) if path not in known]
        if new:
            self.run(clone, "update-index", "--force-remove", "--", *new)
        if self.run(clone, "diff", "--cached", "--quiet", ok_codes=(0, 1)).returncode == 0:
            return ""
        self.run(clone, "commit", "-q", "-m", message)
        return self.head(clone)

    def _repositories_inside(self, clone: str) -> list[str]:
        lines = self.run(clone, "ls-files", "-s", "-z").stdout.split("\0")
        return [line.partition("\t")[2] for line in lines if line.startswith("160000 ")]

    def is_untouched(self, clone: str, start: str) -> bool:
        """Nothing in a thread's copy would be lost with it. In doubt the answer is no."""
        if self.head(clone) != start or self._repositories_inside(clone):
            return False
        status = self.run(clone, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignored=matching").stdout
        for line in status.split("\0"):
            name = os.path.basename(line[3:].rstrip("/"))
            made = f"{name}/" in _LEFT_OUT if line.endswith("/") else name.endswith(".pyc")
            if line and not (line.startswith("!! ") and made):
                return False
        return self._shown_git_is_untouched(os.path.join(clone, ".git"), start)

    @staticmethod
    def _shown_git_is_untouched(inside: str, start: str) -> bool:
        """A command can also keep work in there, as a commit on another branch or a stash. Git itself never runs here."""
        if not os.path.lexists(inside):
            return True
        if os.path.islink(inside) or os.path.exists(os.path.join(inside, "packed-refs")):
            return False
        files = [os.path.join(inside, "HEAD")]
        for folder, _, names in os.walk(os.path.join(inside, "refs")):
            files += [os.path.join(folder, name) for name in names]
        for path in files:
            if os.path.islink(path) or not os.path.isfile(path):
                return False
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read(200).strip()
            if text != start and not (path == files[0] and text.startswith("ref: refs/heads/")):
                return False
        return True

    def is_ignored(self, clone: str, path: str) -> bool:
        return self.run(clone, "--no-literal-pathspecs", "check-ignore", "-q", "--", f"./{path}",
                        ok_codes=(0, 1)).returncode == 0

    def changed_files(self, clone: str, base_commit: str, head: str) -> list[dict]:
        files = []
        for line in self.out(clone, "diff", "--no-ext-diff", "--no-renames", "--numstat", "-z",
                             base_commit, head).split("\0"):
            if line:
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

    def deleted_files(self, clone: str, base_commit: str, head: str) -> list[str]:
        """Files that are gone. A file that only got another name does not count."""
        names = self.out(clone, "diff", "--no-ext-diff", "-M", "--diff-filter=D", "--name-only", "-z", base_commit, head)
        return [name for name in names.split("\0") if name]

    def changed_names(self, clone: str, base_commit: str, head: str) -> list[str]:
        """Every path that differs, with the old and the new name of a file that moved."""
        return self.out(clone, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base_commit, head).strip("\0").split("\0")

    def removed_counts(self, clone: str, base_commit: str, head: str) -> dict[str, str]:
        """How many lines are gone from each file that was there already. A dash when it is not text."""
        lines = self.out(clone, "diff", "--no-ext-diff", "--no-renames", "--diff-filter=a", "--numstat", "-z", base_commit, head).split("\0")
        return {name: removed for _, removed, name in (line.split("\t", 2) for line in lines if line)}

    def added_lines(self, clone: str, base_commit: str, head: str) -> dict[str, str]:
        """The new lines of every changed file."""
        result: dict[str, list[str]] = {}
        name, in_text = "", False
        for line in self.run(clone, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--text", "-U0",
                             base_commit, head).stdout.split("\n"):
            if line.startswith("diff --git "):
                in_text = False
            elif line.startswith("@@"):
                in_text = True
            elif not in_text and line.startswith("+++ "):
                name = line[4:].rstrip("\t").removeprefix("b/")
            elif in_text and line.startswith("+"):
                result.setdefault(name, []).append(line[1:])
        return {key: "\n".join(lines) for key, lines in result.items()}

    # Working with GitHub

    def _online(self, cwd: str, url: str, config: dict[str, str], *args: str,
                ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        env = {name: os.environ[name] for name in _PROXY_NAMES if name in os.environ}
        env["GIT_ALLOW_PROTOCOL"] = "https" if url.startswith("https://") else "file"
        env["GIT_CONFIG_COUNT"] = str(len(config))
        for index, (key, value) in enumerate(config.items()):
            env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value
        command, *rest = args
        return self.run(cwd, *_NETWORK, command, *rest, ok_codes=ok_codes, extra_env=env)

    def fetch_commit(self, folder: str, url: str, config: dict[str, str], branch: str) -> str:
        """Get the newest commit of a branch on GitHub into this folder. Moves nothing."""
        ref = f"refs/odysseus/github/{branch}"
        self._online(folder, url, config, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                     "--", url, f"+refs/heads/{branch}:{ref}")
        return self.out(folder, "rev-parse", ref)

    def fetch_commits(self, folder: str, url: str, commits: list[str]) -> None:
        """Get single commits of a public repository, without what came before them."""
        self._online(folder, url, {}, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "--depth", "1",
                     "--", url, *commits)

    def push_commit(self, clone: str, url: str, config: dict[str, str], commit: str, branch: str) -> None:
        """Send one commit to a branch on GitHub. Never overwrites what is there."""
        self._online(clone, url, config, "push", "-q", "--no-recurse-submodules", "--", url, f"{commit}:refs/heads/{branch}")

    def has_commit(self, folder: str, commit: str) -> bool:
        return self.run(folder, "cat-file", "-e", f"{commit}^{{commit}}", ok_codes=(0, 1, 128)).returncode == 0

    def is_ancestor(self, folder: str, older: str, newer: str) -> bool:
        return self.run(folder, "merge-base", "--is-ancestor", older, newer, ok_codes=(0, 1)).returncode == 0

    def updated_to(self, clone: str, own: str, found: str, base: str) -> str:
        """The commit of the base branch that GitHub brought into the work of a thread, or '' when there is anything else in found."""
        start = self.run(clone, "merge-base", found, base, ok_codes=(0, 1)).stdout.strip()
        try:
            is_same = start and self._merged_tree(clone, own, start) == self.out(clone, "rev-parse", f"{found}^{{tree}}")
        except MergeConflict:
            return ""
        return start if is_same else ""

    def squash(self, clone: str, branch: str, start: str, sent: str, message: str) -> str:
        """Turn all steps that GitHub does not have yet into one commit, so nothing half done becomes public.

        start is the commit of the base branch that the work builds on, sent the commit that GitHub has.
        """
        head = self.head(clone)
        tree = self.out(clone, "rev-parse", f"{head}^{{tree}}")
        if sent and self.is_ancestor(clone, start, sent):
            parents = [sent]
            if tree == self.out(clone, "rev-parse", f"{sent}^{{tree}}"):
                parents = []
        else:
            parents = [sent, start] if sent else [start]
        commit = sent if not parents else self.out(
            clone, "commit-tree", tree, *(part for parent in parents for part in ("-p", parent)), "-m", message)
        self.run(clone, "update-ref", f"refs/heads/{branch}", commit, head)
        self.run(clone, "merge", "--quit", ok_codes=(0, 128))
        return commit

    def _merged_tree(self, folder: str, ours: str, theirs: str) -> str:
        attempt = self.run(folder, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                           ours, theirs, ok_codes=(0, 1))
        tree, *conflicts = attempt.stdout.strip().splitlines()
        if attempt.returncode:
            raise MergeConflict(sorted(set(filter(None, conflicts))))
        return tree

    def move_work(self, clone: str, branch: str, start: str, base: str, message: str) -> tuple[list[str], str]:
        """Do the work of a thread again on another commit. Returns the files in conflict and the new commit."""
        work = self.out(clone, "commit-tree", "HEAD^{tree}", "-p", start, "-m", message)
        self.run(clone, "checkout", "-q", "--force", "-B", branch, base)
        self.run(clone, "-c", "merge.conflictStyle=merge", "cherry-pick", "--no-commit", work, ok_codes=(0, 1))
        files = self.out(clone, "diff", "--ignore-submodules=all", "--name-only", "--diff-filter=U").splitlines()
        return files, self.commit_all(clone, message) or self.head(clone)

    def add_base(self, clone: str, branch: str, base: str, message: str) -> str:
        """Bring the newest base branch into the work of a thread."""
        head = self.head(clone)
        tree = self._merged_tree(clone, head, base)
        commit = self.out(clone, "commit-tree", tree, "-p", head, "-p", base, "-m", message)
        self.run(clone, "checkout", "-q", "--force", "-B", branch, commit)
        return commit

    def start_conflict(self, clone: str, base: str, message: str) -> tuple[list[str], str]:
        """Put both versions in the files, for the thread to choose from. Returns the files and the commit."""
        self.run(clone, "-c", "merge.conflictStyle=merge", "merge", "-q", "--no-commit", "--no-ff", base, ok_codes=(0, 1))
        files = self.out(clone, "diff", "--ignore-submodules=all", "--name-only", "--diff-filter=U").splitlines()
        return files, self.commit_all(clone, message) or self.head(clone)

    def update_from_github(self, repo: str, branch: str, url: str, config: dict[str, str]) -> str:
        """Move the user's own branch forward to what GitHub has, or change nothing."""
        new, old = self.fetch_commit(repo, url, config, branch), self.head(repo, branch)
        if new == old:
            return new
        if self.is_ancestor(repo, new, old):
            problem = OutOfStep(f"{branch} in your code folder has commits that are not on GitHub yet.")
            problem.is_ahead = True
            raise problem
        if not self.is_ancestor(repo, old, new):
            raise OutOfStep(f"{branch} in your code folder and on GitHub each have their own commits.")
        folders = self._checked_out_in(repo, branch)
        if not folders:
            self.run(repo, "update-ref", f"refs/heads/{branch}", new, old)
        elif [os.path.realpath(folder) for folder in folders] != [os.path.realpath(repo)]:
            raise GitError(f"Branch {branch} is open in another folder: {folders[0]}")
        else:
            self.run(repo, *self._checkout_options(repo), "merge", "-q", "--ff-only", new)
        return new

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
        raise OutOfStep("Your code folder has changes that are not committed. Commit them first, then merge again.")

    def own_work(self, repo: str, branch: str, newest: str) -> dict:
        """What the code folder has and GitHub does not."""
        lines = self.out(repo, "log", "--first-parent", "--format=%s%x1f%ct", f"{newest}..refs/heads/{branch}").splitlines()
        start = self.out(repo, "merge-base", newest, f"refs/heads/{branch}")
        files = {item["path"] for item in self.changed_files(repo, start, f"refs/heads/{branch}")}
        changed = self._uncommitted(repo)[1] if self._checked_out_in(repo, branch) else []
        return {"commits": [{"title": title, "when": int(when)} for title, _, when in (line.rpartition("\x1f") for line in lines)],
                "files": len(files | set(changed)), "changed": changed}

    def _uncommitted(self, repo: str) -> tuple[tuple[str, ...], list[str]]:
        found = [(options, [line[3:] for line in self.run(
            repo, *options, "status", "--porcelain", "--untracked-files=no").stdout.splitlines()])
            for options in ((), ("-c", "core.autocrlf=true"))]
        return min(found, key=lambda item: len(item[1]))

    def set_aside(self, repo: str, branch: str, newest: str, name: str) -> None:
        """Keep the user's own work on a new branch and move this branch to what GitHub has, or change nothing."""
        old, ref = self.head(repo, branch), f"refs/heads/{branch}"
        folders = self._checked_out_in(repo, branch)
        if not folders:
            self.run(repo, "branch", "--no-track", name, old)
            self.run(repo, "update-ref", ref, newest, old)
            return
        if [os.path.realpath(folder) for folder in folders] != [os.path.realpath(repo)]:
            raise GitError(f"Branch {branch} is open in another folder: {folders[0]}")
        if self.run(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", ok_codes=(0, 1)).returncode == 0:
            raise GitError("Your code folder is in the middle of a merge. Finish that one first.")
        options, changed = self._uncommitted(repo)
        kept = old
        if changed:
            self.run(repo, *options, "add", "-u")
            kept = self.out(repo, "commit-tree", self.out(repo, "write-tree"), "-p", old, "-m", "Changes that were not committed")
        try:
            self.run(repo, "branch", "--no-track", name, kept)
            if changed:
                self.run(repo, "update-ref", ref, kept, old)
            # --keep stops when a file changed in the meantime, or when a file that git does not know is in the way.
            self.run(repo, *options, "reset", "-q", "--keep", newest)
        except GitError:
            if changed:
                self.run(repo, "update-ref", ref, old)
                self.run(repo, "reset", "-q")
            self.run(repo, "branch", "-q", "-D", name, ok_codes=(0, 1))
            raise

    def take_branch(self, clone: str, repo: str, name: str, branch: str) -> None:
        """Put a branch of the code folder in a separate copy."""
        self.run(clone, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--", repo, f"refs/heads/{name}:refs/odysseus/own")
        self.run(clone, "checkout", "-q", "-B", branch, "refs/odysseus/own")

    def merge(self, repo: str, base_branch: str, clone: str, branch: str,
              expected_head: str, message: str) -> str:
        """Merge exactly expected_head into the base branch, or change nothing."""
        if not re.fullmatch(r"[0-9a-f]{40,64}", expected_head or "") or self.head(clone) != expected_head:
            raise GitError("The thread changed after you looked at it. Check the changes again.")
        temporary_ref = f"refs/odysseus/{uuid.uuid4().hex}"
        self.run(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--",
                 self.git_folder(clone) or clone, f"refs/heads/{branch}:{temporary_ref}")
        try:
            if self.out(repo, "rev-parse", temporary_ref) != expected_head:
                raise GitError("The thread changed after you looked at it. Check the changes again.")
            base = self.head(repo, base_branch)
            if self.is_ancestor(repo, expected_head, base):
                return base
            tree = self._merged_tree(repo, base, expected_head)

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
