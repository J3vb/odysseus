"""Odysseus with https on a second port, for the microphone on other computers at home."""
import asyncio
import re
import socket
import ssl
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from core.middleware import SecurityHeadersMiddleware
from routes.home_https_routes import setup_home_https_routes
from src import home_https
from src.home_https import Certificate, HomeHttps, clean_host

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as door:
        door.bind(("127.0.0.1", 0))
        return door.getsockname()[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    port = free_port()
    made = HomeHttps(app, tmp_path / "home-https", port, port)
    app.include_router(setup_home_https_routes(made))

    @app.get("/scheme")
    def scheme(request: Request):
        return {"scheme": request.url.scheme}

    return made


@pytest.mark.parametrize("host, expected", [
    ("192.168.1.20", "192.168.1.20"), ("10.0.0.5", "10.0.0.5"), ("100.80.1.2", "100.80.1.2"), ("[fd00::1]", "fd00::1"),
    ("Lordjebus-Spark", "lordjebus-spark"), ("laptop.local.", "laptop.local"),
])
def test_addresses_at_home_get_a_certificate(host, expected):
    assert clean_host(host) == expected


@pytest.mark.parametrize("host", ["", None, "8.8.8.8", "0.0.0.0", "2606:4700::1111", "a b", "x/../y", "-x", "a" * 64, "a." * 130 + "b"])
def test_other_addresses_do_not(host):
    with pytest.raises(ValueError):
        clean_host(host)


def test_the_certificate_keeps_its_key_and_the_last_names(tmp_path):
    certificate = Certificate(tmp_path / "home")
    assert certificate.names() == []
    assert certificate.cover("192.168.1.20") and not certificate.cover("192.168.1.20")
    key = certificate.key_file.read_bytes()
    assert certificate.key_file.stat().st_mode & 0o777 == 0o600
    for number in range(30, 45):
        assert certificate.cover(f"192.168.1.{number}")
    names = certificate.names()
    assert names[:2] == ["localhost", "127.0.0.1"] and names[-1] == "192.168.1.44"
    assert len(names) == home_https.MOST_NAMES and "192.168.1.20" not in names
    assert certificate.key_file.read_bytes() == key
    found = x509.load_pem_x509_certificate(certificate.file.read_bytes())
    assert found.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False


def test_a_certificate_that_ends_or_broke_is_made_again(tmp_path, monkeypatch):
    certificate = Certificate(tmp_path)
    monkeypatch.setattr(home_https, "VALID_DAYS", home_https.RENEW_DAYS - 1)
    certificate.cover("laptop")
    monkeypatch.setattr(home_https, "VALID_DAYS", 800)
    assert certificate.cover("laptop") and not certificate.cover("laptop")
    certificate.key_file.write_text("broken")
    assert certificate.cover("laptop") and "laptop" in certificate.names()


def test_the_same_page_answers_with_https_and_learns_a_new_name(home):
    async def run():
        await home.start()
        try:
            async with asyncio.timeout(10):
                while not home.running:
                    await asyncio.sleep(0.01)
            base = f"https://127.0.0.1:{home._public_port}"

            def trusting():
                return httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(home.certificate.file)), trust_env=False)

            async with trusting() as client:
                answer = await client.get(base + "/scheme")
                assert answer.json() == {"scheme": "https"}
                assert "strict-transport-security" not in answer.headers
                assert "content-security-policy" in answer.headers
                file = await client.get(base + "/api/home-https/certificate")
                assert file.content == home.certificate.file.read_bytes() and b"PRIVATE" not in file.content
            async with trusting() as client:
                with pytest.raises(httpx.ConnectError):
                    await client.get(base + "/scheme", extensions={"sni_hostname": "laptop"})
            assert await home.address_for("laptop") == f"https://laptop:{home._public_port}"
            async with trusting() as client:
                assert (await client.get(base + "/scheme", extensions={"sni_hostname": "laptop"})).status_code == 200
        finally:
            await home.stop()
        assert home._task.done() and not home.running
    asyncio.run(run())


def test_a_taken_port_does_not_stop_odysseus(home):
    async def run():
        with socket.create_server(("0.0.0.0", home._port)):
            await home.start()
        assert not home.running
        with pytest.raises(RuntimeError):
            await home.address_for("laptop")
        await home.stop()
    asyncio.run(run())


def test_without_the_setting_there_is_no_https(home, monkeypatch):
    monkeypatch.delenv("ODYSSEUS_HTTPS_PORT", raising=False)
    off = home_https.default_home_https(home._app)
    asyncio.run(off.start())
    assert not off.running
    client = TestClient(home._app)
    assert client.post("/api/home-https").status_code == 409
    assert client.get("/api/home-https/certificate").status_code == 404


def test_the_route_uses_the_address_of_the_page(home, monkeypatch):
    async def answer(host):
        return f"https://{clean_host(host)}:7012"
    monkeypatch.setattr(home, "address_for", answer)
    client = TestClient(home._app)
    assert client.post("/api/home-https", headers={"Host": "192.168.1.20:7011"}).json() == {"url": "https://192.168.1.20:7012"}
    assert client.post("/api/home-https", headers={"Host": "8.8.8.8"}).status_code == 409
    assert client.post("/api/home-https", headers={"X-Odysseus-Internal-Token": "x"}).status_code == 403


def test_the_files_and_the_port_reach_the_container():
    compose = (ROOT / "docker-compose.override.yml").read_text(encoding="utf-8")
    for name in ("src/home_https.py", "routes/home_https_routes.py"):
        assert f"./{name}:/app/{name}:ro" in compose
    assert f'"${{APP_BIND:-127.0.0.1}}:${{APP_HTTPS_PORT:-{home_https.PORT}}}:{home_https.PORT}"' in compose
    assert re.search(r"ODYSSEUS_HTTPS_PORT=\$\{APP_HTTPS_PORT:-7012\}", compose)
    assert "SECURE_COOKIES=${SECURE_COOKIES:-false}" in compose
