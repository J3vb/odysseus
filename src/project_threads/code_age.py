"""Is the code that a chat sees the newest? When it can be old, the model has to say so instead of searching on."""
from __future__ import annotations

from typing import Optional

from .git_ops import Git, GitError, OutOfStep

_MISSING = ("When a file or text that the user names is not there, that is probably why. Then do not keep searching, but tell the user "
            "that this code can be too old and what the reason is.")
LEFT_OUT = ("Your copy has the newest code from GitHub. The code folder of the user also has commits that are not on GitHub, and those are "
            "not in your copy. When the task needs them, tell the user.")
THREADS_HAVE_IT = " A new thread does get the newest code, so you can still start one for this."


def has_newest(problem: Optional[Exception]) -> bool:
    """The folder can have more than GitHub. Then it is out of step, but not old."""
    return problem is None or isinstance(problem, OutOfStep) and problem.is_ahead


def note(git: Git, code: dict, problem: Optional[Exception]) -> str:
    """What the model has to know about the code in this folder, or nothing when it is the newest."""
    if code["github_repo"] and has_newest(problem):
        return ""
    try:
        if not code["github_repo"] and not git.remotes(code["repo_path"]):
            return ""  # this folder is the only place where the code is
        since = f"The last change in it is from {git.last_change(code['repo_path'], code['base_branch'])}."
    except GitError:
        return ""
    why = f"Odysseus could not get the newest code from GitHub: {problem}" if code["github_repo"] else \
        "Odysseus did not look for newer code, because this project is not linked to GitHub in its settings."
    return f"The code that you see can be old. {why} {since} {_MISSING}"
