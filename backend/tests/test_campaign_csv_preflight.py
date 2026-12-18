"""API-level safety and compatibility checks for the read-only CSV preflight."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from starlette.formparsers import MultiPartParser

from app.api.campaign_csv_limit import MAX_PREVIEW_REQUEST_BYTES
from app.auth import SESSION_COOKIE
from app.core.db import TenantSession
from app.models import (
    AutomationEvent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    DoNotCallEntry,
    OutboundCampaign,
)
from tests.conftest import ACME_WORKSPACE_ID
from tests.test_developer_api import bearer, create_key

CAMPAIGN = "/api/v1/campaigns/camp_01"
PREVIEW = f"{CAMPAIGN}/contacts/import/preview"
MAPPING = json.dumps({"phone": "phone", "name": "name"})
STATE_MODELS = (
    AutomationEvent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    DoNotCallEntry,
    OutboundCampaign,
)


def _preview(
    client: TestClient,
    raw: bytes = b"phone,name\n4155550197,synthetic-name\n",
    *,
    mapping: str = MAPPING,
    headers: dict[str, str] | None = None,
):
    return client.post(
        PREVIEW,
        data={"mapping": mapping},
        files={"file": ("synthetic-private-filename.csv", raw, "text/csv")},
        headers=headers,
    )


def _state(engine) -> dict:
    with Session(engine) as session:
        return {
            model.__name__: {
                str(row.id): row.model_dump(mode="json") for row in session.exec(select(model))
            }
            for model in STATE_MODELS
        }


def test_preview_checks_contacts_and_consent_without_writes_or_echo(
    client: TestClient,
    engine,
    monkeypatch,
) -> None:
    assert (
        client.post(
            f"{CAMPAIGN}/contacts",
            json={"contacts": [{"phone": "4155550192", "name": "Synthetic existing"}]},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/campaigns/dnc",
            json={"phone": "+1 (415) 555-0193", "reason": "Synthetic opted out"},
        ).status_code
        == 201
    )
    assert (
        client.post("/api/v1/campaigns/dnc", json={"phone": "415.555.0193"}).status_code
        == 409
    )
    assert (
        client.patch(
            CAMPAIGN,
            json={"consent_confirmed": True, "consent_source": "Synthetic consent"},
        ).status_code
        == 200
    )
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(DoNotCallEntry(phone="4155550194", reason="Other workspace"))
        session.commit()

    def must_not_execute(*_args, **_kwargs):
        pytest.fail("CSV preview must not wake dispatch or call a carrier")

    monkeypatch.setattr("app.campaign_dispatch._publish", must_not_execute)
    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", must_not_execute)
    raw = (
        b"\xef\xbb\xbfphone,name\n"
        b"4155550192,synthetic-existing\n"
        b"+1 (415) 555-0193,synthetic-DNC\n"
        b"415-555-0194,synthetic-allowed\n"
        b"(415) 555-0194,synthetic-duplicate\n"
        b"4155550195,synthetic-malformed,extra\n"
        b"123,synthetic-invalid\n"
    )
    before = _state(engine)
    response = _preview(client, raw)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "rows": 6,
        "invalid_rows": 2,
        "duplicates_in_file": 1,
        "duplicates_existing": 1,
        "dnc": 1,
        "consent_blocked": 0,
        "passes_contact_checks": 1,
        "campaign_consent": "confirmed",
        "legacy_import_matches_mapping": True,
        "sample_issues": [
            {"record": 2, "code": "duplicate_existing"},
            {"record": 3, "code": "dnc"},
            {"record": 5, "code": "duplicate_in_file"},
            {"record": 6, "code": "malformed_row"},
            {"record": 7, "code": "invalid_phone"},
        ],
        "omitted_issues": 0,
    }
    assert "synthetic-" not in response.text and "415555019" not in response.text
    assert _state(engine) == before

    assert client.patch(CAMPAIGN, json={"consent_confirmed": False}).status_code == 200
    withdrawn = _state(engine)
    response = _preview(client, raw)
    assert response.status_code == 200, response.text
    assert response.json()["campaign_consent"] == "consent_withdrawn"
    assert response.json()["consent_blocked"] == 1
    assert response.json()["passes_contact_checks"] == 0
    assert {"record": 4, "code": "consent_blocked"} in response.json()["sample_issues"]
    assert _state(engine) == withdrawn


def test_custom_mapping_is_not_advertised_as_import_compatible(client: TestClient) -> None:
    response = _preview(
        client,
        b"Display Name,Contact Mobile,Ignore\n"
        b'"Synthetic\nname",4155550197,internal-marker\n'
        b"Another,1e10,internal-marker\n",
        mapping=json.dumps({"phone": "Contact Mobile", "name": "Display Name"}),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["rows"] == 2
    assert not data["legacy_import_matches_mapping"]
    assert data["invalid_rows"] == 1
    assert {"record": 3, "code": "invalid_phone"} in data["sample_issues"]
    assert "internal-marker" not in response.text and "4155550197" not in response.text


@pytest.mark.parametrize(
    ("raw", "mapping", "expected"),
    [
        (b"phone,name\nbad,\xffprivate\n", MAPPING, 422),
        (b'phone,name\n4155550197,"private', MAPPING, 422),
        (b"phone,name\n", MAPPING, 422),
        (b"phone,name\n4155550197,private\n", '{"phone":"private-secret"}', 422),
        (b"phone, PHONE\n4155550197,private\n", '{"phone":"phone"}', 422),
        (b"phone,name\n4155550197,private\n", '{"phone":"phone","name":"phone"}', 422),
        (b"phone,name\n4155550197,private\n", '{"phone":"phone","secret":"private"}', 422),
        (b"phone,name\n4155550197,private\n", '{"phone":"' + "x" * 1024 + '"}', 422),
        (b"phone,name\n" + b"4155550197,private\n" * 5_001, MAPPING, 422),
        (b"phone,name\n" + b"x" * 2_000_000, MAPPING, 413),
    ],
    ids=[
        "invalid-utf8",
        "unterminated-quote",
        "no-contacts",
        "missing-column",
        "ambiguous-column",
        "same-column",
        "unknown-mapping-field",
        "oversized-mapping",
        "too-many-rows",
        "oversized-file",
    ],
)
def test_preview_rejects_bad_inputs_without_echo(
    client: TestClient,
    raw: bytes,
    mapping: str,
    expected: int,
) -> None:
    response = _preview(client, raw, mapping=mapping)
    assert response.status_code == expected, response.text
    assert response.headers["cache-control"] == "no-store"
    assert all(value not in response.text for value in ("private", "synthetic-", "4155550197"))


def test_preview_caps_issue_sample_but_counts_every_row(client: TestClient) -> None:
    response = _preview(client, b"phone,name\n" + b"bad,private\n" * 35)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["invalid_rows"] == 35
    assert len(data["sample_issues"]) == 30
    assert data["sample_issues"][0] == {"record": 2, "code": "invalid_phone"}
    assert data["sample_issues"][-1] == {"record": 31, "code": "invalid_phone"}
    assert data["omitted_issues"] == 5


def test_preview_rejects_viewers_keys_and_other_workspaces(client, viewer_client, engine) -> None:
    legacy = create_key(client, name="preview legacy", key_type="role", role="admin")
    scoped = create_key(
        client,
        name="preview scoped",
        key_type="scoped",
        scopes=["campaigns:write"],
    )
    before = _state(engine)
    assert _preview(viewer_client).status_code == 403
    assert _preview(client, headers=bearer(legacy["secret"])).status_code == 403
    assert _preview(client, headers=bearer(scoped["secret"])).status_code == 403
    assert _state(engine) == before

    assert (
        client.post(
            "/api/v1/auth/workspace",
            json={"workspace_id": ACME_WORKSPACE_ID},
        ).status_code
        == 200
    )
    assert _preview(client).status_code == 404
    assert _state(engine) == before


_BOUNDARY = b"synthetic-oneone-upload-boundary"
_MULTIPART_TYPE = "multipart/form-data; boundary=" + _BOUNDARY.decode("ascii")
_FILE_START = (
    b"--"
    + _BOUNDARY
    + b'\r\nContent-Disposition: form-data; name="mapping"\r\n\r\n'
    + MAPPING.encode("ascii")
    + b"\r\n--"
    + _BOUNDARY
    + b'\r\nContent-Disposition: form-data; name="file"; '
    b'filename="synthetic-private-preview.csv"\r\nContent-Type: text/csv\r\n\r\n'
)
_FILE_END = b"\r\n--" + _BOUNDARY + b"--\r\n"


@pytest.mark.parametrize(
    ("content_length", "reads"),
    [(None, 3), (32, 3), (MAX_PREVIEW_REQUEST_BYTES + 1, 0)],
    ids=["no-length", "underreported-length", "declared-oversized"],
)
def test_transport_size_rejects_before_multipart_auth_or_writes(
    client,
    engine,
    monkeypatch,
    content_length,
    reads,
) -> None:
    # Drive the real application using ordinary ASGI body events so the tests
    # cover multiple chunks, rather than a buffered TestClient request.
    chunks = [
        _FILE_START + b"phone,name\n",
        b"x" * 1_000_000,
        b"x" * 1_000_000,
        _FILE_END,
    ]
    headers = [
        (b"host", b"testserver"),
        (b"content-type", _MULTIPART_TYPE.encode("ascii")),
        (b"cookie", f"{SESSION_COOKIE}={client.cookies[SESSION_COOKIE]}".encode("ascii")),
    ]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode("ascii")))
    before = _state(engine)

    def must_not_execute(*_args, **_kwargs):
        pytest.fail("oversize request reached form parsing, authentication, or dispatch")

    monkeypatch.setattr(MultiPartParser, "parse", must_not_execute)
    monkeypatch.setattr("app.api.deps.resolve_token", must_not_execute)
    monkeypatch.setattr("app.campaign_dispatch._publish", must_not_execute)
    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", must_not_execute)

    async def post_streamed():
        messages = []
        read_count = 0

        async def receive():
            nonlocal read_count
            if read_count >= len(chunks):
                return {"type": "http.disconnect"}
            index = read_count
            read_count += 1
            return {
                "type": "http.request",
                "body": chunks[index],
                "more_body": index + 1 < len(chunks),
            }

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": PREVIEW,
            "raw_path": PREVIEW.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
        }
        await client.app(scope, receive, send)
        return messages, read_count

    messages, read_count = asyncio.run(post_streamed())
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(
        message["body"] for message in messages if message["type"] == "http.response.body"
    )
    assert start["status"] == 413
    assert (b"cache-control", b"no-store") in start["headers"]
    assert json.loads(body) == {"detail": "The CSV preview request is too large"}
    assert read_count == reads
    assert _state(engine) == before


def test_multipart_body_exactly_at_transport_limit_is_accepted(client: TestClient) -> None:
    header = b"phone,name\n"
    row_prefix = b"4155550197,"
    filled_row = row_prefix + b"x" * 64_000 + b"\n"
    available = (
        MAX_PREVIEW_REQUEST_BYTES
        - len(_FILE_START)
        - len(_FILE_END)
        - len(header)
        - len(row_prefix)
        - 1
    )
    complete_rows, tail = divmod(available, len(filled_row))
    raw = header + filled_row * complete_rows + row_prefix + b"x" * tail + b"\n"
    body = _FILE_START + raw + _FILE_END
    assert len(body) == MAX_PREVIEW_REQUEST_BYTES
    result = client.post(PREVIEW, content=body, headers={"Content-Type": _MULTIPART_TYPE})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["rows"] == complete_rows + 1
    assert result.json()["duplicates_in_file"] == complete_rows
    assert "4155550197" not in result.text
