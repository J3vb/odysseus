"""The speed test in the Laptop tab of the Cookbook. The test itself is in src/laptop_speed.py."""

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.middleware import require_admin
from routes.laptop_models_routes import laptop_models
from routes.odysseus_update_routes import require_person
from src.constants import DATA_DIR
from src.laptop_speed import SpeedError, SpeedTest


class SpeedRequest(BaseModel):
    action: Literal["start", "stop"]
    model: str = Field("", max_length=200)


speed_test = SpeedTest(Path(DATA_DIR), laptop_models)


def setup_laptop_speed_routes(test: SpeedTest | None = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/laptop-speed",
        tags=["laptop-speed"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )
    speed = test or speed_test

    # Both run where the test runs, so they never see it halfway a change.
    @router.get("")
    async def get_state() -> dict:
        return speed.state()

    @router.post("")
    async def post_request(body: SpeedRequest) -> dict:
        if body.action == "stop":
            speed.stop()
            return speed.state()
        try:
            await speed.start(body.model)
        except SpeedError as error:
            raise HTTPException(409, str(error)) from error
        return speed.state()

    return router
