"""Usage of the local models and the space that Odysseus takes on the disk."""
from __future__ import annotations

import asyncio
import os
from typing import Callable, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request

from src.auth_helpers import require_user
from src.constants import DATA_DIR, PROJECT_THREADS_DIR
from src.local_usage import LocalUsage
from src.storage_overview import Storage
from src.tool_security import owner_is_admin_or_single_user


def default_usage() -> LocalUsage:
    return LocalUsage(os.path.join(DATA_DIR, "local_usage.db"), os.path.join(PROJECT_THREADS_DIR, "projects.db"))


def setup_usage_storage_routes(usage: LocalUsage, runner: Callable, data_dir: Optional[str] = None) -> APIRouter:
    router = APIRouter(prefix="/api/usage-storage", tags=["usage-storage"])
    storage = Storage(data_dir or DATA_DIR, runner)

    def user(request: Request) -> str:
        owner = require_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(403, "Usage and storage are only for admins")
        return owner

    @router.get("/usage")
    async def get_usage(request: Request, period: Literal["7", "30", "all"] = "30", zone: str = Query("", max_length=60)):
        owner = user(request)
        store = runner().store
        projects = [store.dashboard_of(owner), *store.list_projects(owner)]
        names = {project["id"]: project["name"] for project in projects if project}
        await asyncio.to_thread(usage.sync)
        return await asyncio.to_thread(usage.report, owner, period, zone, names)

    @router.get("/storage")
    async def get_storage(request: Request, fresh: bool = False):
        return await storage.report(user(request), fresh)

    @router.post("/storage/clean-up")
    async def clean_up(request: Request):
        return await storage.clean_up(user(request))

    return router
