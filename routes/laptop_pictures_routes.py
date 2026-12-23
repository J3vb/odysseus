"""The picture model on this laptop: is it there, download it, delete it.

Odysseus Companion on Windows does the work (scripts/companion_pictures.py)."""

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.middleware import require_admin
from routes.laptop_meter_routes import LaptopMeter
from routes.odysseus_update_routes import require_person
from src.constants import DATA_DIR
from src.project_threads.pictures import Laptop


class PictureRequest(BaseModel):
    action: Literal["install", "cancel", "delete"]


def open_laptop(data: Path | None = None) -> Laptop:
    folder = (data or Path(DATA_DIR)) / "laptop-pictures"
    return Laptop(folder, LaptopMeter(folder / "state.json").read)


def setup_laptop_pictures_routes(laptop: Laptop | None = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/laptop-pictures",
        tags=["laptop-pictures"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )
    laptop = laptop or open_laptop()

    @router.get("")
    def get_state() -> dict:
        return laptop.state()

    @router.post("")
    def post_request(body: PictureRequest) -> dict:
        if not laptop.state()["companion"]:
            raise HTTPException(409, "Odysseus Companion is not running on the laptop.")
        laptop.ask(body.action)
        return laptop.state()

    return router
