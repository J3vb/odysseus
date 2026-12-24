"""Dashboard routes: messages, the Unraid server and the home network. Shown by static/js/dashboard.js.

  GET, POST, DELETE /api/dashboard/alerts          messages, of threads, monitors or agents
  POST              /api/dashboard/alerts/read     mark {id} or {all: true} as read
  GET               /api/dashboard/unraid          the server
  POST              /api/dashboard/unraid/certificate   trust the certificate that the server made itself
  GET               /api/dashboard/network         the addresses of the projects and whether they answer

Unraid is only read, through its official GraphQL API (Unraid 7.2+). The address, the key and the
trusted certificate are UNRAID_URL, UNRAID_API_KEY and UNRAID_CERTIFICATE in Settings, Integrations, Parameters.
"""

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import logging
import os
import ssl
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src.auth_helpers import require_user
from src.parameters import get_parameter, save_parameter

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


class CertificateIn(BaseModel):
    fingerprint: str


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
    """Only the rows of this owner. "" (auth disabled / single-user) sees everything."""
    query = db.query(model)
    if owner:
        query = query.filter(model.owner == owner)
    return query


def setup_dashboard_routes() -> APIRouter:
    router = APIRouter(tags=["dashboard"])

    # ── Messages ──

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
        """Post a message: a signed-in user or an internal tool, not an API token."""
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
        url, api_key = _unraid_url(), get_parameter("UNRAID_API_KEY")
        if not url or not api_key:
            return {"connected": False, "setup": True, "reason": "Your server is not set up yet."}
        return await _unraid_status(url, api_key, get_parameter("UNRAID_CERTIFICATE"))

    # Only a person: a model that could do this could have the key sent to another server.
    @router.post("/api/dashboard/unraid/certificate", dependencies=[Depends(require_admin), Depends(require_person)])
    async def trust_unraid_certificate(payload: CertificateIn) -> Dict[str, Any]:
        certificate = await _shown_certificate(_unraid_url())
        if certificate is None:
            raise HTTPException(409, "Unraid does not answer. Try again later.")
        if _fingerprint(certificate) != payload.fingerprint:
            raise HTTPException(409, "Unraid now shows another certificate. Look at it again.")
        save_parameter("UNRAID_CERTIFICATE", base64.b64encode(certificate).decode())
        return {"status": "success"}

    # ── Network ──

    @router.get("/api/dashboard/network")
    async def get_network_status(request: Request) -> Dict[str, Any]:
        require_user(request)
        require_admin(request)
        devices = _home_addresses()
        if not devices:
            return {"devices": [], "reason": "No devices yet. Add them in the settings of a project: Commands, Can be reached."}
        results = await asyncio.gather(*(_ping_device(d) for d in devices))
        return {"devices": results}

    return router


# ── Network helpers ──

def _home_addresses() -> List[Dict[str, str]]:
    """The list of addresses of src/project_threads/home.py, read without starting a Runner."""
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
    """Knock on port 80 and 443: that needs no extra rights."""
    address = device["address"]
    if address == "laptop":
        # Odysseus itself runs on it.
        return {**device, "name": "This laptop", "online": True}
    try:
        network = ipaddress.ip_network(address, strict=False)
        if network.prefixlen != 32:
            return {**device, "online": None, "note": "a range, not checked"}
        host = str(network.network_address)
    except ValueError:
        return {**device, "online": None, "note": "not a valid address"}

    async def _try(port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=_PING_TIMEOUT)
            writer.close()
            return True
        except ConnectionRefusedError:
            return True  # No web server on this port, but the device does answer.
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


class _UntrustedCertificate(_UnraidError):
    pass


def _unraid_url() -> str:
    url = get_parameter("UNRAID_URL")
    if url and "://" not in url:
        url = f"http://{url}"
    return url.rstrip("/").removesuffix("/graphql")


def _fingerprint(certificate: bytes) -> str:
    return hashlib.sha256(certificate).hexdigest()


async def _shown_certificate(url: str) -> Optional[bytes]:
    """The certificate that the server shows. This sends nothing, so also not the key."""
    try:
        address = httpx.URL(url)
        if address.scheme != "https":
            return None
        shown = await asyncio.to_thread(ssl.get_server_certificate, (address.host, address.port or 443), timeout=5)
        return ssl.PEM_cert_to_DER_cert(shown)
    except (OSError, ValueError, httpx.InvalidURL):
        return None


def _trust_only(certificate: bytes) -> ssl.SSLContext:
    """Accepts this one certificate and no other. The name in it does not matter: it is often not the address."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=certificate)
    return context


def _is_untrusted(error: Optional[BaseException]) -> bool:
    while error is not None:
        if isinstance(error, ssl.SSLCertVerificationError):
            return True
        error = error.__cause__ or error.__context__
    return False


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
        raise _UnraidError("Unraid does not answer in time.") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        if _is_untrusted(error):
            raise _UntrustedCertificate(f"The certificate of Unraid is not valid: {error}") from None
        raise _UnraidError(f"No connection with Unraid: {error}") from None
    if response.is_redirect:
        raise _UnraidError(f"Unraid sends on to {response.headers.get('location', '')}. Put that address in UNRAID_URL.")
    if response.status_code == 404:
        raise _UnraidError("There is no Unraid API at this address. Unraid 7.2 and newer have it.")
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise _UnraidError(f"Unraid gave an unexpected answer (status {response.status_code}).")
    if body.get("errors"):
        first = body["errors"][0] if isinstance(body["errors"], list) else body["errors"]
        message = first.get("message") if isinstance(first, dict) else first
        raise _UnraidError(f"Unraid refuses: {str(message)[:200]}")
    if response.status_code in (401, 403):
        raise _UnraidError("Unraid refuses the API key.")
    if not isinstance(body.get("data"), dict):
        raise _UnraidError(f"Unraid gave no data (status {response.status_code}).")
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


async def _ask_for_trust(url: str, trusted: str, reason: str) -> Dict[str, Any]:
    """What the screen needs to ask the user about the certificate of the server."""
    answer: Dict[str, Any] = {"connected": False, "reason": reason}
    certificate = await _shown_certificate(url)
    # The same certificate again: it is too old, so trusting it once more does not help.
    if certificate is not None and base64.b64encode(certificate).decode() != trusted:
        answer["certificate"] = {"fingerprint": _fingerprint(certificate), "changed": bool(trusted)}
        answer["reason"] = ("Unraid shows another certificate than the one you trust." if trusted else
                            "Unraid uses a certificate that it made itself. Odysseus does not know it yet.")
    return answer


async def _unraid_status(
    url: str, api_key: str, certificate: str = "", transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Dict[str, Any]:
    async def part(client: httpx.AsyncClient, name: str) -> Any:
        data = await _ask_unraid(client, _UNRAID_QUERIES[name])
        try:
            return _UNRAID_READERS[name](data)
        except (KeyError, TypeError, AttributeError, IndexError):
            raise _UnraidError("Unraid gave an unexpected answer.") from None

    try:
        verify = _trust_only(base64.b64decode(certificate)) if certificate else True
    except (binascii.Error, ValueError, ssl.SSLError):
        return {"connected": False, "reason": "UNRAID_CERTIFICATE is not right. Remove it from the parameters."}
    try:
        async with httpx.AsyncClient(base_url=url, headers={"x-api-key": api_key}, timeout=8, transport=transport, verify=verify) as client:
            answers = await asyncio.gather(*(part(client, name) for name in _UNRAID_QUERIES), return_exceptions=True)
    except (httpx.InvalidURL, UnicodeEncodeError):
        return {"connected": False, "reason": "UNRAID_URL or UNRAID_API_KEY is not right."}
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
        for answer in answers:
            if isinstance(answer, _UntrustedCertificate):
                return await _ask_for_trust(url, certificate, str(answer))
        return {"connected": False, "reason": next(iter(missing.values()))}
    return {"connected": True, "url": url, **found, "missing": missing}
