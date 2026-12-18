"""Regression coverage for old unversioned source-dev SQLite databases."""

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import sqlite_local_upgrade as upgrade
from app.core.config import get_settings
from app.core.db import get_engine
from app.main import create_app

BASE = "/api/v1"
HEADERS = {"X-Requested-With": "XMLHttpRequest"}
PASSWORD = "Synthetic-Local-Upgrade!2026"
EMAIL = "sqlite-upgrade-owner@example.invalid"
VIEWER = "sqlite-upgrade-viewer@example.invalid"
OUTSIDER = "sqlite-upgrade-outsider@example.invalid"
GRAPH = {
    "nodes": [
        {"id": "start", "kind": "trigger", "title": "Start", "x": 80, "y": 60},
        {"id": "end", "kind": "end", "title": "End", "x": 350, "y": 60},
    ],
    "edges": [{"id": "start-end", "from": "start", "to": "end"}],
}
EXPECTED_ADDITION = ["agent_workflows.revision"]


def _change_database(monkeypatch, path):
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    get_engine.cache_clear()
    get_settings.cache_clear()
    monkeypatch.setenv("ONEONE_DATABASE_URL", f"sqlite:///{path}")
    monkeypatch.setenv("ONEONE_AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("ONEONE_EMBEDDING_WARMUP", "false")


def _actor(client, email):
    response = client.post(f"{BASE}/auth/register", json={
        "email": email, "password": PASSWORD, "name": "Fictional user",
        "workspace_name": "Fictional workspace",
    })
    assert response.status_code == 201, response.text
    return response.json()


def _login(client, email):
    response = client.post(f"{BASE}/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text


def _column_names(path):
    with closing(sqlite3.connect(path)) as database:
        return {row[1] for row in database.execute("PRAGMA table_info(agent_workflows)")}


def _snapshot(path):
    with closing(sqlite3.connect(path)) as database:
        schema = database.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema "
            "WHERE name != 'agent_workflows' ORDER BY name"
        ).fetchall()
        rows = {
            table: database.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in ("users", "workspaces", "agents")
        }
        rows["agent_workflows"] = database.execute(
            "SELECT id,workspace_id,agent_id,nodes,edges,updated_by,updated_at "
            "FROM agent_workflows ORDER BY id"
        ).fetchall()
        indexes = database.execute("PRAGMA index_list(agent_workflows)").fetchall()
        foreign_keys = database.execute("PRAGMA foreign_key_list(agent_workflows)").fetchall()
    return schema, rows, indexes, foreign_keys


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    path = tmp_path / "legacy.db"
    _change_database(monkeypatch, path)
    with TestClient(create_app(), headers=HEADERS) as owner:
        workspace_id = _actor(owner, EMAIL)["workspace"]["id"]
        with TestClient(create_app(), headers=HEADERS) as viewer:
            _actor(viewer, VIEWER)
            _actor(viewer, OUTSIDER)
        member = owner.post(f"{BASE}/auth/members", json={"email": VIEWER, "role": "viewer"})
        assert member.status_code == 201, member.text
        agent = owner.post(f"{BASE}/agents", json={"name": "Saved graph"})
        assert agent.status_code == 201, agent.text
        route = f"{BASE}/agents/{agent.json()['id']}/workflow"
        stored = owner.put(route, json=GRAPH)
        assert stored.status_code == 200, stored.text
    assert "revision" in _column_names(path)
    get_engine().dispose()
    get_engine.cache_clear()
    with closing(sqlite3.connect(path)) as database:
        # Reconstruct the exact pre-revision source-dev table, retaining real saved rows.
        database.execute("ALTER TABLE agent_workflows DROP COLUMN revision")
        database.commit()
    yield path, route, workspace_id, stored.json()
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    get_engine.cache_clear()
    get_settings.cache_clear()


def test_upgrades_only_copy_and_existing_workflow_is_editable(legacy, monkeypatch, tmp_path):
    source, route, workspace_id, saved = legacy
    original = source.read_bytes()
    baseline = _snapshot(source)
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="needs a copy upgrade"):
        with TestClient(create_app()):
            pytest.fail("old source started without an actionable schema error")
    assert source.read_bytes() == original

    destination = tmp_path / "upgraded.db"
    assert upgrade.preview(source) == EXPECTED_ADDITION
    assert upgrade.upgrade_copy(source, destination) == EXPECTED_ADDITION
    assert source.read_bytes() == original
    assert _snapshot(destination) == baseline
    assert upgrade.preview(destination) == []

    _change_database(monkeypatch, destination)
    with TestClient(create_app(), headers=HEADERS) as owner:
        _login(owner, EMAIL)
        current = owner.get(route)
        assert current.status_code == 200, current.text
        assert current.json() == {**saved, "revision": 1}
        with TestClient(create_app(), headers=HEADERS) as viewer:
            _login(viewer, VIEWER)
            switched = viewer.post(f"{BASE}/auth/workspace", json={"workspace_id": workspace_id})
            assert switched.status_code == 200, switched.text
            assert viewer.put(route, json={**GRAPH, "expected_revision": 1}).status_code == 403
            _login(viewer, OUTSIDER)
            assert viewer.get(route).status_code == 404
            assert viewer.put(route, json={**GRAPH, "expected_revision": 1}).status_code == 404
        changed = owner.put(route, json={
            **GRAPH,
            "expected_revision": 1,
            "nodes": [GRAPH["nodes"][0], {**GRAPH["nodes"][1], "title": "Edited end"}],
        })
        assert changed.status_code == 200, changed.text
        assert changed.json()["revision"] == 2
        assert owner.put(route, json={**GRAPH, "expected_revision": 1}).status_code == 409
    with TestClient(create_app(), headers=HEADERS) as owner:
        _login(owner, EMAIL)
        assert owner.get(route).json()["nodes"][1]["title"] == "Edited end"
    second = tmp_path / "second.db"
    assert upgrade.upgrade_copy(destination, second) == []
    assert _snapshot(second) == _snapshot(destination)
    assert source.read_bytes() == original


def test_unknown_schema_is_refused_without_publishing(legacy, tmp_path):
    source, *_ = legacy
    wrong_type = tmp_path / "wrong-type.db"
    wrong_type.write_bytes(source.read_bytes())
    with closing(sqlite3.connect(wrong_type)) as database:
        database.execute(
            "ALTER TABLE agent_workflows ADD COLUMN revision TEXT NOT NULL DEFAULT '1'"
        )
        database.commit()
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="column type"):
        upgrade.preview(wrong_type)

    with closing(sqlite3.connect(source)) as database:
        database.execute("ALTER TABLE agent_workflows RENAME COLUMN updated_at TO unknown_date")
        database.commit()
    original = source.read_bytes()
    destination = tmp_path / "unknown.db"
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="Unrecognized"):
        upgrade.preview(source)
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="Unrecognized"):
        upgrade.upgrade_copy(source, destination)
    assert not destination.exists()
    assert source.read_bytes() == original


def test_tracked_database_is_not_adopted_or_changed(legacy, tmp_path):
    source, *_ = legacy
    with closing(sqlite3.connect(source)) as database:
        database.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        database.execute("INSERT INTO alembic_version VALUES ('f2d5b7e9a1c3')")
        database.commit()
    original = source.read_bytes()
    upgrade.check_source_sqlite_startup(get_engine())
    assert check_history(source) == ["f2d5b7e9a1c3"]
    assert "revision" not in _column_names(source)
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="normal migrations"):
        upgrade.upgrade_copy(source, tmp_path / "tracked.db")
    assert not (tmp_path / "tracked.db").exists()
    assert source.read_bytes() == original


def check_history(path):
    with closing(sqlite3.connect(path)) as database:
        return [row[0] for row in database.execute("SELECT version_num FROM alembic_version")]


def test_failed_copy_verification_rolls_back_and_does_not_publish(legacy, monkeypatch, tmp_path):
    source, *_ = legacy
    original = source.read_bytes()
    verification = upgrade._row_counts
    calls = 0

    def fail_second_count(connection, planned):
        nonlocal calls
        calls += 1
        return verification(connection, planned) if calls == 1 else {"agent_workflows": -1}

    monkeypatch.setattr(upgrade, "_row_counts", fail_second_count)
    temporary = tmp_path / "fixture-copy.db"
    temporary.write_bytes(original)
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="Copy verification failed"):
        upgrade._upgrade_temp_copy(temporary)
    assert "revision" not in _column_names(temporary)
    destination = tmp_path / "failed.db"
    calls = 0
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="Copy verification failed"):
        upgrade.upgrade_copy(source, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".oneone-sqlite-upgrade-*"))
    assert source.read_bytes() == original

    existing = tmp_path / "already-there.db"
    existing.write_bytes(b"keep this file")
    with pytest.raises(upgrade.LocalSQLiteUpgradeError, match="Output already exists"):
        upgrade.upgrade_copy(source, existing)
    assert existing.read_bytes() == b"keep this file"
