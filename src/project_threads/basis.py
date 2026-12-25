"""How a chat of a project works with its model: the settings of an answer, and the help when something goes wrong.

The main chat and the threads use NOW, until the user chooses another one on the screen. The exam on own tasks compares OLD
with NEW, see exam_runner.py.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from .models import ModelTarget

_TEMPERATURE = 0.2
# What the makers advise, with thinking and without: https://huggingface.co/Qwen/Qwen4-35B-A3B
# Summaries, checks and other small questions go without thinking. Lower presence_penalty here when those get worse, for example
# when they have words of another language in them.
_FROM_THE_MAKERS = (
    (re.compile(r"qwen", re.IGNORECASE),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0},
     {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5}),
)

EMPTY_NOTE = ("[Note from Odysseus: your previous answer had only thoughts, no text and no tool call. Maybe it was cut off because it "
              "got too long. Think shorter now. Then call the next tool, or give your answer when the task is done.]")


@dataclass(frozen=True)
class Basis:
    name: str
    local_answer_tokens: int = 8192  # the thoughts of the model count too
    follows_makers: bool = False  # the sampling settings that the makers of the model advise
    keeps_thoughts: bool = False  # a local model gets its thoughts from earlier steps back
    empty_answers: int = 0  # how often in a row it may go on after an answer with only thoughts
    helps_editing: bool = False  # say what is wrong after a change, see edit_help.py

    def sampling(self, target: ModelTarget, thinking: str) -> dict:
        """The arguments for llm_core."""
        if self.follows_makers and target.is_local:
            for name, thinks, answers_at_once in _FROM_THE_MAKERS:
                if name.search(target.model):
                    advised = answers_at_once if thinking == "off" else thinks
                    fields = {**advised, **({"chat_template_kwargs": {"preserve_thinking": True}} if self.keeps_thoughts else {})}
                    return {"temperature": fields.pop("temperature"), "local_fields": fields}
        return {"temperature": _TEMPERATURE}


OLD = Basis("old")
NEW = Basis("new", local_answer_tokens=24_000, follows_makers=True, keeps_thoughts=True, empty_answers=2, helps_editing=True)
NOW = NEW
BASES = {"old": OLD, "new": NEW}
_CHOICE = "basis.json"


def in_use(folder: str) -> Basis:
    """What the chats with their data in this folder use."""
    try:
        with open(os.path.join(folder, _CHOICE), encoding="utf-8") as handle:
            return BASES[json.load(handle)["basis"]]
    except (OSError, ValueError, KeyError, TypeError):
        return NOW


def use(folder: str, name: str) -> None:
    path = os.path.join(folder, _CHOICE)
    with open(f"{path}.new", "w", encoding="utf-8") as handle:
        json.dump({"basis": BASES[name].name}, handle)
    os.replace(handle.name, path)
