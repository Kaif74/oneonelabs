from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.api.routes import end_users
from app.models import EndUser

BASE = "/api/v1/end-users"


def _fixture(name: str = "Fictional caller") -> dict:
    return {
        "name": name,
        "email": "caller@example.invalid",
        "phone": "+14155550117",
        "tags": ["fixture"],
        "metadata": {"route": {"options": ["information", None], "verified": False}},
    }


def _stored(engine: Engine, name: str) -> list[EndUser]:
    with Session(engine) as session:
        return list(session.exec(select(EndUser).where(EndUser.name == name)))


def test_create_list_read_and_patch_round_trip_metadata(client: TestClient, engine: Engine):
    payload = _fixture()
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    initial = created.json()
    assert {key: initial[key] for key in payload} == payload
    assert "metadata_json" not in initial
    assert "workspace_id" not in initial
    record_path = f"{BASE}/{initial['id']}"

    listed = client.get(BASE, params={"q": payload["email"]})
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"items": [initial], "total": 1}
    read = client.get(record_path)
    assert read.status_code == 200, read.text
    assert read.json() == initial
    assert _stored(engine, payload["name"])[0].metadata_json == payload["metadata"]

    # An omitted field must preserve metadata. An explicit empty object clears it.
    renamed = client.patch(record_path, json={"name": "Fictional caller updated"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["metadata"] == payload["metadata"]
    edited = client.patch(record_path, json={"metadata": {}, "tags": ["updated"]})
    assert edited.status_code == 200, edited.text
    assert edited.json()["metadata"] == {}
    assert edited.json()["tags"] == ["updated"]
    assert edited.json()["created_at"] == initial["created_at"]
    assert client.get(record_path).json() == edited.json()
    rows = _stored(engine, "Fictional caller updated")
    assert len(rows) == 1
    assert rows[0].metadata_json == {}
    assert rows[0].tags == ["updated"]
    assert _stored(engine, payload["name"]) == []


def test_invalid_create_and_patch_do_not_write(client: TestClient, engine: Engine):
    payload = _fixture()
    invalid = client.post(BASE, json={**payload, "metadata": ["not a dictionary"]})
    assert invalid.status_code == 422, invalid.text
    assert _stored(engine, payload["name"]) == []

    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    record_path = f"{BASE}/{created.json()['id']}"
    invalid = client.patch(
        record_path, json={"name": "Must not persist", "metadata": "not a dictionary"}
    )
    assert invalid.status_code == 422, invalid.text
    assert _stored(engine, "Must not persist") == []
    assert client.get(record_path).json() == created.json()


def test_response_failure_rolls_back_create_and_patch(
    client: TestClient, engine: Engine, monkeypatch
):
    payload = _fixture()
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    record_path = f"{BASE}/{created.json()['id']}"
    attempts: list[str] = []

    def fail_response(user: EndUser):
        attempts.append(user.name)
        raise RuntimeError("Synthetic response conversion failure")

    with monkeypatch.context() as injected:
        injected.setattr(end_users, "_read", fail_response)
        failed_create = client.post(BASE, json=_fixture("Failed create fixture"))
        failed_patch = client.patch(
            record_path,
            json={"name": "Failed patch fixture", "metadata": {"changed": True}},
        )

    assert failed_create.status_code == 500, failed_create.text
    assert failed_patch.status_code == 500, failed_patch.text
    assert attempts == ["Failed create fixture", "Failed patch fixture"]
    assert _stored(engine, "Failed create fixture") == []
    assert _stored(engine, "Failed patch fixture") == []
    assert _stored(engine, payload["name"])[0].metadata_json == payload["metadata"]
    assert client.get(record_path).json() == created.json()


def test_second_workspace_has_independent_records(
    client: TestClient, anonymous_client: TestClient
):
    payload = _fixture()
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    own = created.json()
    own_path = f"{BASE}/{own['id']}"
    register = anonymous_client.post(
        "/api/v1/auth/register",
        json={
            "email": "other-owner@example.invalid",
            "password": "Disposable-Owner-123",
            "name": "Other test owner",
            "workspace_name": "Other test workspace",
        },
    )
    assert register.status_code == 201, register.text

    empty = anonymous_client.get(BASE)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"items": [], "total": 0}
    assert anonymous_client.get(own_path).status_code == 404
    assert anonymous_client.patch(own_path, json={"name": "Unexpected edit"}).status_code == 404
    other = anonymous_client.post(BASE, json=payload)
    assert other.status_code == 201, other.text
    assert other.json()["metadata"] == payload["metadata"]
    assert other.json()["id"] != own["id"]
    assert client.get(f"{BASE}/{other.json()['id']}").status_code == 404
    assert client.get(own_path).json() == own
    assert anonymous_client.get(BASE).json() == {"items": [other.json()], "total": 1}
