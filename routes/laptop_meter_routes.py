"""CPU, RAM and GPU use of the host PC, measured by scripts/laptop_meter.py."""

import json
import time
from pathlib import Path

from fastapi import APIRouter, Depends

from core.middleware import require_admin
from src.constants import DATA_DIR

STALE_AFTER_SECONDS = 15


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


def setup_laptop_meter_routes(path: Path | None = None) -> APIRouter:
    router = APIRouter(tags=["laptop-meter"], dependencies=[Depends(require_admin)])
    meter = LaptopMeter(path or Path(DATA_DIR) / "laptop-meter.json")

    @router.get("/api/laptop-meter")
    def get_laptop_meter() -> dict:
        return meter.read()

    return router
