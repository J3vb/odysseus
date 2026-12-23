"""Smoke test for the dashboard API (routes/dashboard_routes.py).

Boots the dashboard router on a bare FastAPI app with auth disabled and
exercises the alert CRUD, the Unraid placeholder and the network endpoint.

The router imports SessionLocal lazily inside each handler, so the test
patches ``core.database.SessionLocal`` with a sessionmaker on a private
in-memory database (same pattern as tests/test_admin_wipe_gallery.py).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.database  # noqa: E402
from core.database import Base, DashboardAlert  # noqa: E402
from routes.dashboard_routes import setup_dashboard_routes  # noqa: E402


class DashboardRoutesSmoke(unittest.TestCase):
    def setUp(self):
        # Auth off only for the duration of this test: os.environ is process
        # wide, and leaking AUTH_ENABLED=false breaks auth tests that run
        # after this file (alphabetical collection order).
        self._saved_auth = os.environ.get("AUTH_ENABLED")
        os.environ["AUTH_ENABLED"] = "false"

        # Private in-memory DB with only the tables the dashboard needs.
        # StaticPool: TestClient runs the app in a worker thread, and a plain
        # ":memory:" engine would hand that thread a fresh empty database.
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        DashboardAlert.__table__.create(bind=engine)
        self._test_session = sessionmaker(bind=engine)
        self._orig_session_local = core.database.SessionLocal
        core.database.SessionLocal = self._test_session

        app = FastAPI()
        app.include_router(setup_dashboard_routes())
        self.client = TestClient(app)

    def tearDown(self):
        core.database.SessionLocal = self._orig_session_local
        if self._saved_auth is None:
            os.environ.pop("AUTH_ENABLED", None)
        else:
            os.environ["AUTH_ENABLED"] = self._saved_auth

    def test_alert_crud_flow(self):
        # Empty at first (or at least a valid shape).
        r = self.client.get("/api/dashboard/alerts")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "success")
        self.assertIsInstance(body["alerts"], list)
        self.assertIn("unread", body)

        # Post one.
        r = self.client.post("/api/dashboard/alerts", json={
            "title": "Smoke-melding", "body": "test", "source": "smoke", "level": "warn",
        })
        self.assertEqual(r.status_code, 200)
        alert = r.json()["alert"]
        self.assertEqual(alert["title"], "Smoke-melding")
        self.assertEqual(alert["level"], "warn")
        self.assertFalse(alert["read"])

        # It shows up newest-first.
        r = self.client.get("/api/dashboard/alerts")
        alerts = r.json()["alerts"]
        self.assertEqual(alerts[0]["id"], alert["id"])

        # Mark one read.
        r = self.client.post("/api/dashboard/alerts/read", json={"id": alert["id"]})
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/api/dashboard/alerts")
        self.assertTrue(next(a for a in r.json()["alerts"] if a["id"] == alert["id"])["read"])

        # Mark all read.
        r = self.client.post("/api/dashboard/alerts/read", json={"all": True})
        self.assertEqual(r.status_code, 200)

        # Invalid level is rejected.
        r = self.client.post("/api/dashboard/alerts", json={"title": "x", "level": "nope"})
        self.assertEqual(r.status_code, 400)

        # Cleanup: delete everything.
        r = self.client.delete("/api/dashboard/alerts")
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/api/dashboard/alerts")
        self.assertEqual(r.json()["alerts"], [])

    def test_unraid_placeholder_without_url(self):
        saved = os.environ.pop("UNRAID_URL", None)
        try:
            r = self.client.get("/api/dashboard/unraid")
        finally:
            if saved is not None:
                os.environ["UNRAID_URL"] = saved
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["connected"])
        self.assertIn("UNRAID_URL", body["reason"])

    def test_network_endpoint_shape(self):
        r = self.client.get("/api/dashboard/network")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        # Either a device list or a reason — never a crash.
        self.assertTrue("devices" in body or "reason" in body)


if __name__ == "__main__":
    unittest.main()