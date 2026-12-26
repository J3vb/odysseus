"""Local models on this laptop: what is there, and which button was clicked.

Odysseus Companion on Windows does the work (scripts/companion_models.py) and checks every
request itself. This side leaves requests as files and tells Odysseus where the server is.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.atomic_io import atomic_write_json
from core.database import ModelEndpoint, SessionLocal
from core.middleware import require_admin
from routes.laptop_meter_routes import LaptopMeter
from routes.odysseus_update_routes import require_person
from src import laptop_switch, local_answers
from src.constants import DATA_DIR

logger = logging.getLogger(__name__)

HUB = "https://huggingface.co"
HOST = "host.docker.internal"
ENDPOINT_NAME = "This laptop"
OVERHEAD_BYTES = 3 * (1 << 30) // 2
MODEL_ACTIONS = ("adopt", "cancel", "resume", "delete", "load", "unload", "reload", "context")
READY = ("ready", "loading", "loaded", "sleeping")
REPO = re.compile(r"[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}")
SPLIT = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
QUANT = re.compile(r"(?:UD-)?(?:IQ|Q)\d(?:_[A-Z0-9]+)*|MXFP4|BF16|F16|F32", re.IGNORECASE)
# Well-known makers of GGUF versions. The maker of the model itself goes before them.
PUBLISHERS = ("unsloth", "bartowski", "ggml-org", "lmstudio-community")
NOT_A_MODEL = re.compile(r"^(mtp|eagle|draft)|imatrix", re.IGNORECASE)


class ModelRequest(BaseModel):
    action: Literal[
        "install", "adopt", "cancel", "resume", "delete", "load", "unload", "reload", "context", "answers", "start", "stop",
        "update",
    ]
    model: str = Field("", max_length=200)
    repo: str = Field("", max_length=200)
    files: list[str] = Field(default_factory=list, max_length=100)
    run: bool = False
    context: int = Field(0, ge=0, le=1 << 24)
    answers: int = Field(1, ge=1, le=max(local_answers.CHOICES))


def group_versions(siblings: list[dict]) -> list[dict]:
    """Turn the files of a Hugging Face model into versions a person can choose from."""
    projectors, groups = [], {}
    for file in siblings:
        path, size = str(file.get("rfilename") or ""), file.get("size") or 0
        name = path.rpartition("/")[2]
        if not name.lower().endswith(".gguf") or NOT_A_MODEL.search(name):
            continue
        if name.lower().startswith("mmproj"):
            projectors.append((path, size))
            continue
        group = groups.setdefault(SPLIT.sub(".gguf", path), {"files": [], "size": 0, "parts": 1})
        group["files"].append(path)
        group["size"] += size
        if split := SPLIT.search(name):
            group["parts"] = int(split[2])
    # Reading images needs one extra file; the 16-bit ones work everywhere.
    projectors.sort(key=lambda item: ("f16" not in item[0].lower(), item[1]))
    extra = projectors[0] if projectors else None
    versions = []
    for path, group in groups.items():
        if len(group["files"]) != group["parts"]:
            continue
        name = path.rpartition("/")[2].removesuffix(".gguf")
        quants = QUANT.findall(name)
        versions.append(
            {
                "id": name,
                "quant": quants[-1].upper() if quants else name,
                "files": sorted(group["files"]) + ([extra[0]] if extra else []),
                "size": group["size"] + (extra[1] if extra else 0),
                "images": bool(extra),
            }
        )
    return sorted(versions, key=lambda version: version["size"])


def fit(size: int, room: int | None, gpu: dict | None) -> str:
    """Compare a model with the memory that is free now and with all the GPU has."""
    if not room or not gpu:
        return "unknown"
    needed = size * 13 // 10 + OVERHEAD_BYTES
    if needed <= room:
        return "fits"
    return "later" if needed <= gpu["total_mb"] << 20 else "too_big"


async def hub_files(repo: str) -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            answer = await client.get(f"{HUB}/api/models/{repo}", params={"blobs": "true"})
    except httpx.HTTPError as error:
        raise HTTPException(502, "Hugging Face does not answer.") from error
    if answer.status_code in (401, 403):
        raise HTTPException(409, "This model does not exist, or needs a Hugging Face login.")
    if answer.status_code == 404:
        raise HTTPException(404, "This model does not exist on Hugging Face.")
    if answer.status_code != 200:
        raise HTTPException(502, f"Hugging Face gave error {answer.status_code}.")
    return answer.json().get("siblings") or []


def same_model(repos: list[str], repo: str) -> list[str]:
    """Leave out changed versions, such as "uncensored" ones, and put well-known makers first."""
    owner, _, name = repo.lower().partition("/")
    names = {name, f"{owner}_{name}", f"meta-{name}"}
    order = (owner, *PUBLISHERS)
    found = []
    for item in repos:
        maker, _, title = item.lower().partition("/")
        if REPO.fullmatch(item) and re.sub(r"[-_.]ggufs?$", "", title) in names:
            found.append((order.index(maker) if maker in order else len(order), item))
    return [item for _, item in sorted(found, key=lambda pair: pair[0])]


async def gguf_repos(repo: str) -> list[str]:
    """Find who made GGUF versions of a model."""
    params = {"filter": ["gguf", f"base_model:quantized:{repo}"], "sort": "downloads", "direction": "-1", "limit": "30"}
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            answer = await client.get(f"{HUB}/api/models", params=params)
    except httpx.HTTPError as error:
        raise HTTPException(502, "Hugging Face does not answer.") from error
    if answer.status_code != 200:
        raise HTTPException(502, f"Hugging Face gave error {answer.status_code}.")
    return same_model([str(item.get("id") or "") for item in answer.json()], repo)


def register_endpoint(port: int, key: str, models: list[str]) -> None:
    """Add the server to the models of Odysseus, or bring what is known up to date."""
    base_url = f"http://{HOST}:{port}/v1"
    with SessionLocal() as db:
        endpoint = db.query(ModelEndpoint).filter(ModelEndpoint.base_url == base_url).first()
        if endpoint is None:
            endpoint = ModelEndpoint(
                id=f"laptop-{uuid.uuid4().hex[:8]}",
                name=ENDPOINT_NAME,
                base_url=base_url,
                is_enabled=True,
                model_type="llm",
                endpoint_kind="local",
                supports_tools=True,
            )
            db.add(endpoint)
        endpoint.api_key = key
        endpoint.cached_models = json.dumps(models)
        db.commit()


class LaptopModels:
    def __init__(self, folder: Path, register=register_endpoint, clock=time.monotonic, switch=laptop_switch):
        self._folder = folder / "laptop-models"
        self._companion = LaptopMeter(self._folder / "state.json", clock)
        self._meter = LaptopMeter(folder / "laptop-meter.json", clock)
        self._register = register
        self._registered = None
        self._switch = switch
        # The same file as llm_core reads through local_answers, when this is the data folder of Odysseus.
        self._answers = local_answers.Answers(self._folder / "answers.json")

    def _keep_registered(self, state: dict) -> None:
        if state.get("server") != "running":
            return
        try:
            key = (self._folder / "key").read_text(encoding="utf-8").strip()
        except OSError:
            return
        ready = [model["id"] for model in state["models"] if model["status"] in READY]
        current = (state["port"], key, ready)
        if not key or current == self._registered:
            return
        try:
            self._register(*current)
        except Exception:
            logger.warning("Could not add the models of this laptop", exc_info=True)
            return
        self._registered = current

    def _here(self, state: dict) -> tuple[str, list[str]] | None:
        """Our address and models, but only while a question to our server gets an answer."""
        if state.get("server") != "running" or not self._registered:
            return None
        port, _, models = self._registered
        return f"http://{HOST}:{port}/v1", models

    def _elsewhere(self, state: dict) -> dict | None:
        here = self._here(state)
        try:
            return self._switch.count_elsewhere(*here) if here else None
        except Exception:
            logger.warning("Could not look for chats that use another server", exc_info=True)
            return None

    def server(self) -> tuple[str, str] | None:
        """The address and the key of our model server, while Odysseus Companion says it runs."""
        state = self._companion.read()
        if not state["available"] or state["stale"] or state.get("server") != "running" or not self._name(state):
            return None
        try:
            key = (self._folder / "key").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return (f"http://{HOST}:{state['port']}/v1", key) if key else None

    def conditions(self) -> dict:
        """If the screen is on and the laptop is on mains power. None is: Odysseus Companion does not say."""
        state = self._companion.read()
        working = state["available"] and not state["stale"]
        return {name: state.get(name) if working else None for name in ("screen", "power")}

    @staticmethod
    def _name(state: dict) -> str:
        """How src/local_answers.py calls our model server, or "" while its port is not known."""
        port = state.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            return ""
        return local_answers.server_of(f"http://{HOST}:{port}/v1")

    def move_here(self) -> None:
        state = self._companion.read()
        here = self._here(state) if state["available"] and not state["stale"] else None
        if not here:
            raise HTTPException(409, "Start the models on this laptop first.")
        self._switch.move_here(*here)

    def read(self) -> dict:
        state = self._companion.read()
        meter = self._meter.read()
        working = state["available"] and not state["stale"]
        if working:
            self._keep_registered(state)
        gpu = meter.get("gpu") if meter["available"] and not meter["stale"] else None
        answers = self._answers.of(self._name(state)) if working else {}
        return {
            "companion": working,
            "server": state.get("server", "stopped") if working else "stopped",
            "error": state.get("error", ""),
            "notice": state.get("notice", ""),
            "build": state.get("build"),
            "engine": state.get("engine"),
            "free_bytes": state.get("free_bytes"),
            "room_bytes": state.get("room_bytes"),
            "models": [{**model, "answers": answers.get(model["id"], 1)} for model in state.get("models", [])],
            "found": state.get("found", []),
            "screen": state.get("screen") if working else None,
            "power": state.get("power") if working else None,
            "gpu": gpu,
            "gpu_use": state.get("gpu_use"),
            "elsewhere": self._elsewhere(state) if working else None,
            "waiting": any(self._folder.glob("requests/*.json")),
        }

    def act(self, request: ModelRequest) -> None:
        now = self.read()
        if not now["companion"]:
            raise HTTPException(409, "Odysseus Companion is not running on the laptop.")
        content = {"action": request.action}
        if request.action == "install":
            if not REPO.fullmatch(request.repo) or not request.files:
                raise HTTPException(422, "This is not a valid model.")
            content |= {"repo": request.repo, "files": request.files, "run": request.run}
        elif request.action in MODEL_ACTIONS:
            known = now["found"] if request.action == "adopt" else now["models"]
            if request.model not in {model["id"] for model in known}:
                raise HTTPException(404, "This model is not on the laptop.")
            content["model"] = request.model
            if request.action == "context":
                content["context"] = request.context
        elif request.action == "answers":
            # Nothing for Odysseus Companion: llama.cpp already has the places, Odysseus only uses more of them.
            return self._choose_answers(request, now)
        # The time in front keeps the clicks in order.
        name = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.json"
        atomic_write_json(str(self._folder / "requests" / name), content)

    def _choose_answers(self, request: ModelRequest, now: dict) -> None:
        model = next((item for item in now["models"] if item["id"] == request.model), None)
        if model is None:
            raise HTTPException(404, "This model is not on the laptop.")
        places = (model.get("slots") or {}).get("count")
        if request.answers not in local_answers.CHOICES:
            raise HTTPException(422, "Choose 1, 2 or 4 answers.")
        if places and request.answers > places:
            raise HTTPException(422, f"This model makes at most {places} answers at the same time.")
        name = self._name(self._companion.read())
        if not name:
            raise HTTPException(409, "Odysseus Companion is not running on the laptop.")
        self._answers.choose(name, request.model, request.answers)

    async def versions(self, repo: str) -> dict:
        if not REPO.fullmatch(repo):
            raise HTTPException(422, "Type it as org/model-name, or paste a Hugging Face link.")
        state = await asyncio.to_thread(self.read)
        versions, source = group_versions(await hub_files(repo)), repo
        if not versions:
            others = await gguf_repos(repo)
            own = f"{repo}-GGUF"
            for other in [own, *(item for item in others if item != own)][:6]:
                try:
                    versions = group_versions(await hub_files(other))
                except HTTPException:
                    continue
                if versions:
                    source = other
                    break
        for version in versions:
            version["fit"] = fit(version["size"], state["room_bytes"], state["gpu"])
        return {"repo": source, "versions": versions, "free_bytes": state["free_bytes"]}


    def hardware(self, system: dict) -> dict:
        """Let the Cookbook rank models for the laptop; the container itself sees no GPU."""
        state = self.read()
        gpu, ram = state["gpu"], self._meter.read().get("ram")
        if not state["companion"] or not gpu or not ram:
            return system
        memory = round(gpu["total_mb"] / 1024, 1)
        return {
            **system,
            "laptop": True,
            "has_gpu": True,
            "backend": "cuda",
            "gpu_name": gpu["name"],
            "gpu_count": 1,
            "gpu_vram_gb": memory,
            "gpus": [{"index": 0, "name": gpu["name"], "vram_gb": memory}],
            "gpu_groups": [],
            "gpu_error": None,
            "unified_memory": False,
            "total_ram_gb": round(ram["total_mb"] / 1024, 1),
            "available_ram_gb": round((ram["total_mb"] - ram["used_mb"]) / 1024, 1),
        }


laptop_models = LaptopModels(Path(DATA_DIR))


def setup_laptop_models_routes(models: LaptopModels | None = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/laptop-models",
        tags=["laptop-models"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )
    laptop = models or laptop_models

    @router.get("")
    def get_models() -> dict:
        return laptop.read()

    @router.post("")
    def post_request(body: ModelRequest) -> dict:
        laptop.act(body)
        return laptop.read()

    @router.post("/move-here")
    def post_move_here() -> dict:
        laptop.move_here()
        return laptop.read()

    @router.get("/versions")
    async def get_versions(repo: str) -> dict:
        return await laptop.versions(repo)

    return router
