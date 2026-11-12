"""Signed entitlement contract tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization

from license_service.contract import (
    ALGORITHM,
    FORMAT_VERSION,
    HEADER_TYPE,
    ISSUER,
    TOKEN_TYPE,
    EntitlementError,
    b64url_decode,
    b64url_encode,
    canonical_json,
    load_public_key,
    public_key_b64,
    sign_entitlement,
    verify_entitlement,
)

NOW = datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC)


def claims(**overrides):
    base = {
        "v": FORMAT_VERSION,
        "typ": TOKEN_TYPE,
        "ent": "ent_" + "1" * 32,
        "iid": "inst_" + "2" * 32,
        "pass": "pass_" + "3" * 32,
        "kid": "lic-test",
        "iat": int(NOW.timestamp()),
        "nbf": int(NOW.timestamp()),
        "exp": int((NOW + timedelta(days=7)).timestamp()),
        "days": 7,
        "rel": "oneone-1",
        "iss": ISSUER,
    }
    base.update(overrides)
    return base


def sign(claims_map, keyring):
    return sign_entitlement(claims_map, keyring.active().private_key, "lic-test")


def test_round_trip(keyring):
    compact = sign(claims(), keyring)
    verified = verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert verified.entitlement_id == "ent_" + "1" * 32
    assert verified.installation_id == "inst_" + "2" * 32
    assert verified.days == 7
    assert verified.release == "oneone-1"
    assert verified.expires_at == datetime.fromtimestamp(claims()["exp"], tz=UTC)
    assert verified.to_claims()["ent"] == verified.entitlement_id


def test_public_key_pem_also_verifies(keyring):
    pem = keyring.active().public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    compact = sign(claims(), keyring)
    assert verify_entitlement(compact, {"lic-test": pem}).entitlement_id


def test_tampered_payload_rejected(keyring):
    compact = sign(claims(), keyring)
    header, payload, signature = compact.split(".")
    decoded = json.loads(b64url_decode(payload))
    decoded["exp"] += 86400
    forged = f"{header}.{b64url_encode(canonical_json(decoded))}.{signature}"
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(forged, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "bad_signature"


def test_untrusted_key_rejected(keyring, tmp_path):
    from license_service.signing import generate_keypair

    other_private, other_public, _ = generate_keypair("lic-other")
    from license_service.contract import load_private_key

    compact = sign_entitlement(
        claims(kid="lic-other"), load_private_key(other_private), "lic-other"
    )
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unknown_key"
    assert verify_entitlement(compact, {"lic-other": other_public})


def test_malformed_entitlement(keyring):
    for value in ("", "abc", "a.b", "a.b.c.d", "!!!.???.###"):
        with pytest.raises(EntitlementError):
            verify_entitlement(value, {"lic-test": keyring.active().public_key_base64url})


def test_unsupported_version(keyring):
    compact = sign(claims(v=2), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unsupported_version"


def test_boolean_version_rejected(keyring):
    compact = sign(claims(v=True), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unsupported_version"


def test_unsupported_algorithm(keyring):
    header = {"alg": "none", "kid": "lic-test", "typ": HEADER_TYPE}
    payload = canonical_json(claims())
    compact = (
        f"{b64url_encode(canonical_json(header))}.{b64url_encode(payload)}."
        f"{b64url_encode(b'x' * 64)}"
    )
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unsupported_algorithm"


def test_unsupported_header_and_payload_types(keyring):
    compact = sign(claims(typ="other"), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unsupported_format"


def test_unsupported_duration(keyring):
    compact = sign(claims(days=5), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "unsupported_format"


def test_expiry_must_follow_activation(keyring):
    compact = sign(claims(exp=int(NOW.timestamp())), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "malformed"


def test_key_ids_must_agree(keyring):
    # The signer refuses mismatched ids, so build the envelope by hand: header
    # claims one key while the payload claims another. Structure validation must
    # run before signature verification.
    header = b64url_encode(
        canonical_json({"alg": ALGORITHM, "kid": "lic-test", "typ": HEADER_TYPE})
    )
    payload = b64url_encode(canonical_json(claims(kid="lic-other")))
    signature = keyring.active().private_key.sign(f"{header}.{payload}".encode("ascii"))
    compact = f"{header}.{payload}.{b64url_encode(signature)}"
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(
            compact,
            {
                "lic-other": keyring.active().public_key_base64url,
                "lic-test": keyring.active().public_key_base64url,
            },
        )
    assert exc.value.reason == "malformed"


def test_identity_prefixes_are_enforced(keyring):
    compact = sign(claims(ent="bad_" + "1" * 32), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "malformed"


def test_renewal_reference_is_validated(keyring):
    compact = sign(claims(renewed_from="nope"), keyring)
    with pytest.raises(EntitlementError) as exc:
        verify_entitlement(compact, {"lic-test": keyring.active().public_key_base64url})
    assert exc.value.reason == "malformed"


def test_public_key_helpers(keyring):
    key = load_public_key(keyring.active().public_key_base64url)
    assert public_key_b64(key) == keyring.active().public_key_base64url
    with pytest.raises(EntitlementError):
        load_public_key(b64url_encode(b"short"))


def test_canonical_json_is_stable():
    assert canonical_json({"b": 1, "a": 2}) == b'{"a":2,"b":1}'
    assert b64url_decode(b64url_encode(b"\x00\xff")) == b"\x00\xff"


def test_algorithm_constant_matches_rfc():
    assert ALGORITHM == "EdDSA"
