"""First-owner installation setup codes, claims, and administrator binding."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event, text
from sqlmodel import Session, SQLModel, select

from app.auth import create_api_key
from app.core.config import get_settings
from app.installation_setup import (
    SetupError,
    claim_setup_code,
    get_installation_administrator,
    hash_setup_code,
    issue_setup_code,
)
from app.models import (
    InstallationAdministrator,
    InstallationSetupCode,
    User,
    Workspace,
    WorkspaceMember,
)
from tests.conftest import (
    ACME_WORKSPACE_ID,
    DEMO_WORKSPACE_ID,
    OWNER_EMAIL,
    VIEWER_EMAIL,
    VIEWER_USER_ID,
)

OWNER_ID = "usr_inni"
OTHER_ADMIN_EMAIL = "other-admin@example.com"


def real_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _issue(engine, *, email: str = OWNER_EMAIL, ttl_minutes: int = 60, now=None):
    with Session(engine) as session:
        return issue_setup_code(
            session, email=email, ttl_minutes=ttl_minutes, now=now
        )


def _claim(client, token: str, workspace_id: str = DEMO_WORKSPACE_ID):
    return client.post(
        "/api/v1/installation/setup/claim",
        json={"code": token, "workspace_id": workspace_id},
    )


def test_setup_endpoints_require_an_authenticated_session(anonymous_client):
    assert anonymous_client.get("/api/v1/installation/setup").status_code == 401
    assert _claim(anonymous_client, "oneone_setup_" + "a" * 43).status_code == 401


def _claim_with_headers(client, token: str, headers: dict[str, str]) -> int:
    return client.post(
        "/api/v1/installation/setup/claim",
        json={"code": token, "workspace_id": DEMO_WORKSPACE_ID},
        headers=headers,
    ).status_code


def test_setup_rejects_workspace_api_keys(engine, anonymous_client):
    with Session(engine) as session:
        secret, _ = create_api_key(
            session, DEMO_WORKSPACE_ID, "setup-test", role="owner"
        )
    headers = {"Authorization": f"Bearer {secret}"}
    assert (
        anonymous_client.get(
            "/api/v1/installation/setup", headers=headers
        ).status_code
        == 403
    )
    assert (
        _claim_with_headers(anonymous_client, "oneone_setup_" + "b" * 43, headers)
        == 403
    )


def test_claim_binds_administrator_and_authorizes_license(
    client, engine, licensing, monkeypatch
):
    token, record = _issue(engine)
    response = _claim(client, token)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["administrator"]["user_id"] == OWNER_ID
    assert token not in response.text

    with Session(engine) as session:
        administrator = get_installation_administrator(session)
        assert administrator is not None
        assert administrator.user_id == OWNER_ID
        stored = session.get(InstallationSetupCode, record.id)
        assert stored is not None
        assert stored.consumed_at is not None
        # Only the digest is stored, never the plaintext code.
        assert stored.code_hash != token
        assert token not in stored.code_hash

    status = client.get("/api/v1/installation/setup")
    assert status.status_code == 200
    status_body = status.json()
    assert status_body["administrator_configured"] is True
    assert status_body["administrator_is_current_user"] is True
    assert token not in status.text

    # The persisted user-id binding authorizes licensing even when the legacy
    # allowlist names a different account.
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", json.dumps([OTHER_ADMIN_EMAIL]))
    get_settings.cache_clear()
    licensing.handler.base = real_now()
    activated = client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "S" * 43}
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"


def test_wrong_account_cannot_claim(client, engine):
    token, _ = _issue(engine, email=VIEWER_EMAIL)
    response = _claim(client, token)
    assert response.status_code == 403
    assert response.json()["code"] == "invalid_code"
    assert token not in response.text
    with Session(engine) as session:
        assert get_installation_administrator(session) is None


def test_expired_code_is_rejected(client, engine):
    token, _ = _issue(engine, now=real_now() - timedelta(hours=2))
    response = _claim(client, token)
    assert response.status_code == 410
    assert response.json()["code"] == "code_expired"
    with Session(engine) as session:
        assert get_installation_administrator(session) is None


def test_code_can_only_be_claimed_once(client, engine):
    token, _ = _issue(engine)
    assert _claim(client, token).status_code == 200
    replay = _claim(client, token)
    assert replay.status_code == 409
    assert replay.json()["code"] == "code_used"


def test_host_recovery_clears_binding_and_outstanding_codes(client, engine):
    from app.installation_setup import clear_installation_administrator

    first, _ = _issue(engine)
    assert _claim(client, first).status_code == 200
    # Replace the binding with an outstanding code for the recovery path.
    with Session(engine) as session:
        removed, invalidated = clear_installation_administrator(session)
    assert removed is True
    assert invalidated == 0

    with Session(engine) as session:
        assert get_installation_administrator(session) is None

    second, _ = _issue(engine)
    reclaimed = _claim(client, second)
    assert reclaimed.status_code == 200, reclaimed.text
    with Session(engine) as session:
        administrator = get_installation_administrator(session)
        assert administrator is not None
        assert administrator.user_id == OWNER_ID


def test_clear_invalidates_outstanding_codes_too(engine):
    from app.installation_setup import clear_installation_administrator

    _issue(engine)
    with Session(engine) as session:
        removed, invalidated = clear_installation_administrator(session)
    assert removed is False
    assert invalidated == 1
    with Session(engine) as session:
        assert session.exec(select(InstallationSetupCode)).all() == []


def test_reissue_invalidates_the_outstanding_code(client, engine):
    first, _ = _issue(engine)
    second, _ = _issue(engine)

    old = _claim(client, first)
    assert old.status_code == 403
    assert old.json()["code"] == "invalid_code"

    current = _claim(client, second)
    assert current.status_code == 200, current.text
    with Session(engine) as session:
        rows = session.exec(select(InstallationSetupCode)).all()
    assert [row.consumed_at is not None for row in rows] == [True]


def test_claim_requires_a_workspace_the_account_owns(client, engine):
    token, _ = _issue(engine)
    # The owner is only an admin in ACME, not its owner.
    response = _claim(client, token, workspace_id=ACME_WORKSPACE_ID)
    assert response.status_code == 403
    assert response.json()["code"] == "workspace_not_owned"
    with Session(engine) as session:
        record = session.exec(
            select(InstallationSetupCode).where(
                InstallationSetupCode.user_id == OWNER_ID
            )
        ).one()
        assert record.consumed_at is None


def test_claim_selects_the_owned_workspace_before_license_activation(client, engine, licensing):
    with Session(engine) as session:
        membership = session.exec(
            select(WorkspaceMember).where(
                WorkspaceMember.user_id == OWNER_ID,
                WorkspaceMember.workspace_id == ACME_WORKSPACE_ID,
            )
        ).one()
        membership.role = "viewer"
        session.add(membership)
        session.commit()

    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200, switched.text
    assert switched.json()["role"] == "viewer"
    token, _ = _issue(engine)
    rejected = _claim(client, "oneone_setup_" + "x" * 43)
    assert rejected.status_code == 403
    assert client.get("/api/v1/auth/me").json()["workspace"]["id"] == ACME_WORKSPACE_ID

    claimed = _claim(client, token)
    assert claimed.status_code == 200, claimed.text
    current = client.get("/api/v1/auth/me").json()
    assert current["workspace"]["id"] == DEMO_WORKSPACE_ID
    assert current["role"] == "owner"
    licensing.handler.base = real_now()
    activated = client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "J" * 43}
    )
    assert activated.status_code == 200, activated.text


def test_claim_rolls_back_when_the_administrator_insert_conflicts(
    client, engine, monkeypatch
):
    with Session(engine) as session:
        session.add(
            InstallationAdministrator(
                id="installation",
                user_id=VIEWER_USER_ID,
                claimed_at=real_now(),
                created_at=real_now(),
                updated_at=real_now(),
            )
        )
        session.commit()
    token, record = _issue(engine)
    # Simulate the pre-check seeing no administrator, as two concurrent claims
    # can, so the insert itself must fail and roll back the consumption.
    monkeypatch.setattr(
        "app.installation_setup.get_installation_administrator", lambda _session: None
    )
    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200, switched.text
    response = _claim(client, token)
    assert response.status_code == 409
    assert response.json()["code"] == "already_configured"
    assert client.get("/api/v1/auth/me").json()["workspace"]["id"] == ACME_WORKSPACE_ID
    with Session(engine) as session:
        stored = session.get(InstallationSetupCode, record.id)
        assert stored is not None
        assert stored.consumed_at is None
        administrator = session.get(InstallationAdministrator, "installation")
        assert administrator is not None
        assert administrator.user_id == VIEWER_USER_ID


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not os.environ.get("ONEONE_TEST_INSTALLATION_DATABASE_URL"),
                reason="requires the dedicated oneone_setup_test PostgreSQL database",
            ),
        ),
    ]
)
def setup_concurrency_account(request, tmp_path):
    if request.param == "postgres":
        url = os.environ["ONEONE_TEST_INSTALLATION_DATABASE_URL"]
        engine = create_engine(url)
    else:
        engine = create_engine(
            f"sqlite:///{(tmp_path / 'concurrent-setup.db').as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(engine, "connect")
        def _sqlite_wal(dbapi_connection, _record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

        SQLModel.metadata.create_all(engine)

    suffix = uuid4().hex
    user_id = f"usr_setup_{suffix}"
    workspace_id = f"ws_setup_{suffix}"
    email = f"setup-{suffix}@example.test"
    try:
        if request.param == "postgres":
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT current_database()")) == "oneone_setup_test"
                assert connection.scalar(text("SELECT current_user")) == "oneone_app"
                assert not connection.scalar(
                    text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
                )
        with Session(engine) as session:
            assert get_installation_administrator(session) is None, (
                "The dedicated setup test database must start without a binding"
            )
            session.add(User(id=user_id, email=email, name="Setup", password_hash=""))
            session.add(Workspace(id=workspace_id, name="Setup", slug=f"setup-{suffix}"))
            session.flush()
            session.add(
                WorkspaceMember(
                    id=f"wsm_{suffix}", workspace_id=workspace_id, user_id=user_id, role="owner"
                )
            )
            session.commit()
        try:
            yield engine, user_id, workspace_id, email
        finally:
            with Session(engine) as session:
                for model in (InstallationAdministrator, InstallationSetupCode, WorkspaceMember):
                    session.execute(delete(model).where(model.user_id == user_id))
                session.execute(delete(Workspace).where(Workspace.id == workspace_id))
                session.execute(delete(User).where(User.id == user_id))
                session.commit()
    finally:
        engine.dispose()


def test_concurrent_claims_have_exactly_one_winner(setup_concurrency_account):
    engine, user_id, workspace_id, email = setup_concurrency_account
    token, _ = _issue(engine, email=email)

    def claim(_index: int) -> str:
        with Session(engine) as session:
            try:
                claim_setup_code(
                    session, code=token, user_id=user_id, workspace_id=workspace_id
                )
                return "ok"
            except SetupError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))
    assert results.count("ok") == 1
    assert set(results) <= {"ok", "code_used", "already_configured"}

    with Session(engine) as session:
        administrator = get_installation_administrator(session)
        assert administrator is not None
        assert administrator.user_id == user_id
        code = session.exec(
            select(InstallationSetupCode).where(InstallationSetupCode.user_id == user_id)
        ).one()
        assert code.consumed_at is not None


@pytest.mark.parametrize("has_pending_code", [False, True])
def test_concurrent_issuance_leaves_one_pending_code(setup_concurrency_account, has_pending_code):
    engine, user_id, _workspace_id, email = setup_concurrency_account
    original = _issue(engine, email=email)[0] if has_pending_code else None
    start = Barrier(4)

    def issue(_index: int) -> str:
        start.wait(timeout=10)
        return _issue(engine, email=email)[0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        issued = list(pool.map(issue, range(4)))
    assert len(set(issued)) == 4

    with Session(engine) as session:
        code = session.exec(
            select(InstallationSetupCode).where(
                InstallationSetupCode.user_id == user_id,
                InstallationSetupCode.consumed_at.is_(None),
            )
        ).one()
        assert code.code_hash in {hash_setup_code(token) for token in issued}
        if original is not None:
            assert code.code_hash != hash_setup_code(original)


def test_persisted_administrator_denies_other_workspace_admins(
    client, viewer_client, engine, licensing
):
    token, _ = _issue(engine)
    assert _claim(client, token).status_code == 200

    # Promote the viewer to a workspace admin so only the installation binding
    # can deny the request.
    with Session(engine) as session:
        membership = session.exec(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == DEMO_WORKSPACE_ID,
                WorkspaceMember.user_id == VIEWER_USER_ID,
            )
        ).one()
        membership.role = "admin"
        session.add(membership)
        session.commit()

    denied = viewer_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "T" * 43}
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "not_authorized"


def test_legacy_allowlist_still_authorizes(client, licensing, monkeypatch):
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", json.dumps([OWNER_EMAIL]))
    get_settings.cache_clear()
    licensing.handler.base = real_now()
    response = client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "U" * 43}
    )
    assert response.status_code == 200, response.text


def test_first_public_signup_has_no_production_administrator(
    anonymous_client, engine, monkeypatch
):
    monkeypatch.setenv("ONEONE_ENVIRONMENT", "production")
    monkeypatch.setenv("ONEONE_LICENSE_SERVICE_URL", "https://license.example.invalid")
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_EMAILS", "[]")
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    # Production requires a shared limiter for signup; rate limiting itself is
    # covered elsewhere and is orthogonal to the administrator boundary.
    monkeypatch.setattr("app.security.shared_limit", lambda *_args: False)
    # The in-process test client speaks plain HTTP, so keep the cookie usable.
    monkeypatch.setenv("ONEONE_COOKIE_SECURE", "false")
    get_settings.cache_clear()

    email = f"signup-{uuid4().hex}@example.test"
    registered = anonymous_client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "Strong-Passw0rd-123",
            "name": "Public Signup",
            "workspace_name": "Signup Workspace",
        },
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["role"] == "owner"

    denied = anonymous_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "V" * 43}
    )
    assert denied.status_code == 503
    assert denied.json()["code"] == "admin_unconfigured"
    with Session(engine) as session:
        assert get_installation_administrator(session) is None


def test_fresh_signup_claims_setup_then_administers(
    anonymous_client, engine, licensing
):
    licensing.handler.base = real_now()
    email = f"fresh-{uuid4().hex}@example.test"
    registered = anonymous_client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "Strong-Passw0rd-123",
            "name": "Fresh Owner",
            "workspace_name": "Fresh Workspace",
        },
    )
    assert registered.status_code == 201, registered.text
    workspace_id = registered.json()["workspace"]["id"]

    # The deterministic adapter has the allowlist empty, so only the claim can
    # authorize this brand-new account.
    token, _ = _issue(engine, email=email)
    claimed = anonymous_client.post(
        "/api/v1/installation/setup/claim",
        json={"code": token, "workspace_id": workspace_id},
    )
    assert claimed.status_code == 200, claimed.text
    assert token not in claimed.text

    activated = anonymous_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "W" * 43}
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"
