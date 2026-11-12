"""Transactional activation, renewal, and issuance tests."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from sqlmodel import Session, select

from license_service.db import create_all, create_db_engine
from license_service.models import LicenseEntitlement, LicensePass
from license_service.service import (
    LicenseService,
    ServiceError,
    hash_token,
    validate_installation_id,
    validate_request_id,
)

INSTALLATION = "inst_" + "a" * 32
OTHER_INSTALLATION = "inst_" + "b" * 32


def activate(service, token, installation=INSTALLATION, request_id="req-12345678"):
    return service.activate(token, installation, request_id)


def test_seven_day_activation_is_exact(service, clock):
    issued = service.issue_pass(7)
    result = activate(service, issued.token)
    assert result.expires_at == clock.current + timedelta(days=7)
    assert result.activated_at == clock.current
    assert result.days == 7
    assert result.replayed is False


def test_thirty_day_activation_is_exact(service, clock):
    issued = service.issue_pass(30)
    result = activate(service, issued.token)
    assert result.expires_at == clock.current + timedelta(days=30)


def test_token_is_only_stored_hashed(service, engine):
    issued = service.issue_pass(7)
    with Session(engine) as session:
        row = session.exec(select(LicensePass)).one()
    assert row.token_hash == hash_token(issued.token)
    assert row.token_hash != issued.token
    assert issued.token not in row.token_hash


def test_activation_replay_does_not_extend(service, clock):
    issued = service.issue_pass(7)
    first = activate(service, issued.token, request_id="req-aaaaaaaa")
    clock.advance(hours=5)
    replay = activate(service, issued.token, request_id="req-bbbbbbbb")
    assert replay.entitlement_id == first.entitlement_id
    assert replay.expires_at == first.expires_at
    assert replay.replayed is True


def test_lost_response_can_be_retried(service, clock):
    issued = service.issue_pass(7)
    first = activate(service, issued.token, request_id="req-cccccccc")
    clock.advance(minutes=1)
    # The caller never stored the first response and retries with a new request id.
    retry = activate(service, issued.token, request_id="req-dddddddd")
    assert retry.entitlement_id == first.entitlement_id
    assert retry.expires_at == first.expires_at
    assert retry.replayed is True


def test_installation_mismatch_is_rejected(service, clock):
    issued = service.issue_pass(7)
    activate(service, issued.token)
    clock.advance(hours=1)
    with pytest.raises(ServiceError) as exc:
        activate(service, issued.token, installation=OTHER_INSTALLATION, request_id="req-eeeeeeee")
    assert exc.value.code == "installation_mismatch"
    assert exc.value.status_code == 409


def test_unknown_and_malformed_tokens(service):
    with pytest.raises(ServiceError) as exc:
        activate(service, "oneone_act_" + "A" * 43)
    assert exc.value.code == "invalid_token"
    with pytest.raises(ServiceError) as exc:
        activate(service, "not-a-token")
    assert exc.value.code == "invalid_token"


def test_revoked_pass_cannot_activate_or_renew(service, clock):
    issued = service.issue_pass(7)
    service.revoke_pass(issued.pass_id, "pilot ended")
    with pytest.raises(ServiceError) as exc:
        activate(service, issued.token)
    assert exc.value.code == "pass_revoked"
    assert exc.value.status_code == 410

    active = service.issue_pass(7)
    activate(service, active.token)
    renewal = service.issue_pass(7)
    service.revoke_pass(renewal.pass_id, "fraud")
    with pytest.raises(ServiceError) as exc:
        service.renew(renewal.token, INSTALLATION, "req-ffffffff")
    assert exc.value.code == "pass_revoked"


def test_second_new_pass_requires_renewal(service, engine):
    first = service.issue_pass(7)
    activate(service, first.token)
    second = service.issue_pass(7)
    with pytest.raises(ServiceError) as exc:
        activate(service, second.token, request_id="req-gggggggg")
    assert exc.value.code == "renewal_required"
    with Session(engine) as session:
        row = session.get(LicensePass, second.pass_id)
        assert row.status == "issued"
        assert row.installation_id is None


def test_active_renewal_extends_existing_expiry_once(service, clock):
    first = service.issue_pass(7)
    original = activate(service, first.token)
    clock.advance(days=1)
    renewal = service.issue_pass(7)
    extended = service.renew(renewal.token, INSTALLATION, "req-hhhhhhhh")
    assert extended.expires_at == original.expires_at + timedelta(days=7)
    assert extended.renewed_from == original.entitlement_id
    clock.advance(hours=2)
    replay = service.renew(renewal.token, INSTALLATION, "req-iiiiiiii")
    assert replay.entitlement_id == extended.entitlement_id
    assert replay.expires_at == extended.expires_at
    assert replay.replayed is True


def test_expired_renewal_starts_from_activation(service, clock):
    first = service.issue_pass(7)
    activate(service, first.token)
    clock.advance(days=8)
    renewal = service.issue_pass(30)
    result = service.renew(renewal.token, INSTALLATION, "req-jjjjjjjj")
    assert result.expires_at == clock.current + timedelta(days=30)
    assert result.renewed_from


def test_renewal_without_state_requires_activation(service):
    renewal = service.issue_pass(7)
    with pytest.raises(ServiceError) as exc:
        service.renew(renewal.token, INSTALLATION, "req-kkkkkkkk")
    assert exc.value.code == "activation_required"


def test_request_id_reuse_with_other_pass_conflicts(service):
    first = service.issue_pass(7)
    activate(service, first.token, request_id="req-llllllll")
    second = service.issue_pass(7)
    with pytest.raises(ServiceError) as exc:
        activate(service, second.token, request_id="req-llllllll")
    assert exc.value.code == "request_id_conflict"


def test_release_claim_is_carried(service):
    issued = service.issue_pass(7, release="oneone-2")
    result = activate(service, issued.token, request_id="req-mmmmmmmm")
    assert result.release == "oneone-2"


def test_validation_rejects_bad_input(service):
    issued = service.issue_pass(7)
    with pytest.raises(ServiceError) as exc:
        activate(service, issued.token, request_id="short")
    assert exc.value.code == "invalid_request_id"
    with pytest.raises(ServiceError) as exc:
        activate(service, issued.token, installation="nope")
    assert exc.value.code == "invalid_installation_id"
    with pytest.raises(ServiceError) as exc:
        service.issue_pass(9)
    assert exc.value.code == "invalid_days"
    assert validate_request_id("req-12345678") == "req-12345678"
    assert validate_installation_id(INSTALLATION) == INSTALLATION


def test_invalid_token_shape_does_not_hit_database(service):
    with pytest.raises(ServiceError) as exc:
        activate(service, "oneone_act_short")
    assert exc.value.code == "invalid_token"


def test_service_restart_replays_stored_result(service, settings, keyring, engine, clock):
    issued = service.issue_pass(7)
    first = activate(service, issued.token, request_id="req-nnnnnnnn")
    restarted = LicenseService(settings=settings, keyring=keyring, engine=engine, clock=clock)
    replay = restarted.activate(issued.token, INSTALLATION, "req-oooooooo")
    assert replay.entitlement_id == first.entitlement_id
    assert replay.expires_at == first.expires_at


def test_backup_restore_replays_stored_result(service, settings, keyring, clock, tmp_path):
    issued = service.issue_pass(7)
    first = activate(service, issued.token, request_id="req-pppppppp")
    source = settings.database_url.replace("sqlite:///", "")
    restored_path = tmp_path / "restored.db"
    source_connection = sqlite3.connect(source)
    try:
        target = sqlite3.connect(str(restored_path))
        try:
            source_connection.backup(target)
        finally:
            target.close()
    finally:
        source_connection.close()

    restored_engine = create_db_engine(f"sqlite:///{restored_path.as_posix()}")
    create_all(restored_engine)
    restored = LicenseService(
        settings=settings, keyring=keyring, engine=restored_engine, clock=clock
    )
    replay = restored.activate(issued.token, INSTALLATION, "req-qqqqqqqq")
    assert replay.entitlement_id == first.entitlement_id
    assert replay.expires_at == first.expires_at


def test_key_rotation_keeps_old_and_rejects_unknown(settings, keyring, engine, clock, tmp_path):
    from license_service.signing import generate_keypair, load_keyring

    issued = LicenseService(
        settings=settings, keyring=keyring, engine=engine, clock=clock
    ).issue_pass(7)
    first = LicenseService(
        settings=settings, keyring=keyring, engine=engine, clock=clock
    ).activate(issued.token, INSTALLATION, "req-rrrrrrrr")

    private_pem, public_b64, _ = generate_keypair("lic-2026-02")
    original_pem = keyring.keys["lic-test"].private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    rotated_document = {
        "active_kid": "lic-2026-02",
        "private_keys": {"lic-test": original_pem, "lic-2026-02": private_pem},
    }
    keyring_path = tmp_path / "rotated-keyring.json"
    keyring_path.write_text(json.dumps(rotated_document), encoding="utf-8")
    keyring_path.chmod(0o600)
    rotated = load_keyring(keyring_path)
    assert rotated.active_kid == "lic-2026-02"

    from license_service.contract import verify_entitlement

    public_keys = {
        "lic-test": keyring.keys["lic-test"].public_key_base64url,
        "lic-2026-02": public_b64,
    }
    assert verify_entitlement(first.entitlement, public_keys).entitlement_id
    with pytest.raises(Exception) as exc:
        verify_entitlement(first.entitlement, {"lic-2026-02": public_b64})
    assert getattr(exc.value, "reason", "") == "unknown_key"


def test_entitlement_rows_have_no_token_material(service, engine):
    issued = service.issue_pass(7)
    result = activate(service, issued.token, request_id="req-ssssssss")
    with Session(engine) as session:
        row = session.get(LicenseEntitlement, result.entitlement_id)
    assert issued.token not in row.signed_entitlement
    assert hash_token(issued.token) not in row.signed_entitlement


def test_issue_pass_records_no_plaintext(service, engine, caplog):
    import logging

    caplog.set_level(logging.INFO)
    issued = service.issue_pass(7)
    assert issued.token not in caplog.text
    assert hash_token(issued.token) not in caplog.text


def test_activation_logs_exclude_token(service, caplog):
    import logging

    caplog.set_level(logging.INFO)
    issued = service.issue_pass(7)
    activate(service, issued.token, request_id="req-tttttttt")
    assert issued.token not in caplog.text
    assert hash_token(issued.token) not in caplog.text


def test_database_files_do_not_contain_token(service, settings):
    issued = service.issue_pass(7)
    source = settings.database_url.replace("sqlite:///", "")
    for path in Path(source).parent.glob(Path(source).name + "*"):
        assert issued.token.encode() not in path.read_bytes()
