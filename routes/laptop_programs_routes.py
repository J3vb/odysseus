"""Which programs run on the laptop, measured by scripts/companion_programs.py."""

from pathlib import Path

from fastapi import APIRouter, Depends

from core.middleware import require_admin
from routes.laptop_meter_routes import Downloads, LaptopMeter
from routes.odysseus_update_routes import require_person
from src.constants import DATA_DIR


def add_up(programs: dict, meter: dict) -> dict:
    """Give Windows the memory that no program has for itself, so the parts are as much as the whole."""
    groups = [dict(group) for group in programs.get("groups", [])]
    fresh = meter["available"] and not meter["stale"]
    for name, part in (("memory", "ram"), ("gpu_memory", "gpu")):
        whole = meter.get(part) if fresh else None
        if not whole:
            continue
        rest = whole["used_mb"] * 1048576 - sum(group[name] for group in groups if group["id"] != "windows")
        for group in groups:
            if group["id"] == "windows":
                group[name] = max(group[name], rest)
    return {
        "available": programs["available"],
        "stale": programs.get("stale", False),
        "ram": meter.get("ram") if fresh else None,
        "gpu": meter.get("gpu") if fresh else None,
        "models": programs.get("models", []),
        "groups": groups,
    }


def setup_laptop_programs_routes(data: Path | None = None) -> APIRouter:
    router = APIRouter(tags=["laptop-programs"], dependencies=[Depends(require_admin), Depends(require_person)])
    data = data or Path(DATA_DIR)
    meter, programs = LaptopMeter(data / "laptop-meter.json"), LaptopMeter(data / "laptop-programs.json")
    downloads = Downloads(data)

    @router.get("/api/laptop-programs")
    def get_laptop_programs() -> dict:
        return {**add_up(programs.read(), meter.read()), "downloads": downloads.read()}

    return router
