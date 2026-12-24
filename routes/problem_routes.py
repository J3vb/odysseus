"""The tab Problems, see src/problems.py and static/js/problems.js.

  GET  /api/problems              everything in groups, and what still runs
  GET  /api/problems/count        how many need the user, for the number in the sidebar
  GET  /api/problems/{id}         one problem with what happened
  POST /api/problems/{id}         {do: solved | mute | unmute}
  POST /api/problems/{id}/ask     let the agent on the dashboard look into it
  POST /api/problems/page         an error in the page itself
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from collections import deque
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src.auth_helpers import require_user
from src.problem_watch import ProblemWatch
from src.problems import NOTED

PAGE_ERRORS_PER_MINUTE = 20
_ASK = """Something went wrong in Odysseus. Tell me in simple words what is wrong and what I can do about it.
Look at my projects first when it is about one of them. Say so when you are not sure.

Problem: {title}
What Odysseus says about it: {why}
How often: {count} times, the last time at {last}

The error itself:
```
{detail}
```"""


class Change(BaseModel):
    do: Literal["solved", "mute", "unmute"]


class PageError(BaseModel):
    text: str = Field(min_length=1, max_length=2_000)
    place: str = Field(default="", max_length=500)
    detail: str = Field(default="", max_length=8_000)


def setup_problem_routes(watch: ProblemWatch, runner: Callable, clock: Callable[[], float] = time.monotonic) -> APIRouter:
    router = APIRouter(prefix="/api/problems", tags=["problems"], dependencies=[Depends(require_admin), Depends(require_person)])
    problems = watch.problems
    page_errors: deque[float] = deque(maxlen=PAGE_ERRORS_PER_MINUTE)

    def find(problem_id: int) -> dict:
        found = problems.get(problem_id)
        if found is None:
            raise HTTPException(404, "This problem is not there any more")
        return {**found, "stuck": watch.stuck_chats(problem_id)}

    @router.get("")
    def get_problems() -> dict:
        return watch.state()

    @router.get("/count")
    def get_count() -> dict:
        return {"count": problems.count()}

    @router.post("/page")
    def post_page_error(body: PageError) -> dict:
        if len(page_errors) == PAGE_ERRORS_PER_MINUTE and clock() - page_errors[0] < 60:
            return {"kept": False}
        page_errors.append(clock())
        print_ = hashlib.sha256(f"{body.text}\n{body.place}".encode()).hexdigest()[:16]
        problems.report(f"page:{print_}", str(time.time()), source="The page", status=NOTED, title=body.text,
                        detail="\n".join(filter(None, (body.text, body.place, body.detail))))
        return {"kept": True}

    @router.get("/{problem_id}")
    def get_problem(problem_id: int) -> dict:
        return find(problem_id)

    @router.post("/{problem_id}")
    def change_problem(problem_id: int, body: Change) -> dict:
        find(problem_id)
        if body.do == "solved":
            problems.mark_solved(problem_id)
        else:
            problems.mute(problem_id, body.do == "mute")
        return find(problem_id)

    @router.post("/{problem_id}/ask")
    async def ask_about(request: Request, problem_id: int) -> dict:
        found, service = find(problem_id), runner()
        project = await asyncio.to_thread(service.dashboard.open, require_user(request))
        text = _ASK.format(**{key: found[key] for key in ("title", "why", "count")}, detail=found["detail"][-4_000:],
                           last=time.strftime("%Y-%m-%d %H:%M", time.localtime(found["last_at"])))
        try:
            # Marked, because an error can hold words of others. The agent then asks before it sends something to a project.
            service.tell(service.store.main_chat(project["id"])["id"], text, {"from": "problem"})
        except Exception as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"asked": True}

    return router
