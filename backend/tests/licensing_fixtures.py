"""Shared licensing service double and fixtures.

A deterministic in-process HTTP double of the licensing service. It is kept out
of :mod:`tests.conftest` so the constants and helpers can be imported directly,
and the ``licensing`` / ``viewer_client`` fixtures are re-exported by
``tests/conftest.py`` so every suite can use them.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.db import TenantSession, get_session
from app.licensing.contract import load_private_key, sign_entitlement
from app.licensing.keys import clear_public_key_cache
from app.main import create_app

KID = "lic-test"
RELEASE = "oneone-1"


def _pem_public(private_key) -> str:
    from cryptography.hazmat.primitives import serialization

    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def _claims(installation_id: str, *, base: datetime, days: int = 7, **overrides) -> dict:
    claims = {
        "v": 1,
        "typ": "oneone-entitlement",
        "ent": "ent_" + "1" * 32,
        "iid": installation_id,
        "pass": "pass_" + "2" * 32,
        "kid": KID,
        "iat": int(base.timestamp()),
        "nbf": int(base.timestamp()),
        "exp": int((base + timedelta(days=days)).timestamp()),
        "days": days,
        "rel": RELEASE,
        "iss": "oneone-licensing",
    }
    claims.update(overrides)
    return claims


class FakeLicensingHandler(BaseHTTPRequestHandler):
    """Deterministic licensing service double used only by the test suite."""

    private_key = None
    kid = KID
    mode = "ok"
    days = 7
    base: datetime | None = None
    counter = 0
    requests: list[dict[str, Any]] = []
    installation_override: str | None = None

    def log_message(self, *_: Any) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode("utf-8"))
        type(self).requests.append({"path": self.path, "body": body})

        mode = type(self).mode
        if mode == "invalid_token":
            self._json(404, {"detail": "unknown token", "code": "invalid_token"})
            return
        if mode == "revoked":
            self._json(410, {"detail": "revoked", "code": "pass_revoked"})
            return
        if mode == "renewal_required":
            self._json(409, {"detail": "renew", "code": "renewal_required"})
            return
        if mode == "unavailable":
            self._json(500, {"detail": "boom"})
            return

        type(self).counter += 1
        base = type(self).base or datetime.now(UTC)
        installation_id = type(self).installation_override or body["installation_id"]
        signer_key = type(self).private_key
        claims = _claims(
            installation_id,
            base=base,
            days=type(self).days,
            ent=f"ent_{type(self).counter:032d}",
        )
        signed = sign_entitlement(claims, signer_key, KID)
        self._json(
            200,
            {
                "entitlement": signed,
                "entitlement_id": claims["ent"],
                "pass_id": claims["pass"],
                "installation_id": installation_id,
                "days": claims["days"],
                "release": claims["rel"],
                "kid": KID,
                "issued_at": base.isoformat().replace("+00:00", "Z"),
                "activated_at": base.isoformat().replace("+00:00", "Z"),
                "expires_at": (base + timedelta(days=type(self).days))
                .isoformat()
                .replace("+00:00", "Z"),
                "renewed_from": None,
                "replayed": False,
            },
        )

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeService:
    def __init__(self, private_key):
        handler = type(
            "Handler",
            (FakeLicensingHandler,),
            {
                "private_key": private_key,
                "mode": "ok",
                "days": 7,
                "base": None,
                "counter": 0,
                "requests": [],
                "installation_override": None,
            },
        )
        self.handler = handler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.stopped = False

    def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


@pytest.fixture()
def licensing(monkeypatch, tmp_path) -> Generator[FakeService, None, None]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    public_pem = _pem_public(private_key)
    public_path = tmp_path / "public-keys.json"
    public_path.write_text(
        json.dumps({"keys": [{"kid": KID, "public_key": public_pem}]}), encoding="utf-8"
    )
    assert load_private_key(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()
    )

    service = FakeService(private_key)
    monkeypatch.setenv("ONEONE_LICENSE_SERVICE_URL", service.url)
    monkeypatch.setenv("ONEONE_LICENSE_PUBLIC_KEYS_FILE", str(public_path))
    monkeypatch.setenv("ONEONE_LICENSE_PUBLIC_KEYS", "{}")
    monkeypatch.setenv("ONEONE_LICENSE_REQUIRED_RELEASE", RELEASE)
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", "[]")
    get_settings.cache_clear()
    clear_public_key_cache()
    try:
        yield service
    finally:
        service.stop()
        get_settings.cache_clear()
        clear_public_key_cache()


@pytest.fixture()
def viewer_client(engine) -> Generator[TestClient, None, None]:
    from tests.conftest import DEMO_WORKSPACE_ID, TEST_PASSWORD, VIEWER_EMAIL

    app = create_app(init_storage=False, engine=engine)

    def override_session():
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as test_client:
        login = test_client.post(
            "/api/v1/auth/login", json={"email": VIEWER_EMAIL, "password": TEST_PASSWORD}
        )
        assert login.status_code == 200, login.text
        yield test_client
    app.dependency_overrides.clear()
