"""Odysseus on a second port with https, for the other computers at home.

A browser gives the microphone only to a safe page: localhost or https. This serves the same
app once more with a certificate that Odysseus makes itself, so nothing goes through the
internet and no domain is needed. The browser does not know that certificate and warns once.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

logger = logging.getLogger(__name__)

PORT = 7012
VALID_DAYS = 800
RENEW_DAYS = 30
MOST_NAMES = 10
LOCAL_NAMES = ["localhost", "127.0.0.1"]
_NAME = re.compile(r"(?!-)[a-z0-9_-]{1,63}(\.(?!-)[a-z0-9_-]{1,63})*")


def clean_host(host: Optional[str]) -> str:
    """The name or home address in the address bar. ValueError for an address on the internet."""
    host = (host or "").strip("[]").rstrip(".").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if len(host) > 253 or not _NAME.fullmatch(host):
            raise ValueError("This address cannot get a certificate") from None
        return host
    if address.is_global or address.is_unspecified or address.is_multicast:
        raise ValueError("The safe address only works in your home network")
    return str(address)


def _general_name(host: str) -> x509.GeneralName:
    try:
        return x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        return x509.DNSName(host)


class Certificate:
    """One certificate of this Odysseus. It can sign nothing else, so trusting it is safe."""

    def __init__(self, folder: Path) -> None:
        self.key_file = folder / "key.pem"
        self.file = folder / "certificate.pem"
        self._lock = threading.Lock()

    def names(self) -> list[str]:
        """The addresses in the certificate. Empty when there is none that still works."""
        try:
            found = x509.load_pem_x509_certificate(self.file.read_bytes())
            key = serialization.load_pem_private_key(self.key_file.read_bytes(), None)
            if found.public_key() != key.public_key():
                return []
            if found.not_valid_after_utc < datetime.now(timezone.utc) + timedelta(days=RENEW_DAYS):
                return []
            return [str(item.value) for item in found.extensions.get_extension_for_class(x509.SubjectAlternativeName).value]
        except (OSError, ValueError, TypeError, x509.ExtensionNotFound):
            return []

    def cover(self, host: str) -> bool:
        """Make sure that the certificate fits this address. True when a new one was made."""
        with self._lock:
            names = self.names()
            if host in names:
                return False
            others = [name for name in [*names, host] if name not in LOCAL_NAMES]
            self._make([*LOCAL_NAMES, *others[-(MOST_NAMES - len(LOCAL_NAMES)):]])
            return True

    def _key(self) -> ec.EllipticCurvePrivateKey:
        try:
            return serialization.load_pem_private_key(self.key_file.read_bytes(), None)
        except (OSError, ValueError, TypeError):
            key = ec.generate_private_key(ec.SECP256R1())
            self._write(self.key_file, key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            return key

    def _make(self, names: list[str]) -> None:
        key, now = self._key(), datetime.now(timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Odysseus at home")])
        usage = dict.fromkeys(("content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
                               "key_cert_sign", "crl_sign", "encipher_only", "decipher_only"), False)
        made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=VALID_DAYS))
                .add_extension(x509.SubjectAlternativeName([_general_name(item) for item in names]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, **usage), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(key, hashes.SHA256()))
        self._write(self.file, made.public_bytes(serialization.Encoding.PEM))

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fresh = path.with_suffix(".new")
        fresh.unlink(missing_ok=True)
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(content)
        os.replace(fresh, path)


class _Server(uvicorn.Server):
    """The main server handles the signals of the process."""

    @contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self) -> None:
        pass


class HomeHttps:
    def __init__(self, app, folder: Path, public_port: int = 0, port: int = PORT) -> None:
        self._app = app
        self._public_port = public_port
        self._port = port
        self._server: Optional[_Server] = None
        self._task: Optional[asyncio.Task] = None
        self.certificate = Certificate(folder)

    @property
    def running(self) -> bool:
        return bool(self._server and self._server.started and not self._server.should_exit)

    async def __call__(self, scope, receive, send) -> None:
        async def send_on(message) -> None:
            # Strict-Transport-Security counts for every port of a name, so it would break the http address.
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    item for item in message.get("headers", []) if item[0].lower() != b"strict-transport-security"]}
            await send(message)
        await self._app(scope, receive, send_on)

    async def start(self) -> None:
        if not self._public_port or self._task:
            return
        try:
            await asyncio.to_thread(self.certificate.cover, LOCAL_NAMES[0])
            config = uvicorn.Config(self, ssl_certfile=str(self.certificate.file), ssl_keyfile=str(self.certificate.key_file),
                                    lifespan="off", log_config=None, timeout_graceful_shutdown=3)
            config.load()
            # Opened here, because uvicorn stops the whole process when a port is taken.
            door = socket.create_server(("0.0.0.0", self._port))
        except (OSError, ValueError) as error:
            logger.warning("No https for the home network: %s", error)
            return
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[door]))

    async def stop(self) -> None:
        if self._task:
            self._server.should_exit = True
            await asyncio.wait({self._task}, timeout=6)

    async def address_for(self, host: Optional[str]) -> str:
        """The https address of the page that the browser has open now."""
        if not self.running:
            raise RuntimeError("Odysseus has no safe address here")
        host = clean_host(host)
        if await asyncio.to_thread(self.certificate.cover, host):
            self._server.config.ssl.load_cert_chain(self.certificate.file, self.certificate.key_file)
        return f"https://{f'[{host}]' if ':' in host else host}:{self._public_port}"


def default_home_https(app) -> HomeHttps:
    from src.constants import DATA_DIR

    try:
        public_port = int(os.getenv("ODYSSEUS_HTTPS_PORT") or 0)
    except ValueError:
        public_port = 0
    return HomeHttps(app, Path(DATA_DIR) / "home-https", public_port)
