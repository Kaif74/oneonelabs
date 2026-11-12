"""The customer and service copies of the entitlement contract must not drift."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.licensing.contract import (
    EntitlementError,
    b64url_decode,
    b64url_encode,
    canonical_json,
    load_private_key,
    sign_entitlement,
    verify_entitlement,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CUSTOMER_CONTRACT = REPO_ROOT / "backend" / "app" / "licensing" / "contract.py"
SERVICE_CONTRACT = REPO_ROOT / "licensing" / "license_service" / "contract.py"


def test_contract_copies_are_byte_identical():
    customer = CUSTOMER_CONTRACT.read_bytes()
    service = SERVICE_CONTRACT.read_bytes()
    assert customer == service, (
        "licensing/license_service/contract.py and backend/app/licensing/contract.py "
        "must stay byte-identical; update both in the same change"
    )


def test_sign_verify_round_trip_and_tamper_rejection():
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()

    claims = {
        "v": 1,
        "typ": "oneone-entitlement",
        "ent": "ent_" + "1" * 32,
        "iid": "inst_" + "2" * 32,
        "pass": "pass_" + "3" * 32,
        "kid": "parity-key",
        "iat": 1_760_000_000,
        "nbf": 1_760_000_000,
        "exp": 1_760_604_800,
        "days": 7,
        "rel": "oneone-1",
        "iss": "oneone-licensing",
    }
    signed = sign_entitlement(claims, load_private_key(private_pem), "parity-key")
    verified = verify_entitlement(signed, {"parity-key": public_pem})
    assert verified.entitlement_id == claims["ent"]

    header, payload, signature = signed.split(".")
    forged_payload = json.loads(b64url_decode(payload))
    forged_payload["exp"] += 86400
    forged = f"{header}.{b64url_encode(canonical_json(forged_payload))}.{signature}"
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(forged, {"parity-key": public_pem})
    assert exc.value.reason == "bad_signature"
