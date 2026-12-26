"""The Anthropic API credit routes (routes/claude_credit_routes.py).

A small, private parameters file and a tmp key stand in for the real ones, and a fake
_cost_since stands in for the Usage and Cost Analytics API of Anthropic. Nothing touches
the internet and no real key is used.
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core.middleware import INTERNAL_TOOL_HEADER  # noqa: E402
from routes import claude_credit_routes as routes  # noqa: E402

KEY = "sk-ant-DEMO"  # not a real key, and short: a longer one stops the pull request
COST = {"amount": 8.19, "currency": "USD", "refreshed_at": "2026-12-26T12:00:00Z"}


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    from src import secret_storage

    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(secret_storage, "_fernet", None)
    import src.parameters as parameters

    monkeypatch.setattr(parameters, "PARAMETERS_FILE", str(tmp_path / "parameters.json"))
    routes._cache.clear()

    from core.middleware import require_admin
    from routes.odysseus_update_routes import require_person

    app = FastAPI()
    app.include_router(routes.setup_claude_credit_routes())
    app.dependency_overrides[require_admin] = lambda: None
    app.dependency_overrides[require_person] = lambda: None
    with TestClient(app) as client:
        yield client
    routes._cache.clear()


def costs(monkeypatch, value=None, error=None, seen=None):
    """Put a fake Anthropic in place of the real one. `seen` collects the starting points asked for."""
    def fake(key, anchor):
        if seen is not None:
            seen.append((key, anchor))
        if error:
            raise routes.CreditError(error)
        return dict(value or COST)

    monkeypatch.setattr(routes, "_cost_since", fake)


# Filling in the settings


def test_an_admin_fills_in_everything_and_can_change_it(web):
    body = {"admin_key": KEY, "monthly": 200.0, "day": 17, "start_balance": 191.81,
            "since": "2026-12-26T00:00:00Z", "expires": "2027-01-17T06:47:00+01:00"}
    saved = web.post("/api/claude-credit/settings", json=body).json()
    assert (saved["monthly"], saved["day"], saved["start_balance"]) == (200.0, 17, 191.81)
    assert saved["since"].startswith("2026-12-26") and saved["expires"].startswith("2027-01-17T06:47")
    assert saved["key_set"] is True and "admin_key" not in saved

    changed = web.post("/api/claude-credit/settings", json={"monthly": 250, "day": 5}).json()
    assert (changed["monthly"], changed["day"]) == (250.0, 5)
    assert changed["start_balance"] == 191.81 and changed["key_set"] is True  # left out fields stay


@pytest.mark.parametrize("body", [{"monthly": 0}, {"monthly": -5}, {"day": 0}, {"day": 29},
                                  {"start_balance": -1}, {"since": "gisteren"}, {"expires": "overmorgen"}])
def test_a_wrong_number_or_date_is_refused(web, body):
    assert web.post("/api/claude-credit/settings", json=body).status_code == 400


def test_only_an_admin_gets_in(web, monkeypatch):
    from core.middleware import require_admin

    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(routes.setup_claude_credit_routes())
    closed = TestClient(app)
    assert closed.get("/api/claude-credit").status_code == 403
    assert closed.post("/api/claude-credit/settings", json={"monthly": 200}).status_code == 403
    assert closed.get("/api/claude-credit/settings").status_code == 403


def test_a_model_cannot_fill_in_the_settings(web):
    from core.middleware import require_admin

    app = FastAPI()
    app.include_router(routes.setup_claude_credit_routes())
    app.dependency_overrides[require_admin] = lambda: None  # require_person stays real
    answer = TestClient(app).post("/api/claude-credit/settings", json={"monthly": 1}, headers={INTERNAL_TOOL_HEADER: "x"})
    assert answer.status_code == 403


# The key stays a secret


def test_the_key_is_stored_encrypted_and_never_answered(web, tmp_path, monkeypatch):
    web.post("/api/claude-credit/settings", json={"admin_key": KEY})
    raw = json.loads((tmp_path / "parameters.json").read_text(encoding="utf-8"))
    assert raw["CLAUDE_CREDIT_ADMIN_KEY"].startswith("enc:")
    assert KEY not in json.dumps(raw)

    costs(monkeypatch)
    for answer in (web.get("/api/claude-credit"), web.get("/api/claude-credit/settings")):
        assert answer.status_code == 200 and KEY not in answer.text and "DEMO" not in answer.text
    assert web.get("/api/claude-credit/settings").json()["key_set"] is True

    from src.parameters import list_parameters

    shown = {row["name"]: row["value"] for row in list_parameters()}
    assert shown["CLAUDE_CREDIT_ADMIN_KEY"] is None


# The status


def seed(web):
    web.post("/api/claude-credit/settings", json={"admin_key": KEY})


def test_the_status_counts_costs_since_the_reference(web, monkeypatch):
    seed(web)
    seen = []
    costs(monkeypatch, seen=seen)
    body = web.get("/api/claude-credit").json()
    assert body["status"] == "ok"
    assert (body["total"], body["used"], body["remaining"]) == (200.0, 8.19, 191.81)
    assert body["currency"] == "USD" and body["estimated"] is True
    assert body["updated_at"] == "2026-12-26T12:00:00Z"
    assert body["expires_at"].startswith("2027-01-17T06:47")
    # No reference date: it counts from the start of the period, the full monthly amount.
    start, _, _ = routes.current_period(datetime.now(timezone.utc), 17, routes.DEFAULT_EXPIRES)
    assert seen == [(KEY, start)]


def test_a_filled_in_balance_counts_from_its_date(web, monkeypatch):
    """The used number is the whole month: what the starting balance already shows is used too.
    With $191.81 left and no new costs: $8.19 used of $200, not $0.00."""
    seed(web)
    web.post("/api/claude-credit/settings", json={"since": "2026-12-20T00:00:00+01:00", "start_balance": 191.81})
    costs(monkeypatch, value={"amount": 0.0, "currency": "USD", "refreshed_at": None})
    quiet = web.get("/api/claude-credit").json()
    assert quiet["used"] == 8.19 and quiet["remaining"] == pytest.approx(191.81)
    assert quiet["used"] + quiet["remaining"] == pytest.approx(200.0)
    # With $8.19 new costs on top: $16.38 used, $183.62 left — the two numbers still add up.
    costs(monkeypatch, value={"amount": 8.19, "currency": "USD", "refreshed_at": None})
    routes._cache.clear()
    spent = web.get("/api/claude-credit").json()
    assert spent["remaining"] == pytest.approx(183.62) and spent["used"] == pytest.approx(16.38)
    assert spent["used"] + spent["remaining"] == pytest.approx(200.0)


def test_two_requests_at_once_make_one_round(web, monkeypatch):
    """Two tabs, or the dashboard and the Usage panel, asking while the cache is empty: one goes
    to Anthropic, the other takes its result. Never two rounds."""
    seed(web)
    import threading

    calls, started, release = [], threading.Event(), threading.Event()

    def slow(key, anchor):
        calls.append(anchor)
        started.set()
        release.wait(10)
        return dict(COST)

    monkeypatch.setattr(routes, "_cost_since", slow)
    answers = []

    def request():
        answers.append(web.get("/api/claude-credit"))

    first = threading.Thread(target=request)
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=request)
    second.start()
    time.sleep(0.5)  # the second request is now waiting behind the first
    release.set()
    first.join(15)
    second.join(15)
    assert len(calls) == 1, "Anthropic was asked twice at the same time"
    assert [answer.status_code for answer in answers] == [200, 200]
    assert [answer.json()["remaining"] for answer in answers] == [191.81, 191.81]


def test_a_vague_answer_is_an_error_and_not_zero(web, monkeypatch):
    """A row without a readable amount, or a body without data, must not turn into $0.00 used."""
    seed(web)
    for body in ({}, {"data": [{"cost": {"currency": "USD"}}]}, {"data": [{"cost": {"amount": "veul"}}]},
                 {"data": [{"cost": {"amount": "NaN"}}]}, {"data": "geen lijst"}, None):
        routes._cache.clear()
        monkeypatch.setattr(routes.httpx, "get", lambda *a, _b=body, **k: FakeResponse(200, _b))
        found = web.get("/api/claude-credit").json()
        assert found["status"] == "error", body
        assert found["used"] is None and found["remaining"] is None, body


def test_empty_data_is_honest_zero(web, monkeypatch):
    """An empty data list is allowed: Anthropic says it has no data for that range."""
    seed(web)
    monkeypatch.setattr(routes.httpx, "get", lambda *a, **k: FakeResponse(200, {"data": [], "data_refreshed_at": None}))
    found = web.get("/api/claude-credit").json()
    assert found["status"] == "ok" and found["used"] == 0.0 and found["remaining"] == 200.0


def test_the_route_works_with_the_real_cost_reader(web, monkeypatch):
    """The whole path: route, cache and the real _cost_since, with only httpx.get replaced.
    A string anchor or a wrong unit shows up here, not behind a fake _cost_since."""
    seed(web)
    asked = []

    def fake_get(url, params=None, headers=None, timeout=None):
        asked.append(params)
        return FakeResponse(200, {"data": [{"cost": {"amount": "819.000000", "currency": "USD"}}],
                                  "data_refreshed_at": "2026-12-26T12:00:00Z"})

    monkeypatch.setattr(routes.httpx, "get", fake_get)
    body = web.get("/api/claude-credit")
    assert body.status_code == 200
    found = body.json()
    assert found["status"] == "ok" and found["used"] == 8.19 and found["remaining"] == pytest.approx(191.81)
    # Cents as decimal text are dollars; the request names both ends of the period.
    assert len(asked) == 1 and asked[0]["starting_at"] and asked[0]["ending_at"] > asked[0]["starting_at"]


def test_costs_of_more_than_thirty_days_come_in_chunks(web, monkeypatch):
    """One request covers at most 31 days. A longer period is asked for in parts and summed."""
    asked = []
    now = datetime.now(timezone.utc)

    def fake_get(url, params=None, headers=None, timeout=None):
        asked.append(params)
        return FakeResponse(200, {"data": [{"cost": {"amount": "100.000000", "currency": "USD"}}]})

    monkeypatch.setattr(routes.httpx, "get", fake_get)
    cost = routes._cost_since(KEY, now - timedelta(days=40), now)
    assert len(asked) == 2
    for params in asked:
        span = datetime.fromisoformat(params["ending_at"]) - datetime.fromisoformat(params["starting_at"])
        assert span <= timedelta(days=30, microseconds=1)
    assert cost["amount"] == 2.00  # 100 cents in each of the two parts


def test_a_reference_date_in_this_hour_asks_nothing_yet(monkeypatch):
    """Anthropic rounds both ends down to the hour, so this range would be empty."""
    asked = []

    def fake_get(url, params=None, headers=None, timeout=None):
        asked.append((params["starting_at"], params["ending_at"]))
        return FakeResponse(200, {"data": [{"cost": {"amount": "100.000000", "currency": "USD"}}]})

    monkeypatch.setattr(routes.httpx, "get", fake_get)
    since = datetime(2026, 12, 26, 14, 10, tzinfo=timezone.utc)
    assert routes._cost_since(KEY, since, since + timedelta(minutes=30))["amount"] == 0
    assert asked == []
    assert routes._cost_since(KEY, since, since + timedelta(hours=1))["amount"] == 1.00
    assert asked == [("2026-12-26T14:00:00+00:00", "2026-12-26T15:00:00+00:00")]


def test_the_starting_balance_without_a_reference_date_says_so(web, monkeypatch):
    seed(web)
    costs(monkeypatch)
    assert web.get("/api/claude-credit").json()["hint"]  # 191.81 is there, but counts from nowhere
    web.post("/api/claude-credit/settings", json={"since": "2026-12-20T00:00:00+01:00"})
    assert web.get("/api/claude-credit").json()["hint"] == ""


def test_at_most_one_fresh_call_per_minute(web, monkeypatch):
    seed(web)
    calls = []
    costs(monkeypatch, seen=calls)
    web.get("/api/claude-credit")
    web.get("/api/claude-credit")
    assert len(calls) == 1
    routes._cache.clear()
    web.get("/api/claude-credit")
    assert len(calls) == 2


def test_after_an_error_it_waits_before_trying_again(web, monkeypatch):
    seed(web)
    calls = []
    costs(monkeypatch, error="Anthropic does not answer. Try again later.", seen=calls)
    first = web.get("/api/claude-credit").json()
    second = web.get("/api/claude-credit").json()
    assert first["status"] == second["status"] == "error"
    assert first["message"] == "Anthropic does not answer. Try again later."
    assert len(calls) == 1  # tried again too soon: no second call


def test_without_a_key_it_stays_calm(web, monkeypatch):
    calls = []
    costs(monkeypatch, seen=calls)
    body = web.get("/api/claude-credit")
    assert body.status_code == 200
    found = body.json()
    assert found["status"] == "no_key" and found["message"]
    assert found["used"] is None and found["remaining"] is None
    assert calls == []  # without a key nothing is asked of Anthropic


def test_an_error_has_no_stacktrace_and_no_numbers(web, monkeypatch):
    seed(web)
    costs(monkeypatch, error="Anthropic does not recognise this key. Check it in the credit settings.")
    answer = web.get("/api/claude-credit")
    assert answer.status_code == 200
    found = answer.json()
    assert found["status"] == "error" and found["used"] is None and found["remaining"] is None
    assert "Traceback" not in answer.text and KEY not in answer.text


# After the expiry date a new month starts by itself


def test_after_the_expiry_a_new_month_starts_at_the_full_amount():
    now = datetime(2027, 1, 18, tzinfo=timezone.utc)
    start, end, renewed = routes.current_period(now, 17, routes.DEFAULT_EXPIRES)
    assert (renewed, start, end) == (True, datetime(2027, 1, 17, 5, 47, tzinfo=timezone.utc),
                                     datetime(2027, 2, 17, tzinfo=timezone.utc))
    # Two months further, still one renewal per step.
    start, end, renewed = routes.current_period(datetime(2027, 3, 5, tzinfo=timezone.utc), 17, routes.DEFAULT_EXPIRES)
    assert (start, end, renewed) == (datetime(2027, 2, 17, tzinfo=timezone.utc),
                                     datetime(2027, 3, 17, tzinfo=timezone.utc), True)
    # A day that does not exist in the next month lands on its last day.
    assert routes._add_months(datetime(2027, 1, 31, tzinfo=timezone.utc), 1) == datetime(2027, 2, 28, tzinfo=timezone.utc)


def test_the_renewal_day_sets_the_new_end_even_when_it_differs_from_the_expiry():
    # The expiry was the 17th, but the renewal day is the 5th: the new month ends on the 5th.
    start, end, renewed = routes.current_period(datetime(2027, 1, 25, tzinfo=timezone.utc), 5, routes.DEFAULT_EXPIRES)
    assert (renewed, start, end) == (True, datetime(2027, 1, 17, 5, 47, tzinfo=timezone.utc),
                                     datetime(2027, 2, 5, tzinfo=timezone.utc))
    # On the 10th that month is over too, so it steps once more.
    start, end, renewed = routes.current_period(datetime(2027, 2, 10, tzinfo=timezone.utc), 5, routes.DEFAULT_EXPIRES)
    assert (start, end, renewed) == (datetime(2027, 2, 5, tzinfo=timezone.utc),
                                     datetime(2027, 3, 5, tzinfo=timezone.utc), True)
    # Without an expiry date the renewal day sets both ends, from the start.
    start, end, renewed = routes.current_period(datetime(2026, 12, 26, tzinfo=timezone.utc), 5, "auto")
    assert (renewed, start, end) == (False, datetime(2026, 12, 5, tzinfo=timezone.utc),
                                     datetime(2027, 1, 5, tzinfo=timezone.utc))


def test_clearing_the_expiry_falls_back_to_the_renewal_day(web):
    assert web.get("/api/claude-credit/settings").json()["expires"].startswith("2027-01-17")
    cleared = web.post("/api/claude-credit/settings", json={"expires": "", "day": 5}).json()
    assert cleared["expires"] == "auto" and cleared["day"] == 5
    end = routes.current_period(datetime(2026, 12, 26, tzinfo=timezone.utc), cleared["day"], cleared["expires"])[1]
    assert end == datetime(2027, 1, 5, tzinfo=timezone.utc)


def test_the_new_month_ignores_the_old_reference_but_accepts_a_new_one(web, monkeypatch):
    seed(web)
    web.post("/api/claude-credit/settings", json={"since": "2026-12-20T00:00:00+01:00", "start_balance": 191.81})
    # After the expiry date the reference is in the old period, so the new month is full.
    after = datetime(2027, 1, 18, tzinfo=timezone.utc)
    costs(monkeypatch)
    fresh = routes.credit_status(routes.read_settings(), after)
    assert fresh["renewed"] is True and fresh["remaining"] == pytest.approx(200.0 - 8.19)
    # A balance filled in by hand inside the new period still works.
    settings = routes.read_settings()
    settings["since"] = routes.current_period(after, settings["day"], settings["expires"])[0].isoformat()
    settings["start_balance"] = 150.0
    monkeypatch.setattr(routes, "read_settings", lambda: settings)
    manual = routes.credit_status(settings, after)
    assert manual["remaining"] == pytest.approx(150.0 - 8.19) and manual["renewed"] is True


def test_a_strange_character_in_the_key_is_calm(web):
    """An invisible character that was pasted along cannot be in a header. The real httpx.get runs
    here: it refuses the key before it uses the network."""
    strange = KEY + "\u200b"
    refused = web.post("/api/claude-credit/settings", json={"admin_key": strange})
    assert refused.status_code == 400 and "Copy it again" in refused.json()["detail"]
    assert web.get("/api/claude-credit/settings").json()["key_set"] is False
    # One that is stored already, by hand under Parameters. That place refuses only invisible characters.
    routes.save_parameter(routes._KEY, KEY + "\u00e9")
    routes._cache.clear()
    answer = web.get("/api/claude-credit")
    assert answer.status_code == 200
    found = answer.json()
    assert found["status"] == "error" and "strange character" in found["message"]
    assert found["used"] is None and KEY not in answer.text


# The call to Anthropic itself


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code, self._body = status_code, body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def test_the_cost_request_uses_the_admin_api(web, monkeypatch):
    asked = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        asked.update(url=url, params=params, headers=headers)
        return FakeResponse(200, {"data": [{"cost": {"amount": "41280.000000", "currency": "USD", "requests": None}}],
                                  "data_refreshed_at": "2026-12-26T12:00:00Z"})

    monkeypatch.setattr(routes.httpx, "get", fake_get)
    cost = routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert asked["url"] == "https://api.anthropic.com/v1/organizations/analytics/cost"
    assert asked["params"]["starting_at"] == "2026-12-17T00:00:00+00:00"
    # The request names both ends; ending_at is now (less than 31 days after the start here).
    ending = datetime.fromisoformat(asked["params"]["ending_at"])
    assert datetime(2026, 12, 17, tzinfo=timezone.utc) < ending <= datetime.now(timezone.utc) + timedelta(minutes=1)
    assert asked["headers"]["x-api-key"] == KEY
    assert asked["headers"]["anthropic-beta"] == "analytics-usage-cost-2026-08-24"
    assert asked["headers"]["anthropic-version"] == "2026-10-21"
    # Cents as decimal text become dollars.
    assert (cost["amount"], cost["currency"]) == (412.80, "USD")


@pytest.mark.parametrize("status,message", [
    (401, "Anthropic does not recognise this key. Check it in the credit settings."),
    (403, "This key does not work for the cost API. It may lack the admin role, or API access may be "
          "off. Check it in the credit settings."),
    (404, "Anthropic does not know this cost API address (404). The address and the beta are fixed "
          "in Odysseus, so this is not a problem with your key."),
    (500, "The credit could not be checked. Try again later.")])
def test_an_unhappy_answer_stays_a_short_sentence(web, monkeypatch, status, message):
    """The whole sentence, not just a piece: a message must not send the user to look for something
    the credit settings do not hold. The address and the beta are fixed in the code, so only 401 and
    403 — a problem with the key — may point to the credit settings."""
    monkeypatch.setattr(routes.httpx, "get", lambda *a, **k: FakeResponse(status))
    with pytest.raises(routes.CreditError) as problem:
        routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert problem.value.message == message
    assert KEY not in problem.value.message
    if status in (401, 403):
        assert "credit settings" in problem.value.message  # a problem with the key: the form can fix it
    else:
        assert "credit settings" not in problem.value.message  # 404 and 500 are not the key's fault


def test_anthropic_gets_a_word_when_its_reason_is_safe(web, monkeypatch):
    """The status says what kind of problem it is; a short, safe reason of Anthropic is added.
    The reason here holds nothing that looks like a key: tests use only the placeholder sk-ant-DEMO."""
    body = {"error": {"type": "authentication_error",
                      "message": "authentication failed for this organization"}}
    monkeypatch.setattr(routes.httpx, "get", lambda *a, **k: FakeResponse(401, body))
    with pytest.raises(routes.CreditError) as problem:
        routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert problem.value.message == ("Anthropic does not recognise this key. Check it in the credit settings. "
                                     "Anthropic says: authentication failed for this organization.")
    assert KEY not in problem.value.message


def test_safe_detail_cuts_tokens_that_look_like_a_key():
    """_safe_detail cuts anything sk-…-shaped out of a reason, and shows nothing at all when the
    body echoes the stored key. Only the placeholder sk-ant-DEMO is used: no other key-shaped text
    in tests, because a longer one stops the pull request (see KEY above)."""
    response = FakeResponse(401, {"error": {"message": "bad token sk-ant-DEMO in there"}})
    # Another key stored: the token is cut, the rest of the reason stays.
    assert routes._safe_detail(response, "another-key") == "bad token in there"
    # The stored key itself echoed back: nothing of it may be shown.
    assert routes._safe_detail(response, KEY) == ""


def test_an_unsafe_or_empty_reason_adds_nothing(web, monkeypatch):
    """A body without a readable message, or one that echoes the stored key, adds no "Anthropic says"."""
    for body in ({"error": {"message": f"bad key {KEY} here"}}, {"error": "geen dict"}, ["geen dict"], None):
        monkeypatch.setattr(routes.httpx, "get", lambda *a, _b=body, **k: FakeResponse(403, _b))
        with pytest.raises(routes.CreditError) as problem:
            routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
        assert "Anthropic says" not in problem.value.message
        assert "does not work for the cost API" in problem.value.message
        assert KEY not in problem.value.message


def test_a_long_reason_is_cut_short(web, monkeypatch):
    body = {"error": {"message": "x" * 500}}
    monkeypatch.setattr(routes.httpx, "get", lambda *a, **k: FakeResponse(401, body))
    with pytest.raises(routes.CreditError) as problem:
        routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert len(problem.value.message) < 250


def test_the_log_only_gets_the_status_code(web, monkeypatch, caplog):
    """The key may never reach a log line, not even through the error of the check."""
    import logging

    monkeypatch.setattr(routes.httpx, "get", lambda *a, **k: FakeResponse(403))
    with caplog.at_level(logging.WARNING):
        with pytest.raises(routes.CreditError):
            routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert "403" in caplog.text and KEY not in caplog.text and "DEMO" not in caplog.text


def test_no_answer_is_calm(web, monkeypatch):
    import httpx

    def boom(*args, **kwargs):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(routes.httpx, "get", boom)
    with pytest.raises(routes.CreditError, match="does not answer"):
        routes._cost_since(KEY, datetime(2026, 12, 17, tzinfo=timezone.utc))