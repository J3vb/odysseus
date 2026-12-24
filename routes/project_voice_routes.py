"""Talk with a project: sound comes in as small pieces, events and speech go out. Or only write down what is said."""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from core.atomic_io import atomic_write_json
from routes.laptop_meter_routes import LaptopMeter
from routes.odysseus_update_routes import require_person
from src.auth_helpers import require_user
from src.constants import DATA_DIR
from src.project_threads.runner import Runner
from src.project_voice.laptop import Laptop, VoiceError
from src.project_voice.store import Store
from src.project_voice.talk import Conversation
from src.tool_security import owner_is_admin_or_single_user

# The page sends a quarter of a second at a time; this leaves room to catch up after a hiccup.
MOST_SOUND_BYTES = 16_000 * 2 * 30
PING_SECONDS = 10
# The laptop only gives the last words when it is quiet after them.
SILENCE = bytes(16_000 * 2 * 3 // 2)
SAMPLE = "Dag, ik ben de stem van Odysseus. Zo klink ik als wij over je project praten."


class VoiceRequest(BaseModel):
    action: Literal["install", "cancel", "start", "stop", "delete"]
    voice: str = ""


class Settings(BaseModel):
    voice: Optional[str] = None
    pause: Optional[Literal["quick", "normal", "long"]] = None
    news: Optional[bool] = None


class VoiceSettings:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> dict:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return {"voice": "", "pause": "normal", "news": True, **saved}

    def change(self, **values) -> None:
        atomic_write_json(str(self._path), {**self.read(), **values})


def setup_project_voice_routes(service: Callable[[], Runner], folder: Optional[str] = None,
                               laptop: Optional[Laptop] = None, **options) -> APIRouter:
    router = APIRouter(prefix="/api/project-voice", tags=["project-voice"], dependencies=[Depends(require_person)])
    data = Path(folder or DATA_DIR)
    place = data / "laptop-voice"
    laptop = laptop or Laptop(place, LaptopMeter(place / "state.json").read)
    settings = VoiceSettings(data / "project_voice" / "settings.json")
    made: dict[str, Store] = {}
    current: dict[str, Conversation] = {}
    writing = {"id": "", "owner": ""}
    starting = asyncio.Lock()

    def store() -> Store:
        if "store" not in made:
            made["store"] = Store(str(data / "project_voice"))
        return made["store"]

    def user(request: Request) -> str:
        owner = require_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(403, "Projects are only for admins")
        return owner

    def project_for(request: Request, project_id: str) -> dict:
        project = service().store.get_project(project_id, user(request))
        if project is None:
            raise HTTPException(404, "Project not found")
        return project

    def talk_for(request: Request, conversation_id: str) -> Conversation:
        owner = user(request)
        talk = current.get(conversation_id)
        if talk is None or talk.owner != owner or talk.ended:
            raise HTTPException(404, "This conversation has ended")
        return talk

    def chosen() -> tuple[str, str, bool]:
        wanted, voices = settings.read(), laptop.state()["voices"]
        voice = wanted["voice"] if wanted["voice"] in voices else next(iter(voices), "")
        return voice, wanted["pause"], wanted["news"]

    async def end(talk: Conversation) -> None:
        await talk.end()
        current.pop(talk.id, None)

    @router.get("")
    def get_state(request: Request) -> dict:
        user(request)
        return {**laptop.state(), "settings": settings.read()}

    @router.post("")
    def post_request(request: Request, body: VoiceRequest) -> dict:
        user(request)
        if body.action == "install":
            if body.voice not in laptop.state()["choices"]:
                raise HTTPException(422, "This voice does not exist")
            settings.change(voice=body.voice)
        try:
            laptop.ask(body.action, **({"voice": body.voice} if body.action == "install" else {}))
        except VoiceError as error:
            raise HTTPException(409, str(error)) from error
        return get_state(request)

    @router.patch("/settings")
    def change_settings(request: Request, body: Settings) -> dict:
        user(request)
        values = body.model_dump(exclude_none=True)
        if "voice" in values and values["voice"] not in laptop.state()["voices"]:
            raise HTTPException(422, "This voice is not on the laptop")
        settings.change(**values)
        for talk in current.values():
            talk.change(*chosen())
        return get_state(request)

    @router.post("/voices/{voice}")
    async def let_hear(request: Request, voice: str) -> Response:
        user(request)
        if voice not in laptop.state()["voices"]:
            raise HTTPException(404, "This voice is not on the laptop")
        try:
            return Response(await laptop.speak(SAMPLE, voice), media_type="audio/wav")
        except VoiceError as error:
            raise HTTPException(502, str(error)) from error

    @router.get("/projects/{project_id}")
    def list_conversations(request: Request, project_id: str) -> dict:
        project_for(request, project_id)
        return {"conversations": store().list(project_id)}

    @router.post("/projects/{project_id}")
    async def begin(request: Request, project_id: str) -> dict:
        project = project_for(request, project_id)
        if project["archived_at"]:
            raise HTTPException(409, "This project is archived. Unarchive it to go on.")
        state = laptop.state()
        if state["status"] != "running" or not state["voices"]:
            raise HTTPException(409, "Voice is not running on the laptop")
        # The laptop hears one conversation at a time.
        async with starting:
            for talk in list(current.values()):
                await end(talk)
            writing["id"] = ""
            try:
                await laptop.begin()
            except VoiceError as error:
                raise HTTPException(502, str(error)) from error
            store().forget_deleted(service().store.get_project)
            talk = Conversation(project, service(), store(), laptop, *chosen(), **options)
            current[talk.id] = talk
        return {"id": talk.id}

    async def sound_of(request: Request) -> bytes:
        sound = bytearray()
        async for piece in request.stream():
            sound += piece
            if len(sound) > MOST_SOUND_BYTES:
                raise HTTPException(413, "Too much sound at once")
        return bytes(sound)

    # Speech that becomes text in a field. The user reads and sends it.

    @router.post("/writing")
    async def begin_writing(request: Request) -> dict:
        owner = user(request)
        if laptop.state()["status"] != "running":
            raise HTTPException(409, "Voice is not running on the laptop")
        async with starting:
            if any(not talk.ended for talk in current.values()):
                raise HTTPException(409, "You are in a voice conversation. End it first.")
            try:
                await laptop.begin()
            except VoiceError as error:
                raise HTTPException(502, str(error)) from error
            writing.update(id=uuid.uuid4().hex, owner=owner)
        return {"id": writing["id"]}

    @router.post("/writing/{writing_id}/sound")
    async def write_down(request: Request, writing_id: str, last: bool = False) -> dict:
        owner = user(request)
        sound = await sound_of(request)
        if not writing["id"] or (writing["id"], writing["owner"]) != (writing_id, owner):
            raise HTTPException(404, "The recording has stopped, because the laptop hears one at a time")
        if last:
            writing["id"] = ""
            sound += SILENCE
        try:
            found = await laptop.listen(sound)
        except VoiceError as error:
            raise HTTPException(502, str(error)) from error
        return {"text": " ".join(found["heard"]), "missed": bool(found.get("missed"))}

    @router.post("/talks/{conversation_id}/sound")
    async def hear(request: Request, conversation_id: str) -> dict:
        talk = talk_for(request, conversation_id)
        sound = await sound_of(request)
        try:
            await talk.hear(sound)
        except VoiceError as error:
            await end(talk)
            raise HTTPException(502, str(error)) from error
        return {}

    @router.get("/talks/{conversation_id}/events")
    async def events(request: Request, conversation_id: str) -> StreamingResponse:
        talk = talk_for(request, conversation_id)

        async def stream():
            yield ": hello\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(talk.events.get(), PING_SECONDS)
                except asyncio.TimeoutError:
                    if talk.ended:
                        return
                    yield ": still here\n\n"
                    continue
                yield f"data: {json.dumps(event)}\n\n"
                if event["type"] == "end":
                    return

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.delete("/talks/{conversation_id}")
    async def stop(request: Request, conversation_id: str) -> dict:
        await end(talk_for(request, conversation_id))
        return {}

    async def stop_talking() -> None:
        for talk in list(current.values()):
            await talk.shutdown()

    router.stop_talking = stop_talking
    return router
