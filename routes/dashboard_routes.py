"""Dashboard routes — meldingen API + Unraid/netwerk status voor de dashboard-startpagina.

Endpoints:
  GET  /api/dashboard/alerts          — meldingen newest-first (eigenaar- scoped)
  POST /api/dashboard/alerts          — een melding plaatsen (thread/monitor/agent)
  POST /api/dashboard/alerts/read     — {id} of {all: true} als gelezen markeren
  DELETE /api/dashboard/alerts        — alles verwijderen
  GET  /api/dashboard/unraid          — Unraid-status
  GET  /api/dashboard/network         — adressen uit de project-threads home-list + ping

De Unraid-koppeling leest alleen, via de officiële GraphQL API (Unraid 7.2+). Adres en
sleutel zijn de parameters UNRAID_URL en UNRAID_API_KEY in Settings, Integrations.
"""

import asyncio
import ipaddress
import logging
import os
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from core.middleware import require_admin
from src.auth_helpers import require_user
from src.parameters import get_parameter

logger = logging.getLogger(__name__)

_ALERT_LEVELS = {"info", "warn", "error"}
_PING_TIMEOUT = 1.5


class AlertIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(default="", max_length=4000)
    source: str = Field(default="", max_length=100)
    level: str = Field(default="info", max_length=20)


class AlertReadIn(BaseModel):
    id: Optional[str] = None
    all: bool = False


def _alert_to_dict(row) -> Dict[str, Any]:
    created = row.created_at
    if created is not None and created.tzinfo is None:
        # Columns store naive UTC (see utcnow_naive in core.database).
        created = created.replace(tzinfo=timezone.utc)
    return {
        "id": row.id,
        "source": row.source or "",
        "title": row.title or "",
        "body": row.body or "",
        "level": row.level or "info",
        "read": bool(row.read),
        "created_at": created.isoformat() if created else None,
    }


def _owner_filter(db, model, owner: str):
    """Eigenaar-scoped query. "" (auth disabled / single-user) sees everything."""
    query = db.query(model)
    if owner:
        query = query.filter(model.owner == owner)
    return query


def setup_dashboard_routes() -> APIRouter:
    router = APIRouter(tags=["dashboard"])

    # ── Meldingen ──

    @router.get("/api/dashboard/alerts")
    def get_alerts(request: Request, limit: int = 50) -> Dict[str, Any]:
        owner = require_user(request)
        limit = max(1, min(limit, 200))
        from core.database import DashboardAlert, SessionLocal
        db = SessionLocal()
        try:
            rows = (_owner_filter(db, DashboardAlert, owner)
                    .order_by(DashboardAlert.created_at.desc(), DashboardAlert.id.desc())
                    .limit(limit).all())
            alerts = [_alert_to_dict(r) for r in rows]
            unread = _owner_filter(db, DashboardAlert, owner).filter(DashboardAlert.read == False).count()  # noqa: E712
            return {"status": "success", "alerts": alerts, "unread": unread}
        finally:
            db.close()

    @router.post("/api/dashboard/alerts")
    def post_alert(request: Request, payload: AlertIn) -> Dict[str, Any]:
        """Een melding plaatsen. Ingelogde gebruiker of internal tool; API-tokens niet."""
        owner = require_user(request)
        title = (payload.title or "").strip()
        if not title:
            raise HTTPException(400, "title is required")
        level = (payload.level or "info").strip().lower()
        if level not in _ALERT_LEVELS:
            raise HTTPException(400, f"level must be one of {sorted(_ALERT_LEVELS)}")
        from core.database import DashboardAlert, SessionLocal
        db = SessionLocal()
        try:
            row = DashboardAlert(
                id=uuid.uuid4().hex,
                owner=owner or None,
                source=(payload.source or "").strip()[:100],
                title=title[:300],
                body=(payload.body or "").strip()[:4000] or None,
                level=level,
                read=False,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            db.add(row)
            db.commit()
            return {"status": "success", "alert": _alert_to_dict(row)}
        finally:
            db.close()

    @router.post("/api/dashboard/alerts/read")
    def mark_alerts_read(request: Request, payload: AlertReadIn) -> Dict[str, Any]:
        owner = require_user(request)
        from core.database import DashboardAlert, SessionLocal
        db = SessionLocal()
        try:
            query = _owner_filter(db, DashboardAlert, owner)
            if payload.all:
                query.filter(DashboardAlert.read == False).update({"read": True})  # noqa: E712
            elif payload.id:
                query.filter(DashboardAlert.id == payload.id).update({"read": True})
            else:
                raise HTTPException(400, "id or all is required")
            db.commit()
            return {"status": "success"}
        finally:
            db.close()

    @router.delete("/api/dashboard/alerts")
    def clear_alerts(request: Request) -> Dict[str, Any]:
        owner = require_user(request)
        from core.database import DashboardAlert, SessionLocal
        db = SessionLocal()
        try:
            _owner_filter(db, DashboardAlert, owner).delete()
            db.commit()
            return {"status": "success"}
        finally:
            db.close()

    # ── Unraid ──

    @router.get("/api/dashboard/unraid")
    async def get_unraid_status(request: Request) -> Dict[str, Any]:
        require_user(request)
        require_admin(request)
        url, api_key = get_parameter("UNRAID_URL"), get_parameter("UNRAID_API_KEY")
        if not url or not api_key:
            return {"connected": False, "setup": True, "reason": "Unraid is nog niet ingesteld."}
        if "://" not in url:
            url = f"http://{url}"
        return await _unraid_status(url.rstrip("/").removesuffix("/graphql"), api_key)

    # ── Netwerk ──

    @router.get("/api/dashboard/network")
    async def get_network_status(request: Request) -> Dict[str, Any]:
        require_user(request)
        require_admin(request)
        devices = _home_addresses()
        if not devices:
            return {"devices": [], "reason": "Nog geen apparaten. Voeg ze toe in de instellingen van een project, bij Commands, Can be reached."}
        results = await asyncio.gather(*(_ping_device(d) for d in devices))
        return {"devices": results}

    return router


# ── Netwerk helpers ──

def _home_addresses() -> List[Dict[str, str]]:
    """De adressenlijst uit src/project_threads/home.py (store), zonder een
    Runner te starten: alleen lezen als projects.db al bestaat."""
    try:
        from src.constants import PROJECT_THREADS_DIR
        db_path = os.path.join(PROJECT_THREADS_DIR, "projects.db")
        if not os.path.exists(db_path):
            return []
        import sqlite3
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT address, name FROM home_addresses ORDER BY rowid").fetchall()
            return [{"address": r["address"], "name": r["name"] or ""} for r in rows]
        finally:
            conn.close()
    except Exception as e:
        logger.debug("home addresses read failed: %s", e)
        return []


async def _ping_device(device: Dict[str, str]) -> Dict[str, Any]:
    """Eén TCP-ping naar poort 80/443 — geen root nodig, geen externe deps."""
    address = device["address"]
    if address == "laptop":
        # Odysseus draait er zelf op.
        return {**device, "name": "Deze laptop", "online": True}
    try:
        network = ipaddress.ip_network(address, strict=False)
        if network.prefixlen != 32:
            return {**device, "online": None, "note": "netwerkbereik — niet apart gepeild"}
        host = str(network.network_address)
    except ValueError:
        return {**device, "online": None, "note": "ongeldig adres"}

    async def _try(port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=_PING_TIMEOUT)
            writer.close()
            return True
        except ConnectionRefusedError:
            return True  # Geen webserver op deze poort, maar het apparaat antwoordt wel.
        except Exception:
            return False

    online = await _try(80) or await _try(443)
    return {**device, "online": online}


# ── Unraid helpers (READ-ONLY) ──

_DISK = "name status temp"
# One request per part: a key without rights for a part, or Docker switched off, then costs only that part.
_UNRAID_QUERIES = {
    "system": "query { info { versions { core { unraid } } } }",
    "load": "query { metrics { cpu { percentTotal } memory { percentTotal } } }",
    "array": (
        "query { array { state capacity { kilobytes { used total } } "
        f"parities {{ {_DISK} }} disks {{ {_DISK} fsSize fsUsed fsFree }} caches {{ {_DISK} fsSize fsUsed fsFree }} }} }}"
    ),
    "parity": "query { array { parityCheckStatus { status progress errors } } }",
    "docker": "query { docker { containers { names state status } } }",
    "vms": "query { vms { domains { name state } } }",
}


class _UnraidError(Exception):
    pass


def _number(value: Any) -> Optional[float]:
    """Unraid sends big numbers as text, and nothing or NaN for a disk that sleeps."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _bytes(kilobytes: Any) -> Optional[float]:
    number = _number(kilobytes)
    return None if number is None else number * 1024


async def _ask_unraid(client: httpx.AsyncClient, query: str) -> Dict[str, Any]:
    try:
        response = await client.post("/graphql", json={"query": query})
    except httpx.TimeoutException:
        raise _UnraidError("Unraid antwoordt niet op tijd.") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise _UnraidError(f"Geen verbinding met Unraid: {error}") from None
    if response.is_redirect:
        raise _UnraidError(f"Unraid stuurt door naar {response.headers.get('location', '')}. Zet dat adres in UNRAID_URL.")
    if response.status_code == 404:
        raise _UnraidError("Op dit adres is geen Unraid API. Die zit in Unraid 7.2 en nieuwer.")
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise _UnraidError(f"Unraid gaf een onverwacht antwoord (status {response.status_code}).")
    if body.get("errors"):
        first = body["errors"][0] if isinstance(body["errors"], list) else body["errors"]
        message = first.get("message") if isinstance(first, dict) else first
        raise _UnraidError(f"Unraid weigert: {str(message)[:200]}")
    if response.status_code in (401, 403):
        raise _UnraidError("Unraid weigert de API-sleutel.")
    if not isinstance(body.get("data"), dict):
        raise _UnraidError(f"Unraid gaf geen gegevens (status {response.status_code}).")
    return body["data"]


def _disk(disk: Dict[str, Any], kind: str) -> Dict[str, Any]:
    return {
        "name": disk.get("name") or "", "kind": kind, "status": disk.get("status") or "", "temp": _number(disk.get("temp")),
        "size": _bytes(disk.get("fsSize")), "used": _bytes(disk.get("fsUsed")), "free": _bytes(disk.get("fsFree")),
    }


def _read_array(data: Dict[str, Any]) -> Dict[str, Any]:
    array = data["array"]
    capacity = array["capacity"]["kilobytes"]
    disks = [_disk(disk, kind) for kind, field in (("parity", "parities"), ("data", "disks"), ("cache", "caches"))
             for disk in array.get(field) or [] if disk.get("status") != "DISK_NP"]
    return {"state": array["state"], "used": _bytes(capacity["used"]), "total": _bytes(capacity["total"]), "disks": disks}


def _read_load(data: Dict[str, Any]) -> Dict[str, Any]:
    metrics = data["metrics"]
    return {part: _number((metrics.get(part) or {}).get("percentTotal")) for part in ("cpu", "memory")}


def _read_docker(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"name": (item.get("names") or ["?"])[0].lstrip("/"), "state": item.get("state") or "", "status": item.get("status") or ""}
            for item in data["docker"]["containers"]]


_UNRAID_READERS: Dict[str, Callable[[Dict[str, Any]], Any]] = {
    "system": lambda data: {"version": data["info"]["versions"]["core"]["unraid"]},
    "load": _read_load,
    "array": _read_array,
    "parity": lambda data: data["array"]["parityCheckStatus"],
    "docker": _read_docker,
    "vms": lambda data: [{"name": item.get("name") or "", "state": item["state"]} for item in (data["vms"] or {}).get("domains") or []],
}


async def _unraid_status(url: str, api_key: str, transport: Optional[httpx.AsyncBaseTransport] = None) -> Dict[str, Any]:
    async def part(client: httpx.AsyncClient, name: str) -> Any:
        data = await _ask_unraid(client, _UNRAID_QUERIES[name])
        try:
            return _UNRAID_READERS[name](data)
        except (KeyError, TypeError, AttributeError, IndexError):
            raise _UnraidError("Unraid gaf een onverwacht antwoord.") from None

    try:
        async with httpx.AsyncClient(base_url=url, headers={"x-api-key": api_key}, timeout=8, transport=transport) as client:
            answers = await asyncio.gather(*(part(client, name) for name in _UNRAID_QUERIES), return_exceptions=True)
    except (httpx.InvalidURL, UnicodeEncodeError):
        return {"connected": False, "reason": "UNRAID_URL of UNRAID_API_KEY klopt niet."}
    found: Dict[str, Any] = {}
    missing: Dict[str, str] = {}
    for name, answer in zip(_UNRAID_QUERIES, answers):
        if isinstance(answer, _UnraidError):
            missing[name] = str(answer)
        elif isinstance(answer, BaseException):
            raise answer
        else:
            found[name] = answer
    if not found:
        return {"connected": False, "reason": next(iter(missing.values()))}
    return {"connected": True, "url": url, **found, "missing": missing}
