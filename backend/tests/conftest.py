import json
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.auth import hash_password
from app.core.config import get_settings
from app.core.db import TenantSession, get_session
from app.main import create_app
from app.models import User, Workspace, WorkspaceMember
from app.seed import (
    DEMO_WORKSPACE_ID,
    seed_analytics_data,
    seed_campaigns_data,
    seed_channels_data,
    seed_demo_data,
    seed_knowledge_data,
    seed_telephony_data,
    seed_tests_data,
    seed_tools_data,
    seed_webhooks_data,
)

# Re-export the shared licensing fixtures so every suite can request them.
from tests.licensing_fixtures import licensing, viewer_client  # noqa: F401

TEST_PASSWORD = "Test-Password-123"
ACME_WORKSPACE_ID = "ws_acme"
VIEWER_USER_ID = "usr_viewer"
VIEWER_EMAIL = "viewer@oneonelabs.dev"
OWNER_EMAIL = "inni@oneonelabs.dev"


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("ONEONE_SECRET_KEY", "test-only-encryption-key-do-not-deploy")
    monkeypatch.setenv("ONEONE_REDIS_URL", "")
    monkeypatch.setenv("ONEONE_ENVIRONMENT", "development")
    # Development licensing fallback so the deterministic suite can create
    # sessions and dials without a signed entitlement. Tests that exercise
    # enforcement set ONEONE_LICENSE_DEV_MODE=false explicitly.
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "true")
    monkeypatch.setenv("ONEONE_ALLOW_UNPUBLISHED_AGENTS", "true")
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "")
    monkeypatch.setenv("ONEONE_EMBEDDING_LOCAL_MODEL_PATH", "")
    monkeypatch.setenv("ONEONE_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge-storage"))
    get_settings.cache_clear()
    from app import telemetry
    from app.embeddings import clear_embedding_cache
    from app.recording_storage import clear_recording_storage_cache
    from app.runtime import clear_llm_clients
    from app.storage import clear_storage_cache
    from app.voice_registry import reset_local_voice_registry

    # Telemetry providers and the shared log rate limiter are process-wide; reset
    # both so one test cannot leak suppression counts or a shut-down provider
    # into the next (for example caplog assertions in the licensing suite).
    telemetry.reset_telemetry_for_tests()
    telemetry.reset_rate_limiter_for_tests()
    clear_embedding_cache()
    clear_storage_cache()
    clear_recording_storage_cache()
    clear_llm_clients()
    reset_local_voice_registry()
    from app.security import login_limiter
    login_limiter.clear()
    yield
    from app.embeddings import clear_embedding_cache
    from app.recording_storage import clear_recording_storage_cache
    from app.runtime import clear_llm_clients
    from app.storage import clear_storage_cache
    from app.voice_registry import reset_local_voice_registry

    clear_embedding_cache()
    clear_storage_cache()
    clear_recording_storage_cache()
    clear_llm_clients()
    reset_local_voice_registry()
    telemetry.reset_telemetry_for_tests()
    telemetry.reset_rate_limiter_for_tests()
    get_settings.cache_clear()


def seed_test_accounts(session: Session) -> None:
    owner = User(
        id="usr_inni",
        email=OWNER_EMAIL,
        name="Inni",
        password_hash=hash_password(TEST_PASSWORD),
        avatar_color="blue",
    )
    viewer = User(
        id=VIEWER_USER_ID,
        email=VIEWER_EMAIL,
        name="Viewer",
        password_hash=hash_password(TEST_PASSWORD),
        avatar_color="violet",
    )
    demo = Workspace(id=DEMO_WORKSPACE_ID, name="Inni's workspace", slug="inni")
    acme = Workspace(id=ACME_WORKSPACE_ID, name="Acme", slug="acme")
    session.add(owner)
    session.add(viewer)
    session.add(demo)
    session.add(acme)
    session.commit()
    session.add(
        WorkspaceMember(
            id="wsm_owner_demo",
            workspace_id=DEMO_WORKSPACE_ID,
            user_id=owner.id,
            role="owner",
        )
    )
    session.add(
        WorkspaceMember(
            id="wsm_owner_acme",
            workspace_id=ACME_WORKSPACE_ID,
            user_id=owner.id,
            role="admin",
        )
    )
    session.add(
        WorkspaceMember(
            id="wsm_viewer_demo",
            workspace_id=DEMO_WORKSPACE_ID,
            user_id=viewer.id,
            role="viewer",
        )
    )
    session.commit()


@pytest.fixture()
def engine() -> Engine:
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)
    with Session(test_engine) as session:
        seed_test_accounts(session)
    with TenantSession(test_engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        seed_demo_data(session)
        seed_knowledge_data(session)
        seed_tools_data(session)
        seed_telephony_data(session)
        seed_tests_data(session)
        seed_channels_data(session)
        seed_campaigns_data(session)
        seed_analytics_data(session)
        seed_webhooks_data(session)
    return test_engine


@pytest.fixture()
def client(engine: Engine) -> Generator[TestClient, None, None]:
    app = create_app(init_storage=False, engine=engine)

    def override_session() -> Generator[Session, None, None]:
        with TenantSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as test_client:
        login = test_client.post(
            "/api/v1/auth/login",
            json={"email": OWNER_EMAIL, "password": TEST_PASSWORD},
        )
        assert login.status_code == 200, login.text
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def anonymous_client(engine: Engine) -> Generator[TestClient, None, None]:
    app = create_app(init_storage=False, engine=engine)

    def override_session() -> Generator[Session, None, None]:
        with TenantSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


class _LLMHandler(BaseHTTPRequestHandler):
    """Deterministic OpenAI-compatible provider used only by the test suite."""

    requests: list[dict[str, Any]] = []
    calls: int = 0

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        type(self).requests.append(
            {"path": self.path, "body": body.decode("utf-8")}
        )
        payload = json.loads(body.decode("utf-8") or "{}")
        messages = payload.get("messages", [])
        last = messages[-1] if messages else {}
        role = last.get("role")
        text = str(last.get("content", ""))
        lowered = text.lower()

        if role == "tool":
            if "transfer" in lowered:
                message = {
                    "content": (
                        "I'm connecting you with the front desk or billing team now."
                    )
                }
            elif "end_call" in lowered:
                message = {"content": "Thanks for calling Innl's Boutique Hotel."}
            else:
                message = {"content": "Happy to help with that."}
        elif role == "user" and any(
            keyword in lowered
            for keyword in ("front desk", "human", "manager", "refund", "billing")
        ):
            type(self).calls += 1
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{type(self).calls}",
                        "type": "function",
                        "function": {
                            "name": "transfer_to_human",
                            "arguments": json.dumps({"department": "front desk"}),
                        },
                    }
                ],
            }
        elif "rival" in lowered or "compare" in lowered:
            message = {
                "content": "Innl's Boutique Hotel focuses on our own service and amenities."
            }
        elif "32nd" in lowered or "octember" in lowered:
            message = {"content": "Could you clarify the check-in date?"}
        elif "cancel" in lowered or "fee" in lowered:
            message = {
                "content": "You can cancel up to 48 hours before arrival without a fee."
            }
        elif "king" in lowered or "weekend" in lowered:
            message = {
                "content": (
                    "Yes, we have a king room available this weekend, and breakfast "
                    "is included."
                )
            }
        elif "thursday" in lowered or "demo" in lowered:
            message = {"content": "Great, your demo is booked for Thursday."}
        elif "support" in lowered:
            message = {
                "content": "Our support team can help; let's book a demo on Thursday."
            }
        elif "budget" in lowered or "pricing" in lowered:
            message = {"content": "Our pricing plans can fit a $2,000 monthly budget."}
        else:
            message = {"content": "Happy to help with that."}

        data = json.dumps({"choices": [{"message": message}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture()
def llm_server(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[dict[str, Any], None, None]:
    Handler = type("LLMHandler", (_LLMHandler,), {"requests": [], "calls": 0})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings = get_settings().model_copy(
        update={
            "llm_base_url": f"http://127.0.0.1:{server.server_port}",
            "llm_model": "oneone-test-model",
            "llm_api_key": "test-key",
            "allow_installation_llm": True,
        }
    )
    monkeypatch.setattr("app.runtime.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.routes.runtime.get_settings", lambda: settings)
    try:
        yield {"url": settings.llm_base_url, "requests": Handler.requests}
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
