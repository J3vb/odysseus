"""The second brain on the screen. The pages are in src/second_brain/pages.py, the screen is static/js/secondBrain.js.

  GET    /api/second-brain/pages              all pages, with ?find= the ones that fit
  POST   /api/second-brain/pages              a new page
  GET    /api/second-brain/page?title=        one page with its links
  PUT    /api/second-brain/page?title=        the whole page, written by the user
  DELETE /api/second-brain/page?title=        to the history
  PUT    /api/second-brain/limit?title=       which models may read it
  GET    /api/second-brain/history?title=     older versions, and with &version= one of them
  POST   /api/second-brain/restore            put an older version back
  POST   /api/second-brain/undo               take back what a model just saved
  GET    /api/second-brain/news?after=        what the models saved since then
"""
from __future__ import annotations

import time
from typing import Callable

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from src.auth_helpers import require_user
from src.second_brain.pages import ALL, TOPICS, Brain, BrainError, Page, brain_of, key
from src.tool_security import owner_is_admin_or_single_user


class NewPage(BaseModel):
    title: str = Field(max_length=300)
    topic: str = Field("", max_length=100)
    summary: str = Field("", max_length=1_000)
    text: str = Field("", max_length=400_000)


class ChangedPage(NewPage):
    version: str = Field(max_length=40)


class Limit(BaseModel):
    readers: str = Field(max_length=10)


class Restore(BaseModel):
    title: str = Field(max_length=300)
    version: str = Field(max_length=40)


class Undo(BaseModel):
    page: str = Field(max_length=300)
    before: str = Field("", max_length=40)
    after: str = Field(max_length=40)


def _line(page: Page) -> dict:
    dates = [part.source.get("date", "") for part in page.parts if not part.by_user]
    return {"title": page.title, "topic": page.topic, "summary": page.summary, "readers": page.readers or ALL, "updated": page.updated,
            "version": page.version, "by_model": bool(dates), "date": max(dates, default="")}


def _parts(page: Page) -> list[dict]:
    return [{"heading": part.heading, "text": part.text, "old": part.old, "by_user": part.by_user,
             "source": {name: part.source[name] for name in ("from", "date", "web", "project", "chat", "session") if part.source.get(name)}}
            for part in page.parts]


def _source_text(page: Page) -> str:
    """The page as the user edits it."""
    return "\n\n".join(filter(None, (f"## {part.heading}\n{part.text}" if part.heading else part.text for part in page.parts)))


def _full(brain: Brain, page: Page) -> dict:
    pages = brain.pages()
    around = brain.linked(page, pages)
    places = {key(other.title): index for index, other in enumerate(around)}
    between = sorted({tuple(sorted((index, places[key(link)]))) for index, other in enumerate(around)
                      for link in other.links if key(link) in places and places[key(link)] != index})
    return {**_line(page), "parts": _parts(page), "text": _source_text(page), "linked": [other.title for other in around], "between": between,
            "titles": {link: found.title if (found := brain.find(link)) else "" for link in page.links}}


def setup_second_brain_routes(brain_for: Callable[[str], Brain] = brain_of) -> APIRouter:
    router = APIRouter(prefix="/api/second-brain", tags=["second-brain"])

    def mine(request: Request) -> Brain:
        owner = require_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(403, "The second brain is only for admins")
        return brain_for(owner)

    def tried(work: Callable):
        try:
            return work()
        except BrainError as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"The folder of the second brain cannot be read or written: {exc.strerror}") from exc

    @router.get("/pages")
    def list_pages(request: Request, find: str = Query("", max_length=300)):
        brain = mine(request)
        pages = tried(brain.pages)
        if find.strip():
            wanted = find.strip().casefold()
            # While somebody types, a part of a title has to be enough.
            by_title = [page for page in pages if wanted in page.title.casefold()]
            found = [page for page, _, _ in brain.search(find, limit=30)[0]]
            pages = by_title + [page for page in found if page.title not in {other.title for other in by_title}]
        return {"pages": [_line(page) for page in pages], "topics": list(TOPICS), "deleted": brain.deleted()}

    @router.post("/pages")
    def add_page(request: Request, body: NewPage):
        brain = mine(request)
        return tried(lambda: _full(brain, brain.create(body.title, body.topic, body.text, body.summary)))

    @router.get("/page")
    def get_page(request: Request, title: str = Query(max_length=300)):
        brain = mine(request)
        page = tried(lambda: brain.find(title))
        if page is None:
            raise HTTPException(404, "This page does not exist")
        return _full(brain, page)

    @router.put("/page")
    def change_page(request: Request, body: ChangedPage, title: str = Query(max_length=300)):
        brain = mine(request)
        return tried(lambda: _full(brain, brain.edit(title, body.version, text=body.text, new_title=body.title, topic=body.topic,
                                                     summary=body.summary)))

    @router.delete("/page")
    def delete_page(request: Request, title: str = Query(max_length=300)):
        brain = mine(request)
        return {"kept": tried(lambda: brain.delete(title))}

    @router.put("/limit")
    def limit_page(request: Request, body: Limit, title: str = Query(max_length=300)):
        brain = mine(request)
        return tried(lambda: _full(brain, brain.limit(title, body.readers)))

    @router.get("/history")
    def history(request: Request, title: str = Query(max_length=300), version: str = Query("", max_length=40)):
        brain = mine(request)
        if version:
            return tried(lambda: {"parts": _parts(brain.version(title, version))})
        return tried(lambda: {"versions": brain.versions(title)})

    @router.post("/restore")
    def restore(request: Request, body: Restore):
        brain = mine(request)
        return tried(lambda: _full(brain, brain.restore(body.title, body.version)))

    @router.post("/undo")
    def undo(request: Request, body: Undo):
        brain = mine(request)
        tried(lambda: brain.undo(body.page, body.before, body.after))
        return {"undone": body.page}

    @router.get("/news")
    def news(request: Request, after: float = 0):
        brain = mine(request)
        return {"now": time.time(), "saved": [item for item in list(brain.saved) if item["at"] > after]}

    return router
