"""CLI tests: keygen, init-db, issuance, listing, revocation."""

from __future__ import annotations

import json

import pytest

from license_service import db as db_module
from license_service.config import get_settings
from license_service.service import LicenseService, ServiceError
from license_service.signing import load_keyring, write_keypair_files

TEST_ADMIN_TOKEN = "test-admin-token-0123456789abcdef"


@pytest.fixture()
def cli_env(tmp_path, monkeypatch):
    key_dir = tmp_path / "keys"
    write_keypair_files("lic-cli", key_dir)
    database = (tmp_path / "cli.db").as_posix()
    monkeypatch.setenv("ONEONE_LICENSE_ENVIRONMENT", "test")
    monkeypatch.setenv("ONEONE_LICENSE_DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.setenv(
        "ONEONE_LICENSE_SIGNING_KEYRING_FILE", str(key_dir / "private-keys.json")
    )
    monkeypatch.setenv("ONEONE_LICENSE_ADMIN_TOKEN", TEST_ADMIN_TOKEN)
    get_settings.cache_clear()
    db_module._get_engine_cached.cache_clear()
    yield {"tmp": tmp_path, "database": database, "keys": key_dir}
    get_settings.cache_clear()
    db_module._get_engine_cached.cache_clear()


def _run(argv, capsys):
    from license_service.cli import main

    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_keygen_writes_files_and_refuses_overwrite(cli_env, capsys):
    out_dir = cli_env["tmp"] / "new-keys"
    code, out, _ = _run(["keygen", "--kid", "lic-new", "--out-dir", str(out_dir)], capsys)
    assert code == 0
    payload = json.loads(out)
    assert payload["kid"] == "lic-new"
    assert (out_dir / "private-keys.json").exists()
    assert (out_dir / "public-keys.json").exists()
    assert "PRIVATE KEY" not in out

    code, _, err = _run(["keygen", "--kid", "lic-new", "--out-dir", str(out_dir)], capsys)
    assert code == 1
    assert "already_exists" in err or "exist" in err


def test_init_db_then_issue_list_show_revoke(cli_env, capsys):
    code, out, _ = _run(["init-db"], capsys)
    assert code == 0
    assert json.loads(out)["status"] == "ok"
    # Idempotent re-run.
    assert _run(["init-db"], capsys)[0] == 0

    code, out, _ = _run(["issue-pass", "--days", "7", "--note", "pilot"], capsys)
    assert code == 0
    issued = json.loads(out)
    token = issued["token"]
    pass_id = issued["pass_id"]
    assert token.startswith("oneone_act_")
    assert issued["days"] == 7

    code, out, _ = _run(["list-passes"], capsys)
    assert code == 0
    listing = json.loads(out)
    assert listing[0]["pass_id"] == pass_id
    assert token not in out
    assert "token_hash" not in out

    code, out, _ = _run(["show-pass", pass_id], capsys)
    assert code == 0
    detail = json.loads(out)
    assert detail["signed_entitlement_present"] is False
    assert token not in out
    assert "token_hash" not in out

    code, out, _ = _run(["revoke-pass", pass_id, "--reason", "pilot ended"], capsys)
    assert code == 0
    assert json.loads(out)["status"] == "revoked"

    settings = get_settings()
    service = LicenseService(
        settings=settings,
        keyring=load_keyring(settings.signing_keyring_file, settings.active_kid),
        engine=db_module.get_engine(settings.database_url),
    )
    with pytest.raises(ServiceError) as exc:
        service.activate(token, "inst_" + "f" * 32, "req-cli-0001")
    assert exc.value.code == "pass_revoked"


def test_cli_show_missing_pass_fails(cli_env, capsys):
    assert _run(["init-db"], capsys)[0] == 0
    code, _, err = _run(["show-pass", "pass_" + "0" * 32], capsys)
    assert code == 1
    assert "pass_not_found" in err
