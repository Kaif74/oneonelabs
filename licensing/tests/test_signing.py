"""Keyring loading, validation, and key generation tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from license_service.signing import (
    SigningConfigError,
    load_keyring,
    public_keys_document,
    write_keypair_files,
)


def test_load_keyring_and_public_keys(key_material):
    keyring = load_keyring(key_material["private_path"])
    assert keyring.active_kid == "lic-test"
    assert keyring.active().kid == "lic-test"
    assert keyring.public_keys() == {"lic-test": key_material["public_b64"]}
    assert keyring.active().public_key_base64url == key_material["public_b64"]


def test_active_kid_override(key_material, tmp_path):
    document = json.loads(Path(key_material["private_path"]).read_text())
    document["private_keys"]["lic-2026-02"] = document["private_keys"]["lic-test"]
    path = tmp_path / "two-keys.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    keyring = load_keyring(path, active_kid="lic-2026-02")
    assert keyring.active_kid == "lic-2026-02"


def test_unknown_active_kid_rejected(key_material):
    with pytest.raises(SigningConfigError):
        load_keyring(key_material["private_path"], active_kid="lic-missing")


def test_missing_and_malformed_keyrings(tmp_path, key_material):
    with pytest.raises(SigningConfigError):
        load_keyring(tmp_path / "absent.json")
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    with pytest.raises(SigningConfigError):
        load_keyring(empty)
    not_json = tmp_path / "bad.json"
    not_json.write_text("not json", encoding="utf-8")
    with pytest.raises(SigningConfigError):
        load_keyring(not_json)


def test_keyring_permissions_are_enforced_on_posix(tmp_path, key_material):
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not available on Windows")
    document = json.loads(Path(key_material["private_path"]).read_text())
    path = tmp_path / "world-readable.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(SigningConfigError):
        load_keyring(path)
    path.chmod(0o600)
    assert load_keyring(path).active_kid == "lic-test"


def test_write_keypair_files_refuses_overwrite(tmp_path):
    private_path, public_path, public_b64 = write_keypair_files("lic-new", tmp_path)
    assert private_path.exists() and public_path.exists()
    document = json.loads(public_path.read_text())
    assert document["keys"][0]["kid"] == "lic-new"
    assert document["keys"][0]["public_key"] == public_b64
    with pytest.raises(FileExistsError):
        write_keypair_files("lic-new", tmp_path)
    write_keypair_files("lic-new", tmp_path, force=True)


def test_public_keys_document_shape():
    document = public_keys_document("lic-x", "abc")
    assert document == {"keys": [{"kid": "lic-x", "public_key": "abc"}]}


def test_key_material_never_in_error_text(key_material, tmp_path):
    document = json.loads(Path(key_material["private_path"]).read_text())
    document["private_keys"]["lic-bad"] = "-----BEGIN PRIVATE KEY-----\nnope\n"
    path = tmp_path / "bad-key.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(SigningConfigError) as exc:
        load_keyring(path)
    assert "nope" not in str(exc.value)
    assert "BEGIN PRIVATE KEY" not in str(exc.value)
