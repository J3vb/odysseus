"""Proactive alerts & notifications for Dashboard Alerts, Companion and ntfy."""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote, urlparse

import httpx

from src.prompt_security import GUARD_CLOSE, GUARD_OPEN, _escape_guard_markers

from .store import find_secret, redact
from .tools import ToolError, _cut, _schema, _text

logger = logging.getLogger(__name__)

TOOL = "manage_alerts"
LEVELS = ("info", "warn", "error")
ACTIONS = ("send", "list", "mark_read")
MAX_TITLE_CHARS = 300
MAX_BODY_CHARS = 4000
MAX_SOURCE_CHARS = 100
MAX_LIST_ALERTS = 50
RATE_LIMIT_PER_MINUTE = 10
DEDUP_WINDOW_SECONDS = 3600
NTFY_TIMEOUT_S = 4.0

_NTFY_PRIORITY = {"info": "default", "warn": "high", "error": "urgent"}
_NTFY_TAGS = {"info": "bell", "warn": "warning", "error": "rotating_light"}
_UNTRUSTED_READS = frozenset({
    "web_search", "read_page", "read_file", "search_files", "run_command",
    "list_problems", "read_project", "read_thread", "search_brain", "read_brain",
    "read_skill",
})

MANAGE_ALERTS = _schema(
    TOOL,
    "Send a warning or update to the user's Dashboard Alerts (and desktop/phone notifications for warn or error), "
    "list recent alerts to avoid duplicates, or mark alerts as read. Use 'send' in scheduled checks or monitors "
    "only when there is real news or a problem to report.",
    {
        "action": {
            "type": "string",
            "enum": list(ACTIONS),
            "description": "What to do: 'send' a new alert, 'list' recent alerts, or 'mark_read'. Defaults to 'send' if title is given, else 'list'.",
        },
        "title": _text(f"Alert title (required for 'send', max {MAX_TITLE_CHARS} chars)"),
        "body": _text(f"Optional alert detail (for 'send', max {MAX_BODY_CHARS} chars)"),
        "level": {
            "type": "string",
            "enum": list(LEVELS),
            "description": "Alert severity: 'info' (default), 'warn', or 'error'.",
        },
        "notify": {
            "type": "boolean",
            "description": "Also push desktop/phone notification when true, or by default for 'warn' and 'error'.",
        },
        "alert_id": _text("For 'mark_read': id of an alert, or 'all' to mark all unread alerts as read"),
        "unread_only": {
            "type": "boolean",
            "description": "For 'list': only include unread alerts (default false).",
        },
    },
    (),
)

ALERT_TOOLS = [MANAGE_ALERTS]


def _guard(text: str) -> str:
    return f"{GUARD_OPEN}\n{_escape_guard_markers(text)}\n{GUARD_CLOSE}"


def source_of(project: dict, chat: dict) -> str:
    """Compute a truthful alert source from (project, chat), never from model arguments."""
    if project.get("is_dashboard"):
        raw = "Dashboard"
    elif chat.get("kind") == "thread":
        raw = f"{project.get('name') or 'Project'} › {chat.get('title') or 'Thread'}"
    else:
        raw = str(project.get("name") or "Project")
    return " ".join(raw.split())[:MAX_SOURCE_CHARS]


def _alert_to_dict(row) -> dict[str, Any]:
    created = row.created_at
    if created is not None and created.tzinfo is None:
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


def _owner_query(db, model, owner: str):
    query = db.query(model)
    if owner:
        return query.filter(model.owner == owner)
    return query.filter((model.owner.is_(None)) | (model.owner == ""))


def _parse_bool(value: Any, default: Optional[bool] = False) -> Optional[bool]:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no", ""):
            return False
    return bool(value)


def _ntfy_integration(integrations: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for item in integrations or []:
        if not isinstance(item, dict):
            continue
        is_ntfy = item.get("preset") == "ntfy" or (item.get("name") or "").strip().lower() == "ntfy"
        if is_ntfy and item.get("enabled", True) and (item.get("base_url") or "").strip():
            return item
    return None


def send_ntfy(alert: dict[str, Any], *, timeout: float = NTFY_TIMEOUT_S) -> bool:
    """Best-effort ntfy push when configured and enabled. Never raises."""
    try:
        from src.integrations import load_integrations
        from src.settings import load_settings
        from src.url_safety import check_outbound_url

        intg = _ntfy_integration(load_integrations())
        if not intg:
            return False
        settings = load_settings()
        raw_base = (intg.get("base_url") or "").strip()
        parsed = urlparse(raw_base)
        base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else raw_base.rstrip("/")
        topic = (settings.get("reminder_ntfy_topic") or "Reminders").strip().strip("/") or "Reminders"
        full_url = f"{base}/{quote(topic, safe='-_')}"

        block_private = os.getenv("REMINDER_WEBHOOK_BLOCK_PRIVATE_IPS", "false").lower() == "true"
        ok, reason = check_outbound_url(full_url, block_private=block_private)
        if not ok:
            logger.warning("Alerts ntfy URL rejected: %s", reason)
            return False

        level = str(alert.get("level") or "info").lower()
        source = str(alert.get("source") or "").strip()
        title = str(alert.get("title") or "Odysseus Alert").strip()
        raw_header = f"[{source}] {title}" if source else title
        clean_title = " ".join(raw_header.splitlines()).encode("ascii", "replace").decode("ascii")[:200] or "Odysseus Alert"
        body = (str(alert.get("body") or "").strip() or title).encode("utf-8")

        headers = {
            "Title": clean_title,
            "Priority": _NTFY_PRIORITY.get(level, "default"),
            "Tags": _NTFY_TAGS.get(level, "bell"),
        }
        api_key = intg.get("api_key") or ""
        auth_type = (intg.get("auth_type") or "none").lower()
        if api_key:
            if auth_type == "header":
                headers[intg.get("auth_header") or "Authorization"] = api_key
            else:
                headers["Authorization"] = f"Bearer {api_key}"

        with httpx.Client(timeout=timeout) as client:
            resp = client.post(full_url, content=body, headers=headers)
        if not resp.is_success:
            logger.warning("Alerts ntfy returned HTTP %s", resp.status_code)
            return False
        return True
    except Exception as exc:
        logger.warning("Alerts ntfy push failed: %s", exc)
        return False


class Alerts:
    names = frozenset({TOOL})

    def __init__(
        self,
        runner=None,
        *,
        store=None,
        on_notify: Optional[Callable[[dict[str, Any]], None]] = None,
        ntfy: Optional[Callable[[dict[str, Any]], Any]] = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._runner = runner
        self._store = store if store is not None else (runner.store if runner is not None else None)
        self.on_notify: Optional[Callable[[dict[str, Any]], None]] = on_notify
        self.ntfy: Callable[[dict[str, Any]], Any] = ntfy or send_ntfy
        self._now = now
        self._lock = threading.Lock()

    def _secrets(self, known_secrets: Optional[Iterable[str]]) -> tuple[str, ...]:
        if known_secrets is not None:
            return tuple(known_secrets)
        if self._store is not None:
            return tuple(getattr(self._store, "known_secrets", ()) or ())
        return ()

    def call(
        self,
        project: dict,
        chat: dict,
        arguments: dict,
        *,
        known_secrets: Optional[Iterable[str]] = None,
    ) -> tuple[str, dict[str, Any]]:
        """Execute manage_alerts and return (model_text, metadata)."""
        if not isinstance(arguments, dict):
            raise ToolError("arguments must be a JSON object")
        raw_action = arguments.get("action")
        if raw_action is None or str(raw_action).strip() == "":
            action = "send" if isinstance(arguments.get("title"), str) and arguments["title"].strip() else "list"
        else:
            action = str(raw_action).strip().lower()
        if action not in ACTIONS:
            raise ToolError(f"action must be one of {', '.join(ACTIONS)}")

        secrets = self._secrets(known_secrets)
        if action == "send":
            return self._send(project, chat, arguments, secrets)
        if action == "list":
            return self._list(project, arguments, secrets)
        return self._mark_read(project, chat, arguments)

    def _send(
        self,
        project: dict,
        chat: dict,
        arguments: dict,
        secrets: tuple[str, ...],
    ) -> tuple[str, dict[str, Any]]:
        raw_title = arguments.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise ToolError("title is required")
        raw_body_val = arguments.get("body")
        if raw_body_val is None:
            raw_body = ""
        elif isinstance(raw_body_val, str):
            raw_body = raw_body_val
        else:
            raw_body = str(raw_body_val)

        if find_secret(f"{raw_title}\n{raw_body}", secrets):
            raise ToolError("This alert holds a password or key, so it was not sent.")

        level = str(arguments.get("level") or "info").strip().lower()
        if level not in LEVELS:
            raise ToolError(f"level must be one of {', '.join(LEVELS)}")

        notify_opt = _parse_bool(arguments.get("notify"), default=None)
        should_notify = (level in ("warn", "error")) if notify_opt is None else notify_opt

        title = " ".join(redact(raw_title, secrets).split())[:MAX_TITLE_CHARS]
        if not title:
            raise ToolError("title is required")
        body = redact(raw_body, secrets).strip()[:MAX_BODY_CHARS]
        source = redact(source_of(project, chat), secrets).strip()[:MAX_SOURCE_CHARS]
        owner = str(project.get("owner") or "")

        from core.database import DashboardAlert, SessionLocal

        now_dt = datetime.fromtimestamp(self._now(), timezone.utc).replace(tzinfo=None)
        dedup_cutoff = now_dt - timedelta(seconds=DEDUP_WINDOW_SECONDS)
        rate_cutoff = now_dt - timedelta(seconds=60)

        with self._lock:
            db = SessionLocal()
            try:
                existing = (
                    _owner_query(db, DashboardAlert, owner)
                    .filter(
                        DashboardAlert.read.is_(False),
                        DashboardAlert.source == source,
                        DashboardAlert.title == title,
                        DashboardAlert.created_at >= dedup_cutoff,
                    )
                    .order_by(DashboardAlert.created_at.desc(), DashboardAlert.id.desc())
                    .first()
                )
                if existing is not None:
                    if body:
                        existing.body = body
                    existing.level = level
                    existing.created_at = now_dt
                    db.commit()
                    db.refresh(existing)
                    alert_dict = _alert_to_dict(existing)
                    return (
                        f"Updated existing unread alert {alert_dict['id']} ({alert_dict['level']}): {alert_dict['title']}",
                        {"alert": alert_dict, "deduplicated": True, "notified": False},
                    )

                recent_count = (
                    _owner_query(db, DashboardAlert, owner)
                    .filter(DashboardAlert.created_at >= rate_cutoff)
                    .count()
                )
                if recent_count >= RATE_LIMIT_PER_MINUTE:
                    raise ToolError("Too many alerts sent recently. Wait a minute before sending more.")

                row = DashboardAlert(
                    id=uuid.uuid4().hex,
                    owner=owner or None,
                    source=source,
                    title=title,
                    body=body or None,
                    level=level,
                    read=False,
                    created_at=now_dt,
                )
                db.add(row)
                db.commit()
                db.refresh(row)
                alert_dict = _alert_to_dict(row)
            finally:
                db.close()

        if should_notify:
            self._dispatch_notifications(alert_dict)

        return (
            f"Sent {level} alert {alert_dict['id']} from {source}: {alert_dict['title']}",
            {"alert": alert_dict, "deduplicated": False, "notified": should_notify},
        )

    def _dispatch_notifications(self, alert_dict: dict[str, Any]) -> None:
        if callable(self.on_notify):
            try:
                self.on_notify(dict(alert_dict))
            except Exception:
                logger.warning("Alert on_notify callback failed", exc_info=True)
        if callable(self.ntfy):
            try:
                self.ntfy(dict(alert_dict))
            except Exception:
                logger.warning("Alert ntfy push failed", exc_info=True)

    def _list(
        self,
        project: dict,
        arguments: dict,
        secrets: tuple[str, ...],
    ) -> tuple[str, dict[str, Any]]:
        owner = str(project.get("owner") or "")
        unread_only = bool(_parse_bool(arguments.get("unread_only"), default=False))

        from core.database import DashboardAlert, SessionLocal

        db = SessionLocal()
        try:
            query = _owner_query(db, DashboardAlert, owner)
            if unread_only:
                query = query.filter(DashboardAlert.read.is_(False))
            rows = (
                query.order_by(DashboardAlert.created_at.desc(), DashboardAlert.id.desc())
                .limit(MAX_LIST_ALERTS)
                .all()
            )
            alerts = [_alert_to_dict(row) for row in rows]
        finally:
            db.close()

        if not alerts:
            text = _guard("No unread alerts." if unread_only else "No alerts.")
            return text, {"alerts": []}

        lines: list[str] = []
        for item in alerts:
            status = "unread" if not item["read"] else "read"
            when = item["created_at"] or "unknown"
            src = redact(item["source"] or "unknown", secrets)
            title = redact(item["title"], secrets)
            body = redact(item["body"], secrets)
            header = f"- [{item['id']}] ({item['level']}, {status}, from {src}, {when}) {title}"
            lines.append(f"{header}\n  {body}" if body else header)
        return _guard(_cut("\n".join(lines))), {"alerts": alerts}

    def _check_mark_read(self, project: dict, chat: dict) -> None:
        if not project.get("is_dashboard"):
            raise ToolError("Only the Dashboard can mark alerts as read.")
        if self._store is None or not chat.get("id"):
            return
        try:
            messages = self._store.list_messages(chat["id"])
        except Exception:
            return
        if not messages:
            return
        for message in reversed(messages):
            meta = message.get("meta") or {}
            if message.get("role") == "user":
                if meta.get("from"):
                    raise ToolError("Only a direct request from the user can mark alerts as read.")
                return
            if meta.get("name") in _UNTRUSTED_READS or meta.get("web") or meta.get("connection"):
                raise ToolError("Cannot mark alerts as read after reading external content.")

    def _mark_read(self, project: dict, chat: dict, arguments: dict) -> tuple[str, dict[str, Any]]:
        self._check_mark_read(project, chat)
        raw_id = arguments.get("alert_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ToolError("alert_id is required (pass an alert id or 'all')")
        target_id = raw_id.strip()
        owner = str(project.get("owner") or "")

        from core.database import DashboardAlert, SessionLocal

        db = SessionLocal()
        try:
            if target_id.lower() == "all":
                count = (
                    _owner_query(db, DashboardAlert, owner)
                    .filter(DashboardAlert.read.is_(False))
                    .update({"read": True}, synchronize_session=False)
                )
                db.commit()
                return f"Marked {count} alert(s) as read.", {"marked_read": count, "all": True}

            row = _owner_query(db, DashboardAlert, owner).filter(DashboardAlert.id == target_id).first()
            if row is None:
                raise ToolError("This alert does not exist.")
            if row.read:
                return f"Alert {target_id} is already read.", {"marked_read": 0, "alert_id": target_id}
            row.read = True
            db.commit()
            return f"Marked alert {target_id} as read.", {"marked_read": 1, "alert_id": target_id}
        finally:
            db.close()
