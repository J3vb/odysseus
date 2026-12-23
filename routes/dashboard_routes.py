"""Dashboard routes — meldingen API + Unraid/netwerk status voor de dashboard-startpagina.

Endpoints:
  GET  /api/dashboard/alerts          — meldingen newest-first (eigenaar- scoped)
  POST /api/dashboard/alerts          — een melding plaatsen (thread/monitor/agent)
  POST /api/dashboard/alerts/read     — {id} of {all: true} als gelezen markeren
  DELETE /api/dashboard/alerts        — alles verwijderen
  GET  /api/dashboard/unraid          — Unraid-status (placeholder zonder UNRAID_URL)
  GET  /api/dashboard/network         — adressen uit de project-threads home-list + ping

De Unraid-koppeling is READ-ONLY en volgt docs/unraid-api-research.md:
klassieke endpoints (REST) en de officiële GraphQL API (Unraid 7.2+), beide
met een API-sleutel uit UNRAID_API_KEY. Zonder UNRAID_URL in de omgeving is
het een placeholder ("niet verbonden").
"""

import ipaddress
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from core.middleware import require_admin
from src.auth_helpers import require_user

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
    def get_unraid_status(request: Request) -> Dict[str, Any]:
        require_user(request)
        require_admin(request)
        url = (os.getenv("UNRAID_URL") or "").strip().rstrip("/")
        if not url:
            return {"connected": False, "reason": "Geen UNRAID_URL ingesteld — Unraid is niet verbonden."}
        try:
            return _unraid_status(url, os.getenv("UNRAID_API_KEY", ""))
        except Exception as e:
            logger.debug("Unraid status failed: %s", e)
            return {"connected": False, "reason": f"Unraid niet bereikbaar: {e}"}

    # ── Netwerk ──

    @router.get("/api/dashboard/network")
    async def get_network_status(request: Request) -> Dict[str, Any]:
        require_user(request)
        require_admin(request)
        devices = _home_addresses()
        if not devices:
            return {"devices": [], "reason": "Geen adressen geconfigureerd in project-threads (Home)."}
        import asyncio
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
    import asyncio
    address = device["address"]
    if address == "laptop":
        host = "host.docker.internal"
    else:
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
        except Exception:
            return False

    online = await _try(80) or await _try(443)
    return {**device, "online": online}


# ── Unraid helpers (READ-ONLY) ──

def _unraid_status(url: str, api_key: str) -> Dict[str, Any]:
    """Probeer eerst de klassieke REST-endpoints, anders de officiële
    GraphQL API (Unraid 7.2+). Alles read-only, korte timeouts."""
    import httpx
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    out: Dict[str, Any] = {"connected": True, "url": url}

    with httpx.Client(timeout=4, headers=headers) as client:
        # 1) Systeeminfo (klassiek: /api/version of /web_api.php)
        info = None
        for path in ("/api/version", "/web_api.php"):
            try:
                r = client.get(url + path)
                if r.status_code == 200:
                    info = r.json()
                    break
            except Exception:
                continue
        if info:
            out["system"] = {k: info.get(k) for k in ("version", "cpu_temp", "cpu_load", "cpu_core_load",
                                                       "parity_check", "parity_check_status") if k in info}

        # 2) Disks (klassiek: /api/disks)
        try:
            r = client.get(url + "/api/disks")
            if r.status_code == 200:
                disks = r.json().get("disks", [])
                out["disks"] = [{
                    "name": d.get("name"), "temp": d.get("temp"), "temp_unit": d.get("temp_unit"),
                    "use_size": d.get("use_size"), "free_size": d.get("free_size"),
                    "fs_size": d.get("fs_size"), "parity": d.get("parity") == "1",
                    "status": d.get("disk_filter") or d.get("state", ""),
                } for d in disks]
        except Exception as e:
            logger.debug("Unraid disks failed: %s", e)

        # 3) Services (docker) — klassiek /api/docker/containers
        try:
            r = client.get(url + "/api/docker/containers")
            if r.status_code == 200:
                containers = r.json().get("containers", [])
                out["services"] = [{
                    "name": c.get("names"), "state": c.get("state"),
                    "status": c.get("status"), "uptime": c.get("uptime"),
                } for c in containers]
        except Exception as e:
            logger.debug("Unraid docker failed: %s", e)

        # 4) Back-up: shares zijn bereikbaar?
        try:
            r = client.get(url + "/api/shares")
            if r.status_code == 200:
                out["shares"] = [s.get("name") for s in r.json().get("shares", [])][:20]
        except Exception as e:
            logger.debug("Unraid shares failed: %s", e)

    # 5) Fallback: officiële GraphQL API (Unraid 7.2+)
    if not any(k in out for k in ("system", "disks", "services")):
        try:
            gql = client.post(url + "/graphql",
                              json={"query": "{ system { name version cpuTemperature } }"},
                              headers={**headers, "Content-Type": "application/json"})
            if gql.status_code == 200 and gql.json().get("data"):
                out["graphql"] = gql.json()["data"]
        except Exception as e:
            logger.debug("Unraid GraphQL failed: %s", e)

    if not any(k in out for k in ("system", "disks", "services", "graphql")):
        out["connected"] = False
        out["reason"] = ("Server bereikbaar, maar geen bekende API-endpoints beantwoord "
                         "(Unraid 7.2+ GraphQL of klassieke REST vereist).")
    return out