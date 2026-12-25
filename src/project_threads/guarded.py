"""Changes that never merge by themselves, because they decide how work is checked.

A thread is done when tests and the checker say so. A thread that changes those can make its own work look right, so the
user looks at such a change first, also when every test is green.
"""
from __future__ import annotations

import posixpath
import re

from .git_ops import Git

_TEST_FOLDERS = {"test", "tests", "__tests__", "e2e", "spec"}
_TEST_FILE = re.compile(r"(?:test_.*|.*_test)\.\w+|.*\.(?:test|spec)\.\w+", re.I)
# These decide which tests run, and how.
_TEST_SETTINGS = re.compile(
    r"conftest\.py|pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|package\.json|(?:jest|vitest|playwright|karma|cypress)\.config\.\w+", re.I)
_SKIPS = re.compile(r"\bskip|\bxfail\b|\bpytestmark\b|\bcollect_ignore|__test__|\.(?:only|todo|fixme)\b|\bx(?:it|test|describe)\s*\(", re.I)

# Odysseus itself: the lock on "done", the exam, merging, updating, logins and keys, and the fence around commands.
_MARK = "src/project_threads/done_check.py"
_CORE = re.compile("|".join((
    r"src/project_threads/(?:basis|box_server|commands|done_check|exam\w*|git_ops|github|github_login|guarded|home|home_gate|models|own_settings|pulls|runner|tools)\.\w+",
    r"routes/(?:project_thread|odysseus_update|auth)_routes\.py",
    r"scripts/(?:odysseus_update|companion_updates)\.py",
    r"core/auth\.py", r"src/(?:api_key_manager|secret_storage)\.py", r"src/claude_code/.*",
    r"Dockerfile", r"docker-compose[^/]*\.yml", r"docker/.*")))


def _is_test(path: str) -> bool:
    folder, name = posixpath.split(path)
    return bool(_TEST_FOLDERS & {part.lower() for part in folder.split("/")} or _TEST_FILE.fullmatch(name))


def _some(paths: list[str]) -> str:
    return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def why_wait(git: Git, clone: str, base_commit: str, head: str) -> str:
    """What the user has to look at before this merges, or '' when nothing does."""
    deleted = git.deleted_files(clone, base_commit, head)
    changed = git.changed_names(clone, base_commit, head)
    # Without renames, so a test that got a name with which it no longer runs counts as well.
    older = git.removed_counts(clone, base_commit, head)
    added = git.added_lines(clone, base_commit, head)
    settings = [path for path in changed if _TEST_SETTINGS.fullmatch(posixpath.basename(path))]
    tests = [path for path, removed in older.items() if path not in (*deleted, *settings) and _is_test(path)
             and (removed != "0" or _SKIPS.search(added.get(path, "")))]
    is_odysseus = bool(git.out(clone, "ls-tree", "--name-only", base_commit, "--", _MARK))
    core = [path for path in changed if is_odysseus and _CORE.fullmatch(path)]
    return ". ".join(filter(None, [
        deleted and f"It deletes {_some(deleted)}",
        any(path.startswith(".github/") for path in changed) and "It changes the tests that run on GitHub",
        settings and f"It changes how tests run, in {_some(settings)}",
        tests and f"It changes tests that were there already, in {_some(tests)}",
        core and f"It changes how Odysseus checks, protects or updates itself, in {_some(core)}"]))
