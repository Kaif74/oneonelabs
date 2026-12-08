"""Tests for the bounded, streaming workspace data export (app.export)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from app import export as export_module
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Agent,
    Conversation,
    Integration,
    Tool,
    Workspace,
    utcnow,
)

DEMO_WORKSPACE_ID = "ws_demo"
ACME_WORKSPACE_ID = "ws_acme"
REDACTED = "••••"


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides):
    """Point the service at a throwaway export directory and override settings."""

    export_dir = tmp_path / "exports"
    settings = get_settings().model_copy(
        update={"export_dir": str(export_dir), **overrides}
    )
    monkeypatch.setattr(export_module, "get_settings", lambda: settings)
    return settings, export_dir


def _workspace(engine: Engine) -> Workspace:
    with Session(engine) as session:
        workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
        assert workspace is not None
        return workspace


def _artifact_doc(artifact: export_module.ExportArtifact) -> dict:
    return json.loads(Path(artifact.path).read_text(encoding="utf-8"))


def _seed_export_extras(engine: Engine) -> None:
    """Cover a huge transcript, equal sort keys, redaction and another tenant."""

    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        big_transcript = [
            {"id": f"big-{index}", "role": "user", "text": "x" * 2_000}
            for index in range(800)
        ]
        session.add(
            Conversation(
                id="conv_parity_big",
                agent_id="hotel-reservation-agent",
                agent_name="Hotel Reservation Agent",
                started_at=now - timedelta(days=10),
                transcript=big_transcript,
            )
        )
        # Several rows sharing an identical sort timestamp. Inserted in ascending
        # id order so the legacy single-column ORDER BY and the new (column, id)
        # keyset order agree.
        tied_at = now - timedelta(days=11)
        for index, conversation_id in enumerate(
            (
                "conv_parity_tie_a",
                "conv_parity_tie_b",
                "conv_parity_tie_c",
            )
        ):
            session.add(
                Conversation(
                    id=conversation_id,
                    agent_id="hotel-reservation-agent",
                    agent_name="Hotel Reservation Agent",
                    started_at=tied_at,
                    transcript=[{"id": f"tie-{index}", "role": "user", "text": "tie"}],
                )
            )
        session.add(
            Tool(
                id="tool_parity_secret",
                name="parity_secret_tool",
                kind="webhook",
                method="POST",
                endpoint="https://example.test/hook",
                parameters={
                    "api_key": "top-secret",
                    "safe": "keep",
                    "nested": {"password": "hunter2", "empty": ""},
                },
                headers={"Authorization": "Bearer abc", "X-Trace": "keep"},
            )
        )
        session.add(
            Integration(
                id="int_parity",
                provider="slack",
                name="Parity integration",
                config={
                    "password": "hunter2",
                    "channel": "#general",
                    "nested": [{"token": "tok"}, {"token": ""}],
                },
            )
        )
        session.commit()

    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            Agent(
                id="agent_parity_acme",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme parity agent",
            )
        )
        session.add(
            Conversation(
                id="conv_parity_acme",
                workspace_id=ACME_WORKSPACE_ID,
                agent_id="agent_parity_acme",
                agent_name="Acme parity agent",
                started_at=now - timedelta(days=11),
                transcript=[],
            )
        )
        session.commit()


def test_export_artifact_matches_route_payload(
    client, engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    _seed_export_extras(engine)

    artifact = export_module.build_export_artifact(
        workspace=_workspace(engine), engine=engine
    )
    try:
        artifact_doc = _artifact_doc(artifact)
        route_doc = client.get("/api/v1/data/export").json()
    finally:
        artifact.cleanup()

    # Same keys, in the same order.
    assert list(artifact_doc) == list(route_doc)
    artifact_doc.pop("generated_at")
    route_doc.pop("generated_at")
    assert artifact_doc == route_doc

    # Another tenant never leaks in.
    conversation_ids = {item["id"] for item in artifact_doc["conversations"]}
    assert "conv_parity_acme" not in conversation_ids
    agent_ids = {item["id"] for item in artifact_doc["agents"]}
    assert "agent_parity_acme" not in agent_ids

    # The huge transcript survives the stream intact.
    big = next(
        item for item in artifact_doc["conversations"] if item["id"] == "conv_parity_big"
    )
    assert len(big["transcript"]) == 800

    # An empty section is still present with a zero count.
    assert artifact_doc["end_users"] == []
    assert artifact_doc["counts"]["end_users"] == 0


def test_export_counts_agree_with_streamed_records(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    _seed_export_extras(engine)

    artifact = export_module.build_export_artifact(
        workspace=_workspace(engine), engine=engine
    )
    try:
        doc = _artifact_doc(artifact)
    finally:
        artifact.cleanup()

    section_keys = [
        key
        for key in doc
        if key not in {"schema_version", "generated_at", "workspace_id", "workspace", "counts"}
    ]
    assert list(doc["counts"]) == section_keys
    for key in section_keys:
        assert doc["counts"][key] == len(doc[key])


def _file_engine(tmp_path: Path) -> Engine:
    path = (tmp_path / "consistency.db").as_posix()
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _wal(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    SQLModel.metadata.create_all(engine)
    return engine


def test_export_is_consistent_under_concurrent_modification(
    tmp_path: Path, monkeypatch
) -> None:
    engine = _file_engine(tmp_path)
    _configure(monkeypatch, tmp_path, export_batch_size=2)
    now = utcnow()
    with Session(engine) as session:
        session.add(Workspace(id=DEMO_WORKSPACE_ID, name="Inni's workspace", slug="inni"))
        session.commit()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        for index in range(5):
            session.add(
                Conversation(
                    id=f"conv_snap_{index}",
                    agent_id="a",
                    agent_name="A",
                    started_at=now - timedelta(minutes=index),
                    transcript=[],
                )
            )
        session.commit()

    original = export_module._iter_batches
    mutated = {"done": False}

    def mutating_iter_batches(session, model, sort_columns, batch_size):
        for batch in original(session, model, sort_columns, batch_size):
            yield batch
            if model is Conversation and not mutated["done"]:
                mutated["done"] = True
                # A separate connection commits an extra conversation while the
                # export's read transaction is still open. The snapshot taken at
                # the first read must not expose it.
                with Session(engine) as writer:
                    writer.add(
                        Conversation(
                            id="conv_mutated",
                            workspace_id=DEMO_WORKSPACE_ID,
                            agent_id="a",
                            agent_name="A",
                            started_at=now - timedelta(minutes=1),
                            transcript=[],
                        )
                    )
                    writer.commit()

    monkeypatch.setattr(export_module, "_iter_batches", mutating_iter_batches)

    artifact = export_module.build_export_artifact(
        workspace=_workspace(engine), engine=engine
    )
    try:
        doc = _artifact_doc(artifact)
    finally:
        artifact.cleanup()

    assert mutated["done"] is True
    assert doc["counts"]["conversations"] == 5
    assert len(doc["conversations"]) == 5
    assert "conv_mutated" not in {item["id"] for item in doc["conversations"]}
    # The insert is real, so the snapshot is what hid it.
    with Session(engine) as session:
        assert session.get(Conversation, "conv_mutated") is not None


def test_export_streams_bounded_batches_to_disk(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, export_batch_size=2)
    _seed_export_extras(engine)
    workspace = _workspace(engine)

    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        statements.append(statement)

    original_batches = export_module._iter_batches
    batch_sizes: list[int] = []

    def recording_iter_batches(session, model, sort_columns, batch_size):
        for batch in original_batches(session, model, sort_columns, batch_size):
            batch_sizes.append(len(batch))
            yield batch

    original_write = export_module._write
    write_sizes: list[int] = []

    def recording_write(handle, data):
        write_sizes.append(len(data))
        original_write(handle, data)

    monkeypatch.setattr(export_module, "_iter_batches", recording_iter_batches)
    monkeypatch.setattr(export_module, "_write", recording_write)

    statements.clear()
    artifact = export_module.build_export_artifact(
        workspace=workspace, engine=engine
    )
    try:
        assert batch_sizes, "the export never streamed a batch"
        assert max(batch_sizes) <= 2 == export_module.get_settings().export_batch_size
        selects = [stmt for stmt in statements if stmt.lstrip().upper().startswith("SELECT")]
        assert selects, "no SELECT statements captured"
        assert all("LIMIT" in stmt.upper() for stmt in selects)
        # Many small writes, not one giant dump.
        assert len(write_sizes) > len(export_module._SECTIONS)
        assert sum(write_sizes) == Path(artifact.path).stat().st_size
    finally:
        artifact.cleanup()


def test_export_removes_partial_artifact_on_failure(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    _seed_export_extras(engine)

    original = export_module._json_bytes
    calls = {"count": 0}

    def failing_json_bytes(value):
        calls["count"] += 1
        if calls["count"] > 5:
            raise RuntimeError("mid-write failure")
        return original(value)

    monkeypatch.setattr(export_module, "_json_bytes", failing_json_bytes)
    export_dir = tmp_path / "exports"

    with pytest.raises(RuntimeError, match="mid-write failure"):
        export_module.build_export_artifact(workspace=_workspace(engine), engine=engine)

    assert list(export_dir.glob("*.json")) == []


def test_interrupted_download_cleanup_then_retry(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    workspace = _workspace(engine)

    interrupted = export_module.build_export_artifact(workspace=workspace, engine=engine)
    assert Path(interrupted.path).exists()

    removed = export_module.cleanup_stale_exports(
        older_than_seconds=0, now=utcnow()
    )
    assert removed >= 1
    assert not Path(interrupted.path).exists()

    retried = export_module.build_export_artifact(workspace=workspace, engine=engine)
    try:
        assert Path(retried.path).exists()
        assert _artifact_doc(retried)["schema_version"] == "1.0"
    finally:
        retried.cleanup()


def test_export_refuses_when_free_space_is_low(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    monkeypatch.setattr(export_module, "_free_disk_bytes", lambda _path: 0)

    with pytest.raises(export_module.ExportUnavailableError):
        export_module.build_export_artifact(workspace=_workspace(engine), engine=engine)

    assert list((tmp_path / "exports").glob("*.json")) == []


def test_export_enforces_concurrency_limit(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, export_concurrency_limit=1)
    gate = export_module.EXPORT_GATE
    gate.acquire(1)
    try:
        with pytest.raises(export_module.ExportBusyError):
            export_module.build_export_artifact(
                workspace=_workspace(engine), engine=engine
            )
    finally:
        gate.release()
    assert gate.active == 0


def test_export_aborts_and_cleans_up_when_too_large(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, export_max_bytes=1_000)
    _seed_export_extras(engine)

    with pytest.raises(export_module.ExportTooLargeError):
        export_module.build_export_artifact(workspace=_workspace(engine), engine=engine)

    assert list((tmp_path / "exports").glob("*.json")) == []


def test_export_uses_caller_session_and_ends_transaction(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    workspace = _workspace(engine)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        # Force the session to open a transaction before the export runs.
        assert session.get(Workspace, DEMO_WORKSPACE_ID) is not None
        assert session.in_transaction()

        artifact = export_module.build_export_artifact(
            workspace=workspace, session=session
        )
        try:
            assert not session.in_transaction()
            assert _artifact_doc(artifact)["workspace_id"] == DEMO_WORKSPACE_ID
        finally:
            artifact.cleanup()


def test_export_redacts_secret_material(
    engine: Engine, monkeypatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    _seed_export_extras(engine)

    artifact = export_module.build_export_artifact(
        workspace=_workspace(engine), engine=engine
    )
    try:
        doc = _artifact_doc(artifact)
    finally:
        artifact.cleanup()

    tool = next(item for item in doc["tools"] if item["id"] == "tool_parity_secret")
    assert "auth_secret" not in tool
    assert tool["headers"]["Authorization"] == REDACTED
    assert tool["headers"]["X-Trace"] == "keep"
    assert tool["parameters"]["api_key"] == REDACTED
    assert tool["parameters"]["safe"] == "keep"
    assert tool["parameters"]["nested"]["password"] == REDACTED
    assert tool["parameters"]["nested"]["empty"] == ""

    integration = next(
        item for item in doc["integrations"] if item["id"] == "int_parity"
    )
    assert "credentials_encrypted" not in integration
    assert integration["config"]["password"] == REDACTED
    assert integration["config"]["channel"] == "#general"
    assert integration["config"]["nested"][0]["token"] == REDACTED
    assert integration["config"]["nested"][1]["token"] == ""

    for endpoint in doc["webhook_endpoints"]:
        assert "secret" not in endpoint
        assert "has_secret" in endpoint
    for number in doc["phone_numbers"]:
        assert "sip_secret" not in number
        assert "has_sip_secret" in number


def test_export_endpoint_streams_and_cleans_up(
    client, monkeypatch, tmp_path: Path
) -> None:
    """The route serves the streamed artifact and deletes it afterwards."""

    _settings, export_dir = _configure(monkeypatch, tmp_path)

    response = client.get("/api/v1/data/export")
    assert response.status_code == 200, response.text
    disposition = response.headers["content-disposition"]
    assert "attachment" in disposition
    assert "inni-data-export.json" in disposition
    assert response.headers["content-type"].startswith("application/json")

    body = response.json()
    assert body["schema_version"] == "1.0"
    assert body["workspace_id"] == DEMO_WORKSPACE_ID
    for section in ("agents", "conversations", "campaign_contacts", "webhook_endpoints"):
        assert body["counts"][section] == len(body[section])

    # The background task removed the served artifact once the response ended.
    assert list(export_dir.glob("oneone-export-*.json")) == []


def test_redact_semantics() -> None:
    redact = export_module._redact
    assert redact({"password": "x"}) == {"password": REDACTED}
    assert redact({"password": ""}) == {"password": ""}
    assert redact({"api_key": None}) == {"api_key": None}
    assert redact({"Authorization": "Bearer x"}) == {"Authorization": REDACTED}
    assert redact([{"token": "t"}, {"token": ""}]) == [
        {"token": REDACTED},
        {"token": ""},
    ]
    assert redact({"nested": {"private_key": "p"}}) == {
        "nested": {"private_key": REDACTED}
    }
    assert redact({"safe": "value", "count": 3}) == {"safe": "value", "count": 3}
