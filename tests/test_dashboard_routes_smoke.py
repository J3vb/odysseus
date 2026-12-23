"""Smoke test for the dashboard API (routes/dashboard_routes.py).

Boots the dashboard router on a bare FastAPI app with auth disabled and
exercises the alert CRUD, the Unraid status and the network endpoint.

The router imports SessionLocal lazily inside each handler, so the test
patches ``core.database.SessionLocal`` with a sessionmaker on a private
in-memory database (same pattern as tests/test_admin_wipe_gallery.py).
"""

import asyncio
import json
import os
import ssl
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.database  # noqa: E402
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN  # noqa: E402
from routes import dashboard_routes  # noqa: E402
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

    def test_unraid_says_when_it_is_not_set_up(self):
        with mock.patch.object(dashboard_routes, "get_parameter", return_value=""):
            body = self.client.get("/api/dashboard/unraid").json()
        self.assertFalse(body["connected"])
        self.assertTrue(body["setup"])

    def test_unraid_server_comes_from_the_parameters(self):
        for typed, url in (("192.168.0.2", "http://192.168.0.2"), ("https://tower/graphql", "https://tower")):
            values = {"UNRAID_URL": typed, "UNRAID_API_KEY": "secret"}
            with mock.patch.object(dashboard_routes, "get_parameter", lambda name: values.get(name, "")), \
                    mock.patch.object(dashboard_routes, "_unraid_status", mock.AsyncMock(return_value={})) as ask:
                self.client.get("/api/dashboard/unraid")
            ask.assert_awaited_once_with(url, "secret", "")

    def test_network_endpoint_shape(self):
        r = self.client.get("/api/dashboard/network")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        # Either a device list or a reason — never a crash.
        self.assertTrue("devices" in body or "reason" in body)


def _unraid(answer):
    """The status, with answer(query) in place of the server."""
    def handle(request):
        assert request.method == "POST" and request.url.path == "/graphql"
        assert request.headers["x-api-key"] == "secret"
        return answer(json.loads(request.content)["query"])
    return asyncio.run(dashboard_routes._unraid_status("http://tower", "secret", transport=httpx.MockTransport(handle)))


class UnraidStatus(unittest.TestCase):
    def test_reads_every_part(self):
        disk = {"name": "disk1", "status": "DISK_OK", "temp": 34, "fsSize": "1000", "fsUsed": 250, "fsFree": "750"}
        empty = {"name": "disk2", "status": "DISK_NP", "temp": None}
        parity = {"name": "parity", "status": "DISK_OK", "temp": None}
        data = {
            "info": {"versions": {"core": {"unraid": "7.2.1"}}},
            "metrics": {"cpu": {"percentTotal": 12.5}, "memory": {"percentTotal": 40}},
            "array": {"state": "STARTED", "capacity": {"kilobytes": {"used": "250", "total": "1000"}},
                      "parities": [parity], "disks": [disk, empty], "caches": [],
                      "parityCheckStatus": {"status": "COMPLETED", "progress": 0, "errors": 0}},
            "docker": {"containers": [{"names": ["/plex"], "state": "RUNNING", "status": "Up 2 days"}]},
            "vms": {"domains": [{"name": "ubuntu", "state": "SHUTOFF"}]},
        }
        body = _unraid(lambda query: httpx.Response(200, json={"data": data}))
        self.assertTrue(body["connected"])
        self.assertEqual(body["missing"], {})
        self.assertEqual(body["system"], {"version": "7.2.1"})
        self.assertEqual(body["load"], {"cpu": 12.5, "memory": 40.0})
        self.assertEqual([(d["name"], d["temp"], d["used"]) for d in body["array"]["disks"]],
                         [("parity", None, None), ("disk1", 34.0, 250 * 1024)])
        self.assertEqual(body["docker"], [{"name": "plex", "state": "RUNNING", "status": "Up 2 days"}])
        self.assertEqual(body["vms"], [{"name": "ubuntu", "state": "SHUTOFF"}])

    def test_one_refused_part_leaves_the_rest(self):
        def answer(query):
            if "metrics" in query:
                return httpx.Response(200, json={"data": {"metrics": {"cpu": {"percentTotal": 1}, "memory": None}}})
            return httpx.Response(200, json={"data": None, "errors": [{"message": "Forbidden resource"}]})
        body = _unraid(answer)
        self.assertTrue(body["connected"])
        self.assertEqual(body["load"], {"cpu": 1.0, "memory": None})
        self.assertIn("Forbidden resource", body["missing"]["docker"])

    def test_says_why_there_is_no_connection(self):
        def refuse(query):
            raise httpx.ConnectError("no route")
        self.assertIn("no route", _unraid(refuse)["reason"])
        self.assertIn("7.2", _unraid(lambda query: httpx.Response(404))["reason"])
        moved = httpx.Response(302, headers={"location": "https://tower/graphql"})
        self.assertIn("https://tower/graphql", _unraid(lambda query: moved)["reason"])
        self.assertIn("onverwacht", _unraid(lambda query: httpx.Response(200, text="<html>"))["reason"])


class OwnCertificate(unittest.TestCase):
    """A real server with a certificate that it made itself, as Unraid has."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.keys = []
        self.values = {"UNRAID_API_KEY": "secret"}
        for patch in (mock.patch.object(dashboard_routes, "get_parameter", lambda name: self.values.get(name, "")),
                      mock.patch.object(dashboard_routes, "save_parameter", self.values.__setitem__),
                      mock.patch.dict(os.environ, {"AUTH_ENABLED": "false"})):
            patch.start()
            self.addCleanup(patch.stop)
        app = FastAPI()
        app.include_router(setup_dashboard_routes())
        self.client = TestClient(app)
        self.start_server()

    def start_server(self):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Tower.local")])
        now = datetime.now(timezone.utc)
        made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=9)).sign(key, hashes.SHA256()))
        path = os.path.join(self.folder.name, "server.pem")
        with open(path, "wb") as file:
            file.write(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()) + made.public_bytes(Encoding.PEM))
        keys = self.keys

        class Unraid(BaseHTTPRequestHandler):
            def do_POST(self):
                keys.append(self.headers["x-api-key"])
                self.rfile.read(int(self.headers["content-length"]))
                body = json.dumps({"data": {"info": {"versions": {"core": {"unraid": "7.2.1"}}}}}).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Unraid)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.values["UNRAID_URL"] = f"https://127.0.0.1:{server.server_port}"

    def status(self):
        return self.client.get("/api/dashboard/unraid").json()

    def trust(self, fingerprint):
        return self.client.post("/api/dashboard/unraid/certificate", json={"fingerprint": fingerprint}).status_code

    def test_the_key_waits_for_the_users_yes(self):
        asked = self.status()
        self.assertFalse(asked["connected"])
        self.assertFalse(asked["certificate"]["changed"])
        self.assertEqual(self.trust("0" * 64), 409)
        self.assertEqual(self.keys, [])
        self.assertEqual(self.trust(asked["certificate"]["fingerprint"]), 200)
        self.assertEqual(self.status()["system"], {"version": "7.2.1"})
        self.assertIn("secret", self.keys)

    def test_another_certificate_asks_again(self):
        self.trust(self.status()["certificate"]["fingerprint"])
        self.start_server()
        self.assertTrue(self.status()["certificate"]["changed"])
        self.assertEqual(self.keys, [])

    def test_a_model_cannot_trust_a_server(self):
        answer = self.client.post("/api/dashboard/unraid/certificate", json={"fingerprint": "x"},
                                  headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN})
        self.assertEqual(answer.status_code, 403)


class Network(unittest.TestCase):
    def test_laptop_is_always_there(self):
        self.assertTrue(asyncio.run(dashboard_routes._ping_device({"address": "laptop", "name": ""}))["online"])


if __name__ == "__main__":
    unittest.main()
