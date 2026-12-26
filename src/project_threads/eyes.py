"""Eyes for a thread: its model looks at a picture in its own copy of the code.

A thread can make a screenshot of a page, but only the user and the checker saw it. With
look_at_picture the model of the thread sees it too, right after the call. The picture
reaches the model the same way as one that the user sends, see context.with_pictures.
A model that cannot see does not get the tool."""
from __future__ import annotations

import os

from .tools import FileTools, ToolError, _schema, _text

LOOK_AT_PICTURE = _schema(
    "look_at_picture", "Look with your own eyes at a picture in your copy of the code, such as a screenshot that a command "
    "just made. You see it right after this call. Use it to check how something looks before you say that it is right. "
    "Only .png and .jpg files.", {
        "path": _text("Picture file relative to the project, such as screen.png")}, ("path",))


class Eyes:
    names = frozenset({"look_at_picture"})

    def __init__(self, runner) -> None:
        self._runner = runner
        self._store = runner.store

    def schemas(self, kind: str, sees: bool) -> list[dict]:
        return [LOOK_AT_PICTURE] if kind == "thread" and sees else []

    def call(self, project: dict, chat: dict, files: FileTools, arguments: dict) -> tuple[str, list[dict]]:
        """Returns the text for the model and the picture that comes after it."""
        if chat["kind"] != "thread":
            raise ToolError("Only a thread can look at a picture in its copy of the code")
        try:
            name, content = files.load_picture(arguments.get("path"))
        except (ValueError, OSError) as exc:  # also a path outside the copy
            raise ToolError(str(exc)) from exc
        if not self._runner.can_see(project, chat):
            raise ToolError("This model cannot see pictures now. Go on without looking, and say in your answer that you did not see it.")
        kept = self._store.add_seen_picture(project["id"], chat["id"], os.path.basename(name), content)
        # The model and the user read the name of the file in the code. The kept copy can have a number in its name.
        return f"{name} follows right after this, as a picture.", [{"id": kept["id"], "name": name}]
