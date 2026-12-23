"""Settings for the notifications and for keeping the laptop awake, see src/project_threads/laptop.py."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.middleware import require_admin
from routes.laptop_meter_routes import LaptopMeter
from routes.odysseus_update_routes import require_person
from src.constants import DATA_DIR
from src.project_threads.laptop import LaptopNews


class LaptopSettings(BaseModel):
    notify: Optional[bool] = None
    keep_awake: Optional[bool] = None


def setup_laptop_projects_routes(news: LaptopNews, meter_path: Optional[Path] = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/laptop-projects",
        tags=["laptop-projects"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )
    meter = LaptopMeter(meter_path or Path(DATA_DIR) / "laptop-meter.json")

    def show() -> dict:
        now = meter.read()
        return news.show(now["available"] and not now["stale"])

    @router.get("")
    def get_laptop() -> dict:
        return show()

    @router.put("")
    def put_laptop(body: LaptopSettings) -> dict:
        news.change_settings(notify=body.notify, keep_awake=body.keep_awake)
        return show()

    @router.post("/test")
    def post_test() -> dict:
        now = show()
        if not now["companion"]:
            raise HTTPException(409, "Odysseus Companion is not running on the laptop.")
        news.test()
        return now

    return router
