"""The Anthropic API credit: how much of this month's credit is left. An estimate, never a balance.

Anthropic has no endpoint for the credit balance. So the user fills in the monthly amount, the renewal day,
the starting balance and its date in Settings, and Odysseus counts the costs since that moment from the
Usage and Cost Analytics API (beta, needs an Admin API key). Amounts arrive as decimal strings in cents.
Costs arrive late and can be partial, so everything here is shown as an estimate.

After the expiry date the period rolls forward by itself: a new month starts at the full monthly amount
minus the costs since that moment. The starting balance stays correctable by hand.

The admin key is stored encrypted (src/parameters.py, `enc:` prefix) and never leaves this file:
not in a log, not in an answer to the page.
"""

import calendar
import logging
import math
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src.parameters import delete_parameter, get_parameter, save_parameter

logger = logging.getLogger(__name__)

_COST_URL = "https://api.anthropic.com/v1/organizations/analytics/cost"
_HEADERS = {"anthropic-version": "2026-10-21", "anthropic-beta": "analytics-usage-cost-2026-08-24"}
# One request covers at most 31 days and looks back at most 365 days (docs, checked 2026-12-26).
_MAX_SPAN_DAYS = 30
_EARLIEST = datetime(2026, 1, 1, tzinfo=timezone.utc)

_KEY = "CLAUDE_CREDIT_ADMIN_KEY"
_MONTHLY = "CLAUDE_CREDIT_MONTHLY"
_DAY = "CLAUDE_CREDIT_DAY"
_START_BALANCE = "CLAUDE_CREDIT_START_BALANCE"
_SINCE = "CLAUDE_CREDIT_SINCE"
_EXPIRES = "CLAUDE_CREDIT_EXPIRES"

DEFAULT_MONTHLY = 200.00
DEFAULT_START_BALANCE = 191.81
DEFAULT_DAY = 17
DEFAULT_EXPIRES = "2027-01-17T06:47:00+01:00"

# Short, calm sentences for the page. Never the error of httpx: that could hold parts of a request.
# The key is a Console Admin key or a service account key with the admin role (docs, 2026-12-26),
# so the texts name both and never a prefix like "sk-ant-admin01-".
_NO_KEY = ("Add the Anthropic admin key to see the credit. Use a Console Admin key, or a service "
           "account key with the admin role.")
_NO_ANSWER = "Anthropic does not answer. Try again later."
_KEY_UNKNOWN = "Anthropic does not recognise this key. Check it in the credit settings."
_NO_ACCESS = ("This key does not work for the cost API. It may lack the admin role, or API access "
              "may be off. Check it in the credit settings.")
_NOT_FOUND = ("Anthropic does not know this cost API address (404). The address and the beta are fixed "
              "in Odysseus, so this is not a problem with your key.")
_STRANGE_KEY = "The key has a strange character in it. Copy it again."
_OWN_ERROR = "The credit could not be checked. Try again later."


def _safe_detail(response, key: str) -> str:
    """A short reason from an Anthropic error body, cleaned so nothing of the key can come along:
    only printable ASCII, no token that looks like a key, at most 140 characters. "" when there is
    nothing safe to show. Anthropic can echo parts of the request, so this stays strict."""
    try:
        body = response.json()
    except (ValueError, AttributeError):
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    text = error.get("message") if isinstance(error, dict) else None
    if not isinstance(text, str):
        return ""
    text = "".join(ch for ch in text if ch.isprintable() and ch.isascii())
    if key and key in text:
        return ""  # Anthropic echoed the stored key, however it is shaped: show nothing of it
    text = re.sub(r"sk-[A-Za-z0-9_-]+", "", text)  # anything that looks like a key, however long
    text = re.sub(r"\s+", " ", text).strip(" -:")[:140]
    if not text:
        return ""
    return text


class CreditError(Exception):
    """A reason for the page that is safe to show: one short sentence, nothing else."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class CreditSettings(BaseModel):
    admin_key: str | None = None
    monthly: float | None = None
    day: int | None = None
    start_balance: float | None = None
    since: str | None = None
    expires: str | None = None


def _parse_time(text: str) -> datetime | None:
    """An ISO date or datetime with an optional offset. Naive times are taken as UTC."""
    try:
        at = datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at


def _add_months(at: datetime, months: int) -> datetime:
    month = at.month - 1 + months
    year, month = at.year + month // 12, month % 12 + 1
    return at.replace(year=year, month=month, day=min(at.day, calendar.monthrange(year, month)[1]))


def _next_renewal(now: datetime, day: int) -> datetime:
    """The next time the credit renews: `day` at 00:00 UTC, after now."""
    for months in range(0, 3):
        month = now.month - 1 + months
        year = now.year + month // 12
        at = datetime(year, month % 12 + 1, min(day, calendar.monthrange(year, month % 12 + 1)[1]), tzinfo=timezone.utc)
        if at > now:
            return at
    return _add_months(now.replace(day=1), 3)  # cannot happen with day 1..28, but never an empty answer


def read_settings() -> dict:
    """What the page may see. The admin key stays here, behind `key_set`."""
    def number(name: str, default: float) -> float:
        try:
            return float(get_parameter(name) or default)
        except ValueError:
            return default

    return {
        "key_set": bool(get_parameter(_KEY)),
        "monthly": number(_MONTHLY, DEFAULT_MONTHLY),
        "day": int(number(_DAY, DEFAULT_DAY)),
        "start_balance": number(_START_BALANCE, DEFAULT_START_BALANCE),
        "since": get_parameter(_SINCE),
        "expires": get_parameter(_EXPIRES) or DEFAULT_EXPIRES,
    }


def current_period(now: datetime, day: int, expires: str) -> tuple[datetime, datetime, bool]:
    """(start, end, renewed) of the monthly period now in.

    With an expiry date the period ends there. When it has passed, a new month starts anchored at that
    date, and the renewal day sets the new end — and keeps setting it from then on. Without one (or with
    "auto") the renewal day sets both ends."""
    text = (expires or "").strip()
    end = None if text in ("", "auto") else _parse_time(text)
    if end is not None and end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    if end is not None and now <= end:
        return _add_months(end, -1), end, False
    if end is None:
        end = _next_renewal(now, day)
        return _add_months(end, -1), end, False
    # The expiry has passed: the costs count from it, and the renewal day ends each new month.
    renewed = end
    end = _next_renewal(renewed, day)
    while now > end:
        renewed = end
        end = _next_renewal(renewed, day)
    return renewed, end, True


def _cost_since(key: str, starting_at: datetime, now: datetime | None = None) -> dict:
    """The cost in USD from `starting_at` to now, in chunks of at most 30 days (one request covers
    at most 31 days). Amounts are decimal strings in cents: "41280.000000" is $412.80 (docs, 2026-12-26)."""
    # Anthropic rounds both ends down to the hour. Within the first hour there is nothing to ask yet.
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    total, currency, refreshed = 0.0, "USD", None
    start = starting_at.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    while start < now:
        end = min(start + timedelta(days=_MAX_SPAN_DAYS), now)
        try:
            response = httpx.get(_COST_URL, params={"starting_at": start.isoformat(), "ending_at": end.isoformat()},
                                 headers={**_HEADERS, "x-api-key": key}, timeout=20)
        except httpx.HTTPError:
            raise CreditError(_NO_ANSWER) from None
        except UnicodeError:
            # A character that cannot be in a header, such as an invisible space that was pasted along.
            raise CreditError(_STRANGE_KEY) from None
        if response.status_code >= 400:
            # Only the status code goes in the log: never the key, never the request.
            logger.warning("Claude credit check: Anthropic answered %s", response.status_code)
            base = {401: _KEY_UNKNOWN, 403: _NO_ACCESS, 404: _NOT_FOUND}.get(response.status_code, _OWN_ERROR)
            detail = _safe_detail(response, key)
            raise CreditError(f"{base} Anthropic says: {detail}." if detail else base)
        try:
            body = response.json()
        except (ValueError, AttributeError):
            raise CreditError(_OWN_ERROR) from None
        # No "data" list, or a row without a readable amount: that is not a number we may show.
        # Counting it as $0.00 would invent a balance, so this stays a calm error.
        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise CreditError(_OWN_ERROR)
        for row in body["data"]:
            cost = (row or {}).get("cost") if isinstance(row, dict) else None
            if not isinstance(cost, dict) or "amount" not in cost:
                raise CreditError(_OWN_ERROR)
            try:
                amount = float(cost["amount"])
            except (TypeError, ValueError):
                raise CreditError(_OWN_ERROR) from None
            if not math.isfinite(amount):
                raise CreditError(_OWN_ERROR)
            total += amount
            currency = cost.get("currency") or currency
        refreshed = body.get("data_refreshed_at") or refreshed
        start = end
    return {"amount": round(total / 100.0, 2), "currency": currency, "refreshed_at": refreshed}


class CostCache:
    """At most one successful fetch per minute per starting point, also when requests come at the
    same time: one fetch runs at a time, and everyone waiting behind it takes its result. After an
    error it waits 15 s before trying again. Anthropic refreshes its data only every few hours."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._at, self._anchor, self._value = 0.0, None, None
        self._error_at, self._error = 0.0, ""
        self._fetching = threading.Lock()

    def _fresh(self, mark: str) -> bool:
        return self._value is not None and self._anchor == mark and self._clock() - self._at < 60

    def _waiting_error(self) -> bool:
        return bool(self._error and self._error_at and self._clock() - self._error_at < 15)

    def get(self, key: str, anchor: datetime) -> dict:
        mark = anchor.isoformat()
        with self._lock:
            if self._fresh(mark):
                return dict(self._value, cached=True)
            if self._waiting_error():
                raise CreditError(self._error)
        with self._fetching:
            # Someone else may have fetched while this request waited for the turn.
            with self._lock:
                if self._fresh(mark):
                    return dict(self._value, cached=True)
                if self._waiting_error():
                    raise CreditError(self._error)
            try:
                value = _cost_since(key, anchor)
            except CreditError as problem:
                with self._lock:
                    self._error_at, self._error = self._clock(), problem.message
                raise
            with self._lock:
                self._at, self._anchor, self._value, self._error = self._clock(), mark, value, ""
        return dict(value, cached=False)

    def clear(self) -> None:
        with self._lock:
            self._at, self._anchor, self._value, self._error_at, self._error = 0.0, None, None, 0.0, ""


_cache = CostCache()


def credit_status(settings: dict, now: datetime) -> dict:
    """What the page shows. On every path: a short status, calm numbers or none, never a crash."""
    start, end, renewed = current_period(now, settings["day"], settings["expires"])
    base = {
        "status": "error", "message": "", "currency": "USD", "monthly": settings["monthly"],
        "total": settings["monthly"], "used": None, "remaining": None, "estimated": True, "renewed": renewed,
        "period_start": start.isoformat(), "expires_at": end.isoformat(),
        # The page counts the days left itself: only the browser knows the time zone of the user.
        "updated_at": None,
        # A starting balance only counts from a moment. Without that moment it is quietly left out;
        # the page should say so instead of pretending the full amount is there.
        "hint": "" if settings["since"] or settings["start_balance"] == settings["monthly"]
        else "The starting balance counts from a reference date. Add one in Credit settings.",
    }
    if not settings["key_set"]:
        return {**base, "status": "no_key", "message": _NO_KEY}
    since = _parse_time(settings["since"])
    if since is not None and start <= since <= now:
        # The user filled in a balance at a moment in this period. The cost of the month before that
        # moment is what the balance already made: monthly minus the starting balance.
        anchor, amount = since, settings["start_balance"]
    else:
        # A new period (also after the expiry date): the full monthly amount, minus the costs since its start.
        anchor, amount = start, settings["monthly"]
    if anchor < _EARLIEST:
        anchor = _EARLIEST
    try:
        cost = _cache.get(get_parameter(_KEY), anchor)
    except CreditError as problem:
        return {**base, "status": "error", "message": problem.message}
    # The numbers always add up to the monthly amount: used + remaining = monthly.
    remaining = round(amount - cost["amount"], 2)
    return {**base, "status": "ok", "message": "", "used": round(settings["monthly"] - remaining, 2),
            "remaining": remaining, "currency": cost["currency"], "updated_at": cost["refreshed_at"] or now.isoformat()}


def _store(name: str, value: str) -> None:
    if value:
        save_parameter(name, value)
    else:
        delete_parameter(name)


def save_settings(body: CreditSettings) -> dict:
    """Save what was filled in. A field left out stays as it is; an empty one is removed."""
    if body.admin_key is not None:
        key = body.admin_key.strip()
        if not key.isascii() or not key.isprintable():
            raise HTTPException(400, "The admin key has a strange character in it. Copy it again.")
        _store(_KEY, key)
    if body.monthly is not None:
        if not 0.01 <= body.monthly <= 100_000:
            raise HTTPException(400, "The monthly amount must be between $0.01 and $100,000.")
        _store(_MONTHLY, f"{body.monthly:.2f}")
    if body.day is not None:
        if not 1 <= body.day <= 28:
            raise HTTPException(400, "The renewal day must be between 1 and 28.")
        _store(_DAY, str(body.day))
    if body.start_balance is not None:
        if not 0 <= body.start_balance <= 1_000_000:
            raise HTTPException(400, "The starting balance must be between $0 and $1,000,000.")
        _store(_START_BALANCE, f"{body.start_balance:.2f}")
    if body.since is not None:
        at = _parse_time(body.since)
        if body.since.strip() and at is None:
            raise HTTPException(400, "The reference date is not a date.")
        _store(_SINCE, at.isoformat() if at else "")
    if body.expires is not None:
        text = body.expires.strip()
        if text and text != "auto" and _parse_time(text) is None:
            raise HTTPException(400, "The expiry date is not a date.")
        # Empty means: no fixed date, the renewal day ends each month.
        _store(_EXPIRES, text or "auto")
    _cache.clear()  # a new reference date or amount needs a fresh count
    return read_settings()


def setup_claude_credit_routes() -> APIRouter:
    router = APIRouter(prefix="/api/claude-credit", tags=["claude-credit"], dependencies=[Depends(require_admin)])

    @router.get("")
    def get_credit() -> dict:
        return credit_status(read_settings(), datetime.now(timezone.utc))

    @router.get("/settings")
    def get_settings() -> dict:
        return read_settings()

    # Only a person: a model could otherwise fill in a key that points elsewhere.
    @router.post("/settings", dependencies=[Depends(require_person)])
    def post_settings(body: CreditSettings) -> dict:
        return save_settings(body)

    return router