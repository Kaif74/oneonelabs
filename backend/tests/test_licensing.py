"""Customer-side license status, activation, renewal, and boundary tests."""

from __future__ import annotations

import json
import threading
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import Settings, get_settings
from app.core.db import TenantSession, get_session
from app.licensing.contract import load_private_key, sign_entitlement
from app.licensing.keys import clear_public_key_cache
from app.licensing.verify import evaluate_entitlement
from app.main import create_app
from app.models import (
    AppLicenseIdentity,
    LicenseEntitlement,
    RuntimeSession,
    User,
    Workspace,
)
from tests.conftest import (
    ACME_WORKSPACE_ID,
    DEMO_WORKSPACE_ID,
    OWNER_EMAIL,
    TEST_PASSWORD,
    VIEWER_EMAIL,
)

KID = "lic-test"
RELEASE = "oneone-1"
NOW = datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC)


def real_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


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


def _fake_entitlement(private_key, installation_id: str, **overrides) -> str:
    return sign_entitlement(
        _claims(installation_id, base=NOW, **overrides), private_key, KID
    )


# ---------------------------------------------------------------------------
# Pure evaluation
# ---------------------------------------------------------------------------


def test_pure_evaluation_reports_missing_and_development():
    missing = evaluate_entitlement(
        None,
        installation_id="inst_" + "a" * 32,
        public_keys={},
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert missing.status == "missing"
    assert missing.valid is False

    development = evaluate_entitlement(
        None,
        installation_id="inst_" + "a" * 32,
        public_keys={},
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
        dev_mode=True,
    )
    assert development.status == "development"
    assert development.valid is True
    assert development.mode == "development"


def test_pure_evaluation_time_validity_and_boundaries(licensing):
    installation_id = "inst_" + "b" * 32
    signed = _fake_entitlement(licensing.handler.private_key, installation_id)
    keys = {KID: _pem_public(licensing.handler.private_key)}

    active = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys=keys,
        now=NOW + timedelta(days=6, hours=23),
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert active.status == "active"

    just_before = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys=keys,
        now=NOW + timedelta(days=7) - timedelta(seconds=1),
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert just_before.status == "active"

    at_expiry = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys=keys,
        now=NOW + timedelta(days=7),
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert at_expiry.status == "expired"

    not_yet = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys=keys,
        now=NOW - timedelta(seconds=301),
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert not_yet.status == "not_yet_valid"
    assert not_yet.valid is False


def test_pure_evaluation_installation_release_and_clock(licensing):
    installation_id = "inst_" + "c" * 32
    other = "inst_" + "d" * 32
    keys = {KID: _pem_public(licensing.handler.private_key)}

    mismatch = evaluate_entitlement(
        _fake_entitlement(licensing.handler.private_key, installation_id),
        installation_id=other,
        public_keys=keys,
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert mismatch.status == "invalid"
    assert mismatch.reason == "installation_mismatch"
    assert mismatch.installation_match is False

    other_release = evaluate_entitlement(
        _fake_entitlement(licensing.handler.private_key, installation_id, rel="oneone-2"),
        installation_id=installation_id,
        public_keys=keys,
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert other_release.status == "active"
    assert other_release.valid is True
    assert other_release.release_eligible is False

    wildcard = evaluate_entitlement(
        _fake_entitlement(licensing.handler.private_key, installation_id, rel="*"),
        installation_id=installation_id,
        public_keys=keys,
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert wildcard.release_eligible is True

    anomaly = evaluate_entitlement(
        _fake_entitlement(licensing.handler.private_key, installation_id),
        installation_id=installation_id,
        public_keys=keys,
        now=NOW,
        last_observed_at=NOW + timedelta(minutes=10),
        required_release=RELEASE,
    )
    assert anomaly.status == "clock_anomaly"
    assert anomaly.clock_anomaly is True
    assert anomaly.valid is False


def test_pure_evaluation_rejects_tampering_and_unknown_keys(licensing):
    installation_id = "inst_" + "e" * 32
    signed = _fake_entitlement(licensing.handler.private_key, installation_id)
    header, payload, signature = signed.split(".")
    tampered = f"{header}.{payload}.{'A' * len(signature)}"

    keys = {KID: _pem_public(licensing.handler.private_key)}
    decision = evaluate_entitlement(
        tampered,
        installation_id=installation_id,
        public_keys=keys,
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert decision.status == "invalid"
    assert decision.reason == "bad_signature"

    unknown = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys={"other-key": keys[KID]},
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert unknown.status == "invalid"
    assert unknown.reason == "unknown_key"

    unconfigured = evaluate_entitlement(
        signed,
        installation_id=installation_id,
        public_keys={},
        now=NOW,
        last_observed_at=None,
        required_release=RELEASE,
    )
    assert unconfigured.status == "invalid"
    assert unconfigured.reason == "verification_unconfigured"


def test_dev_mode_never_enabled_in_production():
    with pytest.raises(ValueError):
        Settings(environment="production", license_dev_mode=True, secret_key="x" * 40)
    with pytest.raises(ValueError):
        Settings(environment="production", license_service_url="http://license.example.com")
    assert Settings(environment="test", license_dev_mode=True).license_dev_mode is True


# ---------------------------------------------------------------------------
# API behaviour
# ---------------------------------------------------------------------------


def test_status_creates_and_persists_installation_identity(client, engine, licensing):
    first = client.get("/api/v1/license/status")
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "missing"
    assert body["installation_id"].startswith("inst_")
    assert body["service_configured"] is True
    assert body["checked_at"].endswith("Z")
    assert first.headers["cache-control"] == "no-store"

    second = client.get("/api/v1/license/status")
    assert second.json()["installation_id"] == body["installation_id"]

    with Session(engine) as session:
        rows = session.exec(select(AppLicenseIdentity)).all()
    assert len(rows) == 1
    assert rows[0].installation_id == body["installation_id"]


def test_activate_then_status_is_active(client, licensing):
    licensing.handler.base = real_now()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "A" * 43})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "active"
    assert body["licensed"] is True
    assert body["days"] == 7
    activated = datetime.fromisoformat(body["activated_at"].replace("Z", "+00:00"))
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    assert expires - activated == timedelta(days=7)
    assert body["clock"]["last_observed_at"] is not None

    text = response.text
    assert "oneone_act_" not in text
    assert "PRIVATE KEY" not in text
    assert "signed_entitlement" not in text

    status = client.get("/api/v1/license/status").json()
    assert status["status"] == "active"
    assert status["entitlement_id"] == body["entitlement_id"]


def test_license_response_never_returns_token_or_key(client, licensing, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    token = "oneone_act_" + "Z" * 43
    response = client.post("/api/v1/license/activate", json={"token": token})
    assert response.status_code == 200
    assert token not in response.text
    assert token not in caplog.text


def test_service_error_mapping(client, licensing):
    licensing.handler.mode = "renewal_required"
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "B" * 43})
    assert response.status_code == 409
    assert response.json()["code"] == "renewal_required"

    licensing.handler.mode = "invalid_token"
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "C" * 43})
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_token"

    licensing.handler.mode = "revoked"
    response = client.post("/api/v1/license/renew", json={"token": "oneone_act_" + "D" * 43})
    assert response.status_code == 410
    assert response.json()["code"] == "pass_revoked"


def test_verification_failure_changes_no_state(client, engine, licensing):
    licensing.handler.private_key = Ed25519PrivateKey.generate()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "E" * 43})
    assert response.status_code == 503
    assert response.json()["code"] == "verification_failed"
    with Session(engine) as session:
        assert session.exec(select(LicenseEntitlement)).all() == []


def test_installation_mismatch_from_service_changes_no_state(client, engine, licensing):
    licensing.handler.installation_override = "inst_" + "9" * 32
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "F" * 43})
    assert response.status_code == 503
    assert response.json()["code"] in {"verification_failed", "invalid_service_response"}
    with Session(engine) as session:
        assert session.exec(select(LicenseEntitlement)).all() == []


def test_outage_preserves_local_verification(client, engine, licensing):
    licensing.handler.base = real_now()
    assert client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "G" * 43}
    ).status_code == 200
    licensing.stop()

    status = client.get("/api/v1/license/status")
    assert status.status_code == 200
    assert status.json()["status"] == "active"

    renewal = client.post("/api/v1/license/renew", json={"token": "oneone_act_" + "H" * 43})
    assert renewal.status_code == 503
    assert renewal.json()["code"] == "service_unavailable"
    assert client.get("/api/v1/license/status").json()["status"] == "active"


def test_renew_uses_service_and_extends(client, licensing):
    licensing.handler.base = real_now()
    licensing.handler.days = 7
    first = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "I" * 43})
    assert first.status_code == 200
    first_expiry = datetime.fromisoformat(first.json()["expires_at"].replace("Z", "+00:00"))

    licensing.handler.base = real_now()
    licensing.handler.days = 30
    renewal = client.post("/api/v1/license/renew", json={"token": "oneone_act_" + "J" * 43})
    assert renewal.status_code == 200
    body = renewal.json()
    assert body["status"] == "active"
    extended = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    assert extended > first_expiry
    assert extended - datetime.fromisoformat(
        body["activated_at"].replace("Z", "+00:00")
    ) == timedelta(days=30)


def test_role_boundaries(client, viewer_client, anonymous_client, licensing):
    assert anonymous_client.get("/api/v1/license/status").status_code == 401
    assert anonymous_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "K" * 43}
    ).status_code == 401

    assert viewer_client.get("/api/v1/license/status").status_code == 200
    forbidden = viewer_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "L" * 43}
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "not_authorized"
    assert viewer_client.post(
        "/api/v1/license/installation/rotate",
        json={"confirm": "rotate-installation-identity"},
    ).status_code == 403


def test_admin_allowlist_restricts_owner(client, licensing, monkeypatch):
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", '["someone-else@example.com"]')
    get_settings.cache_clear()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "M" * 43})
    assert response.status_code == 403
    assert response.json()["code"] == "not_authorized"


def test_designated_administrator_is_authorized(client, licensing, monkeypatch):
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", json.dumps([OWNER_EMAIL]))
    get_settings.cache_clear()
    licensing.handler.base = real_now()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "N" * 43})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"


def test_designated_administrator_works_across_workspaces(client, licensing, monkeypatch):
    # Authority is deployment-wide: an allowlisted account keeps acting after it
    # switches to a workspace where it is only an admin, not the owner.
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", json.dumps([OWNER_EMAIL]))
    get_settings.cache_clear()
    switch = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switch.status_code == 200, switch.text
    assert switch.json()["role"] == "admin"
    licensing.handler.base = real_now()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "R" * 43})
    assert response.status_code == 200, response.text


def test_viewer_is_denied_even_when_allowlisted(
    client, viewer_client, licensing, monkeypatch
):
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", json.dumps([VIEWER_EMAIL]))
    get_settings.cache_clear()
    response = viewer_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "O" * 43}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "not_authorized"


def test_production_without_administrator_fails_closed(client, licensing, monkeypatch):
    # An owner session must not become the installation administrator by
    # default in production. Status stays readable.
    monkeypatch.setenv("ONEONE_ENVIRONMENT", "production")
    monkeypatch.setenv("ONEONE_LICENSE_SERVICE_URL", "https://license.example.invalid")
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", "[]")
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    response = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "P" * 43})
    assert response.status_code == 503
    assert response.json()["code"] == "admin_unconfigured"
    assert client.get("/api/v1/license/status").status_code == 200


def test_api_key_principal_cannot_administer(engine, licensing):
    from app.api.routes.license import LicenseApiError, license_administrator
    from app.auth import Principal

    with Session(engine) as session:
        user = session.get(User, "usr_inni")
        workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
    principal = Principal(
        user=user, workspace=workspace, role="owner", api_key_id="key_unit"
    )
    with pytest.raises(LicenseApiError) as error:
        license_administrator(principal)
    assert error.value.status_code == 403


def test_administration_remains_available_after_pass_expiry(client, licensing):
    # An expired pass keeps login, status and administration available so the
    # owner can renew; only runtime admission is a later enforcement slice.
    licensing.handler.base = real_now() - timedelta(days=8)
    activated = client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "Q" * 43}
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "expired"

    rotated = client.post(
        "/api/v1/license/installation/rotate",
        json={"confirm": "rotate-installation-identity"},
    )
    assert rotated.status_code == 200, rotated.text


def test_rotate_installation_requires_confirmation_and_retires_identity(
    client, engine, licensing
):
    original = client.get("/api/v1/license/status").json()["installation_id"]
    bad = client.post("/api/v1/license/installation/rotate", json={"confirm": "nope"})
    assert bad.status_code == 422
    assert bad.json()["code"] == "confirmation_required"

    rotated = client.post(
        "/api/v1/license/installation/rotate",
        json={"confirm": "rotate-installation-identity"},
    )
    assert rotated.status_code == 200
    body = rotated.json()
    assert body["installation_id"] != original
    assert body["status"] == "missing"
    with Session(engine) as session:
        row = session.get(AppLicenseIdentity, "installation")
    assert row.previous_installation_id == original
    assert row.current_entitlement_id is None


def test_evaluate_local_license_is_read_only(engine):
    from app.licensing.service import evaluate_local_license

    # Explicitly disable the development fallback: this asserts the pure
    # evaluator reports missing without creating installation state.
    strict = get_settings().model_copy(update={"license_dev_mode": False})
    with Session(engine) as session:
        decision = evaluate_local_license(session, strict)
        assert decision.status == "missing"
        assert session.exec(select(AppLicenseIdentity)).all() == []
        assert session.exec(select(LicenseEntitlement)).all() == []


def test_replaying_older_entitlement_does_not_move_pointer(engine):
    from app.licensing.contract import VerifiedEntitlement
    from app.licensing.store import persist_entitlement

    def verified(entitlement_id: str, days: int) -> VerifiedEntitlement:
        return VerifiedEntitlement(
            entitlement_id=entitlement_id,
            installation_id="inst_test",
            pass_id=f"pass_{entitlement_id}",
            key_id=KID,
            issued_at=NOW,
            not_before=NOW,
            expires_at=NOW + timedelta(days=days),
            days=days,
            release=RELEASE,
            issuer="oneone-licensing",
            version=1,
            renewed_from=None,
            raw="raw",
        )

    with Session(engine) as session:
        identity = AppLicenseIdentity(installation_id="inst_test")
        session.add(identity)
        session.commit()
        newer = persist_entitlement(session, verified("ent_new", 30), identity)
        # Replaying the older pass (lost response retried after renewal) must not
        # move the installation pointer backwards.
        persist_entitlement(session, verified("ent_old", 7), identity)
        session.refresh(identity)
        assert identity.current_entitlement_id == newer.id

    with Session(engine) as session:
        stored = session.get(AppLicenseIdentity, "installation")
        assert stored is not None
        assert stored.current_entitlement_id == "ent_new"


def test_activation_token_shape_is_validated(client, licensing):
    response = client.post("/api/v1/license/activate", json={"token": "   "})
    assert response.status_code == 422
    response = client.post("/api/v1/license/activate", json={"token": "short"})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Runtime admission and expiry enforcement
# ---------------------------------------------------------------------------

AGENT_ID = "hotel-reservation-agent"


def _install_entitlement(
    engine,
    licensing,
    *,
    base: datetime,
    days: int = 7,
    release: str = RELEASE,
    signed_iid: str | None = None,
    entitlement_id: str = "ent_" + "e" * 32,
    signed_entitlement: str | None = None,
) -> str:
    """Install a signed entitlement for the current installation identity."""

    from app.licensing.installation import get_or_create_installation

    with Session(engine) as session:
        identity = get_or_create_installation(session)
        iid = identity.installation_id
        signed = signed_entitlement or sign_entitlement(
            _claims(signed_iid or iid, base=base, days=days, rel=release, ent=entitlement_id),
            licensing.handler.private_key,
            KID,
        )
        session.add(
            LicenseEntitlement(
                id=entitlement_id,
                installation_id=iid,
                pass_id="pass_" + "3" * 32,
                key_id=KID,
                days=days,
                release=release,
                signed_entitlement=signed,
                issued_at=base,
                not_before=base,
                expires_at=base + timedelta(days=days),
                received_at=real_now(),
            )
        )
        identity.current_entitlement_id = entitlement_id
        session.add(identity)
        session.commit()
        return iid


def _create_session(client: TestClient, **overrides):
    payload = {"agent_id": AGENT_ID, "channel": "Web", **overrides}
    return client.post("/api/v1/runtime/sessions", json=payload)


def test_new_session_requires_an_active_entitlement(client, licensing):
    response = _create_session(client)
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "license_missing"
    assert response.headers["cache-control"] == "no-store"


def test_active_entitlement_admits_and_records_admission(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_active")
    response = _create_session(client)
    assert response.status_code == 201, response.text
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, response.json()["id"])
    assert runtime is not None
    assert runtime.admission_entitlement_id == "ent_active"
    assert runtime.admission_checked_at is not None


def test_expired_entitlement_blocks_new_sessions(client, licensing, engine):
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_expired"
    )
    response = _create_session(client)
    assert response.status_code == 403
    assert response.json()["code"] == "license_expired"
    assert "renew" in response.json()["detail"].lower()


def test_release_ineligible_entitlement_blocks_new_sessions(client, licensing, engine):
    _install_entitlement(
        engine,
        licensing,
        base=real_now(),
        release="oneone-2",
        entitlement_id="ent_other_release",
    )
    response = _create_session(client)
    assert response.status_code == 403
    assert response.json()["code"] == "license_release_ineligible"


def test_installation_mismatch_blocks_new_sessions(client, licensing, engine):
    _install_entitlement(
        engine,
        licensing,
        base=real_now(),
        signed_iid="inst_" + "9" * 32,
        entitlement_id="ent_mismatch",
    )
    response = _create_session(client)
    assert response.status_code == 403
    assert response.json()["code"] == "license_installation_mismatch"


def test_malformed_entitlement_blocks_new_sessions(client, licensing, engine):
    _install_entitlement(
        engine,
        licensing,
        base=real_now(),
        entitlement_id="ent_malformed",
        signed_entitlement="not-a-signed-entitlement",
    )
    response = _create_session(client)
    assert response.status_code == 403
    assert response.json()["code"] in {"license_invalid", "license_unverifiable"}


def test_clock_anomaly_blocks_new_sessions(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_clock")
    with Session(engine) as session:
        identity = session.get(AppLicenseIdentity, "installation")
        identity.last_observed_at = real_now() + timedelta(minutes=10)
        session.add(identity)
        session.commit()
    response = _create_session(client)
    assert response.status_code == 403
    assert response.json()["code"] == "license_clock_anomaly"


def test_service_outage_does_not_block_locally_verified_sessions(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_outage")
    licensing.stop()
    response = _create_session(client)
    assert response.status_code == 201, response.text


def test_active_session_continues_after_expiry(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_live")
    created = _create_session(client)
    assert created.status_code == 201
    session_id = created.json()["id"]

    # Replace the pointer with an already-expired pass; the active session was
    # admitted while licensed and must keep working.
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_later"
    )
    assert _create_session(client).status_code == 403
    message = client.post(
        f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "Are you open?"}
    )
    # The turn is not blocked by licensing; without a configured LLM it fails
    # later with a provider error, which proves admission was not re-evaluated.
    assert message.status_code in {200, 503}, message.text
    assert "license" not in message.text.lower()
    # A reconnect within the session deadline is still allowed after expiry.
    ticket = client.post(
        f"/api/v1/runtime/sessions/{session_id}/connection-ticket?transport=stream"
    )
    assert ticket.status_code == 200, ticket.text
    ended = client.post(f"/api/v1/runtime/sessions/{session_id}/end", json={})
    assert ended.status_code == 200


def test_session_deadline_blocks_messages_and_tickets(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_deadline")
    created = _create_session(client)
    assert created.status_code == 201
    session_id = created.json()["id"]
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, session_id)
        runtime.session_deadline_at = real_now() - timedelta(seconds=1)
        session.add(runtime)
        session.commit()

    message = client.post(
        f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "Are you open?"}
    )
    assert message.status_code == 409
    assert "maximum duration" in message.json()["detail"].lower()
    ticket = client.post(
        f"/api/v1/runtime/sessions/{session_id}/connection-ticket?transport=stream"
    )
    assert ticket.status_code == 409
    # A brand-new admitted session still works.
    assert _create_session(client).status_code == 201


def test_legacy_session_deadline_is_derived_from_created_at(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_legacy")
    created = _create_session(client)
    session_id = created.json()["id"]
    with Session(engine) as session:
        runtime = session.get(RuntimeSession, session_id)
        runtime.session_deadline_at = None
        runtime.created_at = real_now() - timedelta(
            seconds=get_settings().runtime_session_max_seconds + 60
        )
        session.add(runtime)
        session.commit()
    message = client.post(
        f"/api/v1/runtime/sessions/{session_id}/messages", json={"text": "Are you open?"}
    )
    assert message.status_code == 409


def test_reconnect_ticket_continues_but_new_session_is_blocked(client, licensing, engine):
    _install_entitlement(engine, licensing, base=real_now(), entitlement_id="ent_reconnect")
    created = _create_session(client)
    assert created.status_code == 201
    session_id = created.json()["id"]
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_reconnect_x"
    )
    ticket = client.post(
        f"/api/v1/runtime/sessions/{session_id}/connection-ticket?transport=stream"
    )
    assert ticket.status_code == 200
    assert _create_session(client).status_code == 403


def test_retry_does_not_create_unadmitted_session(client, licensing, engine):
    assert _create_session(client).status_code == 403
    assert _create_session(client).status_code == 403
    with Session(engine) as session:
        assert session.exec(select(RuntimeSession)).all() == []


def test_evaluation_creation_is_gated(client, licensing, engine):
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_eval"
    )
    response = client.post("/api/v1/tests/test_01/run")
    assert response.status_code == 403
    assert response.json()["code"] == "license_expired"


def test_public_channel_creation_is_gated(client, licensing, engine):
    from app.models import ChannelDeployment

    with Session(engine) as session:
        channel = session.get(ChannelDeployment, "web")
        channel.status = "live"
        channel.agent_id = AGENT_ID
        channel.allowed_domains = []
        session.add(channel)
        session.commit()
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_public"
    )
    response = client.post(
        "/api/v1/public/channels/web/sessions", json={"user_name": "Visitor"}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "license_expired"


def test_management_remains_available_after_expiry(client, licensing, engine):
    _install_entitlement(
        engine, licensing, base=real_now() - timedelta(days=8), entitlement_id="ent_manage"
    )
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.get("/api/v1/data/export").status_code == 200
    assert client.get("/api/v1/telephony/calls").status_code == 200
    status = client.get("/api/v1/license/status").json()
    assert status["status"] == "expired"
    assert status["admission_allowed"] is False
    assert status["admission_reason"] == "expired"
    # Administrator recovery remains available after expiry, then renewal with a
    # fresh pass restores admission.
    rotated = client.post(
        "/api/v1/license/installation/rotate",
        json={"confirm": "rotate-installation-identity"},
    )
    assert rotated.status_code == 200, rotated.text
    licensing.handler.base = real_now()
    renewed = client.post(
        "/api/v1/license/renew", json={"token": "oneone_act_" + "S" * 43}
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["admission_allowed"] is True
