"""CPU, RAM and GPU use of the host PC, measured by scripts/laptop_meter.py."""

import json
import time
from pathlib import Path

from fastapi import APIRouter, Depends

from core.middleware import require_admin
from src.constants import DATA_DIR

STALE_AFTER_SECONDS = 15
# The names of the steps in scripts/odysseus_update.py, the same as in static/js/odysseusUpdate.js.
UPDATE_STEPS = ("Get the new version", "Back up your data", "Restart Odysseus", "Check that it works")


class LaptopMeter:
    """Reads the stats file and notices when the helper stops updating it.

    The clocks of Windows and the container can drift apart after sleep, so
    freshness is judged by whether the file still changes, not by its timestamp.
    """

    def __init__(self, path: Path, clock=time.monotonic):
        self._path = path
        self._clock = clock
        self._stats = None
        self._changed_at = 0.0

    def read(self) -> dict:
        try:
            stats = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._stats = None
            return {"available": False}
        except (OSError, ValueError):
            stats = self._stats
        if not isinstance(stats, dict):
            return {"available": False}
        if self._stats is None or stats.get("time") != self._stats.get("time"):
            self._changed_at = self._clock()
        self._stats = stats
        stale = self._clock() - self._changed_at > STALE_AFTER_SECONDS
        return {"available": True, "stale": stale, **stats}


class Downloads:
    """What Odysseus Companion is fetching now, from the files it writes for each of its parts."""

    def __init__(self, data: Path, clock=time.monotonic):
        self._models, self._voice, self._pictures = (
            LaptopMeter(data / name / "state.json", clock) for name in ("laptop-models", "laptop-voice", "laptop-pictures")
        )
        self._update = data / "odysseus-update.json"

    def read(self) -> list[dict]:
        found = []
        models = self._models.read()
        if models["available"] and not models["stale"]:
            for model in models.get("models", []):
                if model.get("status") == "downloading":
                    found.append(_download("model", model.get("id", ""), model.get("progress")))
            if models.get("engine"):
                found.append(_download("engine", "llama.cpp", models["engine"]))
        for kind, part, name in (("voice", self._voice, "Voice for voice chat"), ("pictures", self._pictures, "Picture model")):
            state = part.read()
            if state["available"] and not state["stale"] and state.get("status") == "installing":
                found.append(_download(kind, name, state.get("progress")))
        # The one that is moving goes first, the ones in line after it.
        found.sort(key=lambda item: not item["done"])
        try:
            run = json.loads(self._update.read_text(encoding="utf-8")).get("run") or {}
        except (OSError, ValueError, AttributeError):
            run = {}
        if run.get("status") == "running" and run.get("step") in range(len(UPDATE_STEPS)):
            step = {"step": run["step"] + 1, "steps": len(UPDATE_STEPS), "text": UPDATE_STEPS[run["step"]]}
            found.insert(0, {"kind": "update", "name": "Update of Odysseus", **step})
        return found


def _download(kind: str, name: str, progress: dict | None) -> dict:
    progress = progress or {}
    return {
        "kind": kind,
        "name": name,
        "done": progress.get("done") or 0,
        "total": progress.get("total") or 0,
        "seconds_left": progress.get("seconds_left"),
    }


def setup_laptop_meter_routes(path: Path | None = None) -> APIRouter:
    router = APIRouter(tags=["laptop-meter"], dependencies=[Depends(require_admin)])
    path = path or Path(DATA_DIR) / "laptop-meter.json"
    meter = LaptopMeter(path)
    downloads = Downloads(path.parent)

    @router.get("/api/laptop-meter")
    def get_laptop_meter() -> dict:
        return {**meter.read(), "downloads": downloads.read()}

    return router
