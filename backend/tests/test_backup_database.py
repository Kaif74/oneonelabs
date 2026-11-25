"""Tests for PostgreSQL capture/restore primitives and post-restore quarantine."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from app.backup import database
from app.backup.errors import (
    BackupError,
    CompatibilityError,
    DatabaseToolError,
    RestoreError,
)
from app.backup.quarantine import quarantine_restored_database

URL = "postgresql+psycopg://oneone:local-secret@127.0.0.1:55432/oneone_test"
PASSWORD = "local-secret"


def test_parse_postgres_url_decodes_password_and_query() -> None:
    info = database.parse_postgres_url(
        "postgresql+psycopg://user:p%40ss%3Aword@db.example.com:6543/oneone?sslmode=require"
    )
    assert info.username == "user"
    assert info.password == "p@ss:word"
    assert info.database == "oneone"
    assert info.port == 6543
    assert info.sslmode == "require"
    assert PASSWORD not in repr(info)
    assert "p@ss:word" not in repr(info)


def test_plain_postgresql_scheme_is_normalized_to_psycopg() -> None:
    assert database.normalize_database_url(
        "postgresql://oneone:secret@db:5432/oneone"
    ).startswith("postgresql+psycopg://")
    assert database.normalize_database_url("sqlite:///./oneone.db") == "sqlite:///./oneone.db"
    info = database.parse_postgres_url("postgresql://oneone:secret@db:5432/oneone")
    assert info.database == "oneone"
    assert info.username == "oneone"


def test_parse_postgres_url_rejects_non_postgres() -> None:
    with pytest.raises(CompatibilityError):
        database.parse_postgres_url("sqlite:///./oneone.db")
    with pytest.raises(CompatibilityError):
        database.parse_postgres_url("postgresql+psycopg://")


def test_redact_hides_credentials() -> None:
    assert PASSWORD not in database.redact(
        "connection failed for postgresql://oneone:local-secret@db:5432/oneone"
    )


def test_pgpass_escaping() -> None:
    info = database.parse_postgres_url(
        "postgresql+psycopg://u%5Cser:p%3Aass%5Cword@db:5432/oneone"
    )
    entry = database._pgpass_entry(info)
    assert entry is not None
    assert entry.endswith("\n")
    assert "p\\:ass\\\\word" in entry


def test_major_version_parser() -> None:
    assert database._major("pg_dump (PostgreSQL) 17.2") == 17
    assert database._major("pg_dump (PostgreSQL) 16.14 (Debian)") == 16
    with pytest.raises(DatabaseToolError):
        database._major("not a version")


def test_connection_args_never_include_password() -> None:
    info = database.parse_postgres_url(URL)
    args = database._connection_args(info)
    joined = " ".join(args)
    assert PASSWORD not in joined
    assert "://" not in joined
    assert "--dbname=oneone_test" in args


def _fake_completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def test_dump_database_uses_pgpass_and_excludes_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        database,
        "server_info",
        lambda _url: database.ServerInfo("16.14", 160_014, "oneone_test", "oneone", "UTF8"),
    )
    monkeypatch.setattr(database, "_version_line", lambda _binary: "pg_dump (PostgreSQL) 16.15")
    captured: dict[str, object] = {}

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        captured["args"] = args
        captured["env"] = kwargs.get("env", {})
        file_arg = next(arg for arg in args if str(arg).startswith("--file="))
        Path(str(file_arg).split("=", 1)[1]).write_bytes(b"PGDMPcustom")
        return _fake_completed()

    monkeypatch.setattr(database.subprocess, "run", fake_run)
    destination = tmp_path / "dump"
    info = database.dump_database(URL, destination, pg_dump="pg_dump")
    assert info.size_bytes == len(b"PGDMPcustom")
    args_text = " ".join(str(arg) for arg in captured["args"])
    assert PASSWORD not in args_text
    assert "://" not in args_text
    assert captured["env"].get("PGPASSFILE")
    assert destination.read_bytes() == b"PGDMPcustom"


def test_dump_database_reports_compatibility_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        database,
        "server_info",
        lambda _url: database.ServerInfo("16.14", 160_014, "oneone_test", "oneone", "UTF8"),
    )
    monkeypatch.setattr(database, "_version_line", lambda _binary: "pg_dump (PostgreSQL) 15.8")
    with pytest.raises(CompatibilityError):
        database.dump_database(URL, tmp_path / "dump", pg_dump="pg_dump")


def test_dump_database_cleans_up_and_redacts_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        database,
        "server_info",
        lambda _url: database.ServerInfo("16.14", 160_014, "oneone_test", "oneone", "UTF8"),
    )
    monkeypatch.setattr(database, "_version_line", lambda _binary: "pg_dump (PostgreSQL) 16.15")

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        return _fake_completed(1, stderr=f"password {PASSWORD} rejected")

    monkeypatch.setattr(database.subprocess, "run", fake_run)
    destination = tmp_path / "dump"
    with pytest.raises(DatabaseToolError) as error:
        database.dump_database(URL, destination, pg_dump="pg_dump")
    assert PASSWORD not in str(error.value)
    assert not destination.exists()
    assert not list(tmp_path.glob(".*.oneone-part"))


def test_list_dump_validates_magic_and_reports_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "dump"
    dump.write_bytes(b"PGDMP" + b"x" * 100)
    monkeypatch.setattr(database, "_version_line", lambda _binary: "pg_restore (PostgreSQL) 16.15")
    monkeypatch.setattr(
        database.subprocess,
        "run",
        lambda *a, **k: _fake_completed(0, stdout="; header\n1; 0 1 TABLE public users\n"),
    )
    result = database.list_dump(dump, pg_restore="pg_restore")
    assert result["entries"] == 2
    bad = tmp_path / "bad"
    bad.write_bytes(b"nope")
    with pytest.raises(DatabaseToolError):
        database.list_dump(bad)


def test_restore_database_requires_empty_target_and_reruns_no_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "dump"
    dump.write_bytes(b"PGDMP" + b"x" * 100)
    monkeypatch.setattr(database, "list_dump", lambda *a, **k: {"entries": 1})
    monkeypatch.setattr(database, "ensure_fresh_target", lambda _url: None)
    monkeypatch.setattr(database, "migration_revision", lambda _url: "d2f8b0c4e6a3")
    monkeypatch.setattr(
        database,
        "server_info",
        lambda _url: database.ServerInfo("16.14", 160_014, "oneone_test", "oneone", "UTF8"),
    )
    monkeypatch.setattr(
        database, "_version_line", lambda _binary: "pg_restore (PostgreSQL) 16.15"
    )
    captured: dict[str, object] = {}

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        captured["args"] = args
        return _fake_completed(0)

    monkeypatch.setattr(database.subprocess, "run", fake_run)
    info = database.restore_database(
        URL, dump, expected_revision="d2f8b0c4e6a3", pg_restore="pg_restore"
    )
    assert info.revision == "d2f8b0c4e6a3"
    args_text = " ".join(str(arg) for arg in captured["args"])
    assert PASSWORD not in args_text
    assert "--single-transaction" in args_text
    assert "--exit-on-error" in args_text


def test_restore_database_revision_mismatch_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "dump"
    dump.write_bytes(b"PGDMP" + b"x" * 100)
    monkeypatch.setattr(database, "list_dump", lambda *a, **k: {"entries": 1})
    monkeypatch.setattr(database, "ensure_fresh_target", lambda _url: None)
    monkeypatch.setattr(database, "migration_revision", lambda _url: "c1e7a9b3d5f2")
    monkeypatch.setattr(
        database,
        "server_info",
        lambda _url: database.ServerInfo("16.14", 160_014, "oneone_test", "oneone", "UTF8"),
    )
    monkeypatch.setattr(
        database, "_version_line", lambda _binary: "pg_restore (PostgreSQL) 16.15"
    )
    monkeypatch.setattr(database.subprocess, "run", lambda *a, **k: _fake_completed(0))
    with pytest.raises(RestoreError) as error:
        database.restore_database(
            URL, dump, expected_revision="d2f8b0c4e6a3", pg_restore="pg_restore"
        )
    assert "c1e7a9b3d5f2" in str(error.value)


def test_grant_runtime_role_rejects_unsafe_identifier() -> None:
    with pytest.raises(BackupError):
        database.grant_runtime_role(URL, "oneone_app; DROP TABLE users")


def _sqlite_url(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'quarantine.db').as_posix()}"


def _seed_quarantine_fixture(url: str) -> None:
    engine = create_engine(url)
    statements = [
        "CREATE TABLE runtime_sessions (id TEXT PRIMARY KEY, status TEXT, ended_at TEXT, "
        "conversation_id TEXT, updated_at TEXT, voice_worker_id TEXT, voice_lease_until TEXT)",
        "CREATE TABLE knowledge_jobs (id TEXT PRIMARY KEY, status TEXT, error TEXT, "
        "claim_token TEXT, locked_by TEXT, lease_expires_at TEXT, dispatched_at TEXT, "
        "finished_at TEXT, updated_at TEXT)",
        "CREATE TABLE knowledge_index_jobs (id TEXT PRIMARY KEY, status TEXT, error TEXT, "
        "claim_token TEXT, locked_by TEXT, lease_expires_at TEXT, dispatched_at TEXT, "
        "finished_at TEXT, updated_at TEXT)",
        "CREATE TABLE knowledge_index_versions (id TEXT PRIMARY KEY, status TEXT, "
        "failure_reason TEXT, failed_at TEXT, updated_at TEXT)",
        "CREATE TABLE knowledge_index_documents (id TEXT PRIMARY KEY, version_id TEXT)",
        "CREATE TABLE knowledge_index_chunks (id TEXT PRIMARY KEY, version_id TEXT)",
        "CREATE TABLE knowledge_indexes (workspace_id TEXT PRIMARY KEY, "
        "building_job_id TEXT, updated_at TEXT)",
        "CREATE TABLE calls (id TEXT PRIMARY KEY, status TEXT, ended_at TEXT, outcome TEXT)",
        "CREATE TABLE outbound_campaigns (id TEXT PRIMARY KEY, status TEXT, pause_reason TEXT, "
        "paused_at TEXT, updated_at TEXT)",
        "CREATE TABLE campaign_contacts (id INTEGER PRIMARY KEY, status TEXT, "
        "last_call_id TEXT, updated_at TEXT)",
        "CREATE TABLE campaign_dispatch_jobs (id TEXT PRIMARY KEY, status TEXT, "
        "pause_reason TEXT, last_error TEXT, claim_token TEXT, claimed_by TEXT, "
        "lease_expires_at TEXT, dispatched_at TEXT, updated_at TEXT)",
        "CREATE TABLE campaign_attempts (id INTEGER PRIMARY KEY, status TEXT, error TEXT, "
        "contact_id INTEGER, updated_at TEXT)",
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, outcome TEXT, updated_at TEXT)",
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
        connection.execute(
            text(
                "INSERT INTO runtime_sessions VALUES "
                "('rs_1','active',NULL,'conv_1',NULL,'voice-worker-a',NULL),"
                "('rs_2','ended','2026-01-01T00:00:00Z','conv_2',NULL,NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_jobs VALUES "
                "('job_1','queued','','tok','w',NULL,NULL,NULL,NULL),"
                "('job_2','running','','tok','w','2026-01-01T00:00:00Z',NULL,NULL,NULL),"
                "('job_3','completed','',NULL,NULL,NULL,NULL,NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_index_jobs VALUES "
                "('kij_1','queued','','tok','w',NULL,NULL,NULL,NULL),"
                "('kij_2','running','','tok','w','2026-01-01T00:00:00Z',NULL,NULL,NULL),"
                "('kij_3','completed','',NULL,NULL,NULL,NULL,NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_index_versions VALUES "
                "('kiv_building','building','','',NULL),"
                "('kiv_ready','ready','',NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_index_documents VALUES "
                "('kid_build','kiv_building'),('kid_ready','kiv_ready')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_index_chunks VALUES "
                "('kic_build','kiv_building'),('kic_ready','kiv_ready')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_indexes VALUES "
                "('ws_1','kij_1',NULL),('ws_2',NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO calls VALUES "
                "('call_1','in_progress',NULL,'Dialing'),"
                "('call_2','completed',NULL,'Completed')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO outbound_campaigns VALUES "
                "('camp_1','running',NULL,NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO campaign_contacts VALUES "
                "(1,'dialed','call_1',NULL),(2,'pending',NULL,NULL),"
                "(3,'completed','call_2',NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO campaign_dispatch_jobs VALUES "
                "('cdj_queued','queued','','','tok','worker',NULL,NULL,NULL),"
                "('cdj_dialing','dialing','','','tok','worker',NULL,NULL,NULL),"
                "('cdj_accepted','accepted','','','tok','worker',NULL,NULL,NULL),"
                "('cdj_terminal','terminal','','',NULL,NULL,NULL,NULL,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO campaign_attempts VALUES "
                "(1,'dialing','',1,NULL),(2,'claimed','',2,NULL),"
                "(3,'terminal','',3,NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO conversations VALUES "
                "('conv_1','In progress',NULL),('conv_2','Completed',NULL)"
            )
        )
    engine.dispose()


def test_quarantine_marks_captured_in_flight_work(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path)
    _seed_quarantine_fixture(url)
    counts = quarantine_restored_database(url)
    assert counts["runtime_sessions"] == 1
    assert counts["knowledge_jobs"] == 2
    assert counts["knowledge_index_jobs"] == 2
    assert counts["knowledge_index_versions"] == 1
    assert counts["knowledge_indexes"] == 1
    assert counts["calls"] == 1
    assert counts["outbound_campaigns"] == 1
    assert counts["campaign_contacts"] == 3
    assert counts["campaign_dispatch_jobs"] == 3
    assert counts["campaign_attempts"] == 2
    assert counts["conversations"] == 1

    engine = create_engine(url)
    with engine.connect() as connection:
        sessions = connection.execute(
            text("SELECT id, status, ended_at, voice_worker_id FROM runtime_sessions ORDER BY id")
        ).all()
        assert sessions[0][1] == "ended" and sessions[0][2] is not None
        assert sessions[0][3] is None
        jobs = connection.execute(
            text("SELECT status, error, claim_token FROM knowledge_jobs ORDER BY id")
        ).all()
        assert [row[0] for row in jobs] == ["failed", "failed", "completed"]
        assert jobs[0][2] is None
        assert "Interrupted by backup restore" in jobs[0][1]

        index_jobs = connection.execute(
            text(
                "SELECT id, status, claim_token, lease_expires_at, dispatched_at "
                "FROM knowledge_index_jobs ORDER BY id"
            )
        ).all()
        # Interrupted index builds fail and lose their lease so recovery cannot
        # resume them; a terminal build is left untouched.
        assert [(row[0], row[1]) for row in index_jobs] == [
            ("kij_1", "failed"),
            ("kij_2", "failed"),
            ("kij_3", "completed"),
        ]
        assert all(row[2] is None and row[3] is None and row[4] is None for row in index_jobs[:2])

        versions = connection.execute(
            text("SELECT id, status FROM knowledge_index_versions ORDER BY id")
        ).all()
        assert versions == [("kiv_building", "failed"), ("kiv_ready", "ready")]
        # A half-built version loses its copied rows; the ready version keeps them.
        assert connection.execute(
            text("SELECT count(*) FROM knowledge_index_documents WHERE version_id = 'kiv_building'")
        ).scalar() == 0
        assert connection.execute(
            text("SELECT count(*) FROM knowledge_index_chunks WHERE version_id = 'kiv_building'")
        ).scalar() == 0
        assert connection.execute(
            text("SELECT count(*) FROM knowledge_index_documents WHERE version_id = 'kiv_ready'")
        ).scalar() == 1
        assert connection.execute(
            text("SELECT count(*) FROM knowledge_index_chunks WHERE version_id = 'kiv_ready'")
        ).scalar() == 1
        assert connection.execute(
            text("SELECT building_job_id FROM knowledge_indexes WHERE workspace_id = 'ws_1'")
        ).scalar() is None

        calls = connection.execute(text("SELECT status, outcome FROM calls ORDER BY id")).all()
        assert calls[0] == ("interrupted", "Interrupted by restore")
        assert calls[1] == ("completed", "Completed")
        contacts = connection.execute(
            text("SELECT status FROM campaign_contacts ORDER BY id")
        ).all()
        # Contacts attached to an uncertain restored attempt become ambiguous;
        # the interrupted-call mapping also runs, but ambiguity wins because it
        # is applied last. A terminal contact is untouched.
        assert [row[0] for row in contacts] == ["ambiguous", "ambiguous", "completed"]
        jobs = connection.execute(
            text(
                "SELECT id, status, pause_reason, claim_token, lease_expires_at "
                "FROM campaign_dispatch_jobs ORDER BY id"
            )
        ).all()
        assert jobs == [
            ("cdj_accepted", "blocked", "restore_review", None, None),
            ("cdj_dialing", "blocked", "restore_review", None, None),
            ("cdj_queued", "blocked", "restore_review", None, None),
            ("cdj_terminal", "terminal", "", None, None),
        ]
        attempts = connection.execute(
            text("SELECT id, status, error FROM campaign_attempts ORDER BY id")
        ).all()
        assert [row[:2] for row in attempts] == [
            (1, "ambiguous"),
            (2, "ambiguous"),
            (3, "terminal"),
        ]
        assert "Interrupted by backup restore" in attempts[0][2]
        assert connection.execute(
            text(
                "SELECT status, pause_reason FROM outbound_campaigns WHERE id = 'camp_1'"
            )
        ).one() == ("paused", "restore")
        assert connection.execute(
            text("SELECT outcome FROM conversations WHERE id = 'conv_1'")
        ).scalar() == "Interrupted by restore"
    engine.dispose()

    second = quarantine_restored_database(url)
    assert second["runtime_sessions"] == 0
    assert second["calls"] == 0
    assert second["knowledge_jobs"] == 0
    assert second["knowledge_index_jobs"] == 0
    assert second["knowledge_index_versions"] == 0
    assert second["knowledge_indexes"] == 0
    assert second["campaign_dispatch_jobs"] == 0
    assert second["campaign_attempts"] == 0
    assert second["campaign_contacts"] == 0
    assert second["outbound_campaigns"] == 0


def test_quarantine_skips_missing_tables(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
    engine.dispose()
    counts = quarantine_restored_database(url)
    assert counts == {
        "runtime_sessions": 0,
        "knowledge_jobs": 0,
        "knowledge_index_jobs": 0,
        "knowledge_index_versions": 0,
        "knowledge_indexes": 0,
        "calls": 0,
        "campaign_dispatch_jobs": 0,
        "recording_jobs": 0,
        "campaign_attempts": 0,
        "campaign_contacts": 0,
        "outbound_campaigns": 0,
        "conversations": 0,
        "webhook_delivery_jobs": 0,
        "webhook_delivery_attempts": 0,
        "installation_setup_codes": 0,
    }


def test_quarantine_invalidates_outstanding_setup_codes_but_keeps_binding(
    tmp_path: Path,
) -> None:
    url = _sqlite_url(tmp_path)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
        connection.execute(
            text(
                "CREATE TABLE installation_setup_codes (id TEXT PRIMARY KEY, "
                "user_id TEXT, code_hash TEXT, expires_at TEXT, consumed_at TEXT, "
                "created_at TEXT)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE installation_administrator (id TEXT PRIMARY KEY, "
                "user_id TEXT, setup_code_id TEXT, claimed_at TEXT, created_at TEXT, "
                "updated_at TEXT)"
            )
        )
        connection.execute(text("INSERT INTO users VALUES ('usr_admin')"))
        connection.execute(
            text(
                "INSERT INTO installation_setup_codes VALUES "
                "('setup_pending','usr_admin','hash_pending','2026-12-01T00:00:00Z',"
                "NULL,'2026-11-01T00:00:00Z'),"
                "('setup_used','usr_admin','hash_used','2026-12-01T00:00:00Z',"
                "'2026-11-01T01:00:00Z','2026-11-01T00:00:00Z')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO installation_administrator VALUES "
                "('installation','usr_admin','setup_used','2026-11-01T01:00:00Z',"
                "'2026-11-01T01:00:00Z','2026-11-01T01:00:00Z')"
            )
        )
    engine.dispose()

    counts = quarantine_restored_database(url)
    assert counts["installation_setup_codes"] == 1

    engine = create_engine(url)
    with engine.begin() as connection:
        remaining = connection.execute(
            text("SELECT id FROM installation_setup_codes")
        ).scalars().all()
        administrator = connection.execute(
            text("SELECT user_id FROM installation_administrator")
        ).scalar()
    engine.dispose()
    assert remaining == ["setup_used"]
    assert administrator == "usr_admin"


def test_subprocess_import_is_used_for_clients() -> None:
    assert subprocess is database.subprocess
    assert callable(database._pg_binary)
