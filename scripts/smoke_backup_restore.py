"""Disposable PostgreSQL end-to-end check for encrypted backup and restore.

Starts a source and a fresh target ``pgvector/pgvector:pg16`` container on a
private Docker network, migrates and seeds synthetic customer content, runs the
released backup image to create and verify an encrypted archive, restores it
into the fresh target, and proves account access, agent/release identity,
knowledge retrieval, conversation history, stored-file integrity and encrypted
credential usability.

No cloud service, paid provider or real credential is used.  Everything is
local and disposable and the project names/ports are unique to one run.

Usage (from the repository root, with the backend virtual environment):

    backend/.venv/Scripts/python.exe scripts/smoke_backup_restore.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

SOURCE_IMAGE = "pgvector/pgvector:pg16"
TOOL_IMAGE = "oneone-backup-review:local"
CREATED_CONTAINERS: list[str] = []
DB_PASSWORD = "synthetic-owner-password"
APP_PASSWORD = "synthetic-app-password"
SECRET_KEY = "synthetic-installation-secret-key-0123456789"
PASSPHRASE = "synthetic recovery passphrase value"
LOGIN_EMAIL = "operator@example.invalid"
LOGIN_PASSWORD = "Synthetic-Password-123"
INSTALLATION_ID = "inst_" + "a" * 32
ENTITLEMENT_ID = "ent_" + "b" * 32


def log(message: str) -> None:
    print(f"[acceptance] {message}", flush=True)


def run(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        args,
        env=env,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"command failed ({completed.returncode}): {' '.join(args[:3])}...\n"
            f"stdout:\n{completed.stdout[-2000:]}\nstderr:\n{completed.stderr[-2000:]}"
        )
    return completed


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_for_postgres(container: str, timeout: int = 90) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        completed = subprocess.run(
            ["docker", "exec", container, "pg_isready", "-U", "oneone", "-d", "oneone"],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f"{container} did not become ready")


def published_port(container: str) -> int:
    completed = run(["docker", "port", container, "5432/tcp"])
    match = re.search(r":(\d+)\s*$", completed.stdout.strip())
    if not match:
        raise RuntimeError(f"could not determine published port for {container}")
    return int(match.group(1))


def database_url(port: int, user: str = "oneone", password: str = DB_PASSWORD) -> str:
    return f"postgresql+psycopg://{user}:{password}@127.0.0.1:{port}/oneone"


def write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def seed_source(port: int, storage_dir: Path, workspace_id: str, agent_id: str) -> dict[str, str]:
    os.environ["ONEONE_DATABASE_URL"] = database_url(port)
    os.environ["ONEONE_SECRET_KEY"] = SECRET_KEY
    os.environ["ONEONE_KNOWLEDGE_STORAGE_DIR"] = str(storage_dir)
    os.environ["ONEONE_ENVIRONMENT"] = "development"

    from sqlalchemy import create_engine
    from sqlmodel import Session

    from app.auth import hash_password
    from app.backup.service import _fernet_for
    from app.core.config import get_settings
    from app.models import (
        Agent,
        AgentConnection,
        AppLicenseIdentity,
        Call,
        CampaignContact,
        Conversation,
        KnowledgeChunk,
        KnowledgeDocument,
        KnowledgeIndex,
        KnowledgeIndexChunk,
        KnowledgeIndexDocument,
        KnowledgeIndexJob,
        KnowledgeIndexVersion,
        KnowledgeJob,
        LicenseEntitlement,
        OutboundCampaign,
        PhoneNumber,
        ProviderConnection,
        RuntimeSession,
        User,
        Workspace,
        WorkspaceMember,
    )
    from app.publication import AgentPublication, AgentRelease
    from app.security import encrypt_secret

    get_settings.cache_clear()
    engine = create_engine(database_url(port))
    storage_file = storage_dir / workspace_id / "customer notes ünïcode.txt"
    storage_file.parent.mkdir(parents=True, exist_ok=True)
    storage_file.write_bytes("Representative stored media with ünïcode.\n".encode())
    storage_key = f"{workspace_id}/{storage_file.name}"
    file_sha = hashlib.sha256(storage_file.read_bytes()).hexdigest()
    provider_plaintext = "synthetic-provider-api-key-987654321"

    with Session(engine) as session:
        session.add(
            User(
                id="usr_acceptance",
                email=LOGIN_EMAIL,
                name="Acceptance",
                password_hash=hash_password(LOGIN_PASSWORD),
                avatar_color="blue",
            )
        )
        session.add(Workspace(id=workspace_id, name="Acceptance workspace", slug="acceptance"))
        session.commit()
        session.add(
            WorkspaceMember(
                id="wsm_acceptance",
                workspace_id=workspace_id,
                user_id="usr_acceptance",
                role="owner",
            )
        )
        session.add(
            Agent(
                id=agent_id,
                workspace_id=workspace_id,
                name="Acceptance agent",
                description="Synthetic",
                initials="AA",
                status="active",
                first_message="Hello",
                system_prompt="Help the caller.",
            )
        )
        session.commit()
        session.add(
            ProviderConnection(
                id="pc_acceptance",
                workspace_id=workspace_id,
                name="Acceptance LLM",
                kind="llm",
                endpoint="https://api.openai.com",
                model="synthetic-model",
                credentials_encrypted=encrypt_secret(provider_plaintext),
            )
        )
        session.add(
            AgentConnection(
                agent_id=agent_id, workspace_id=workspace_id, llm_connection_id="pc_acceptance"
            )
        )
        session.commit()
        session.add(
            KnowledgeDocument(
                id="doc_acceptance",
                workspace_id=workspace_id,
                name="Cancellation policy",
                type="Text",
                content="Cancellation is free up to 48 hours before arrival.",
                size_bytes=52,
                chunks_count=1,
                tokens_count=10,
                status="indexed",
                agent_ids=[agent_id],
            )
        )
        session.commit()
        session.add(
            KnowledgeChunk(
                workspace_id=workspace_id,
                document_id="doc_acceptance",
                ordinal=0,
                text="Cancellation is free up to 48 hours before arrival.",
                tokens=10,
                embedding=None,
            )
        )
        session.commit()

        # Installation identity and a synthetic entitlement: the archive must
        # bind to this identity and preserve the entitlement/clock state.
        observed_at = datetime.now(UTC).replace(microsecond=0)
        session.add(
            AppLicenseIdentity(
                id="installation",
                installation_id=INSTALLATION_ID,
                current_entitlement_id=ENTITLEMENT_ID,
                last_observed_at=observed_at,
                created_at=observed_at,
                updated_at=observed_at,
            )
        )
        session.commit()
        session.add(
            LicenseEntitlement(
                id=ENTITLEMENT_ID,
                installation_id=INSTALLATION_ID,
                pass_id="pass_" + "c" * 32,
                key_id="lic-acceptance",
                days=7,
                release="oneone-1",
                signed_entitlement="synthetic.signed.entitlement.payload",
                issued_at=observed_at,
                not_before=observed_at,
                expires_at=observed_at + timedelta(days=7),
                received_at=observed_at,
            )
        )
        session.commit()

        # One ready immutable version plus one interrupted build. Restore must
        # preserve the ready version/active pointer and quarantine the build.
        session.add(
            KnowledgeIndex(
                workspace_id=workspace_id,
                active_version_id="kiv_ready",
                building_job_id="kij_running",
                active_version_stale=False,
                source_generation=1,
                created_at=observed_at,
                updated_at=observed_at,
            )
        )
        session.commit()
        session.add(
            KnowledgeIndexVersion(
                id="kiv_ready",
                workspace_id=workspace_id,
                status="ready",
                provider="lexical",
                chunking={"chunker": "oneone-unicode-v1"},
                source_manifest=[],
                document_count=1,
                chunk_count=1,
                token_count=10,
                created_by="usr_acceptance",
                created_at=observed_at,
                ready_at=observed_at,
                updated_at=observed_at,
            )
        )
        session.add(
            KnowledgeIndexVersion(
                id="kiv_building",
                workspace_id=workspace_id,
                status="building",
                provider="lexical",
                chunking={"chunker": "oneone-unicode-v1"},
                source_manifest=[],
                created_by="usr_acceptance",
                created_at=observed_at,
                updated_at=observed_at,
            )
        )
        session.commit()
        session.add(
            KnowledgeIndexJob(
                id="kij_running",
                workspace_id=workspace_id,
                version_id="kiv_building",
                status="running",
                reason="source_change",
                source_generation=1,
                attempts=1,
                claim_token="claim_acceptance",
                locked_by="acceptance-worker",
                lease_expires_at=observed_at + timedelta(minutes=15),
                started_at=observed_at,
                created_at=observed_at,
                updated_at=observed_at,
            )
        )
        session.commit()
        session.add(
            KnowledgeIndexDocument(
                id="kid_build",
                workspace_id=workspace_id,
                version_id="kiv_building",
                source_document_id="doc_acceptance",
                name="Cancellation policy",
            )
        )
        session.commit()
        session.add(
            KnowledgeIndexChunk(
                workspace_id=workspace_id,
                version_id="kiv_building",
                index_document_id="kid_build",
                source_document_id="doc_acceptance",
                ordinal=0,
                text="Cancellation is free up to 48 hours before arrival.",
                tokens=10,
                embedding=None,
            )
        )
        session.commit()
        session.add(
            Conversation(
                id="conv_acceptance",
                workspace_id=workspace_id,
                agent_id=agent_id,
                agent_name="Acceptance agent",
                user_name="Caller",
                outcome="In progress",
                transcript=[
                    {
                        "id": "turn_1",
                        "role": "user",
                        "text": "What is the cancellation policy?",
                        "time": "0:00",
                    }
                ],
            )
        )
        session.commit()
        session.add(
            RuntimeSession(
                id="rs_acceptance",
                workspace_id=workspace_id,
                agent_id=agent_id,
                conversation_id="conv_acceptance",
                status="active",
                execution_snapshot={"agent": {"name": "Acceptance agent"}},
                user_name="Caller",
            )
        )
        session.add(
            KnowledgeJob(
                id="job_acceptance",
                workspace_id=workspace_id,
                document_id="doc_acceptance",
                operation="reindex",
                status="queued",
                source_path=storage_key,
            )
        )
        session.commit()
        session.add(
            AgentRelease(
                id="rel_acceptance",
                workspace_id=workspace_id,
                agent_id=agent_id,
                label="acceptance release",
                digest=hashlib.sha256(b"acceptance release digest").hexdigest(),
                snapshot={"agent": {"id": agent_id, "name": "Acceptance agent"}},
                created_by="usr_acceptance",
            )
        )
        session.commit()
        session.add(
            AgentPublication(
                agent_id=agent_id, workspace_id=workspace_id, release_id="rel_acceptance"
            )
        )
        session.commit()
        session.add(
            PhoneNumber(
                id="pn_acceptance",
                workspace_id=workspace_id,
                number="+15550000000",
                label="Synthetic",
                status="active",
                agent_id=agent_id,
            )
        )
        session.commit()
        session.add(
            Call(
                id="call_acceptance",
                workspace_id=workspace_id,
                phone_number_id="pn_acceptance",
                agent_id=agent_id,
                direction="outbound",
                from_number="+15550000000",
                to_number="+15550000001",
                status="in_progress",
                outcome="Dialing",
            )
        )
        session.commit()
        session.add(
            OutboundCampaign(
                id="camp_acceptance",
                workspace_id=workspace_id,
                name="Synthetic campaign",
                agent_id=agent_id,
                status="running",
                contacts=1,
                completed=1,
                consent_confirmed=True,
            )
        )
        session.commit()
        session.add(
            CampaignContact(
                workspace_id=workspace_id,
                campaign_id="camp_acceptance",
                phone="+15550000001",
                name="Contact",
                status="dialed",
                attempts=1,
                last_call_id="call_acceptance",
            )
        )
        session.commit()
    engine.dispose()
    fernet, _ = _fernet_for(SECRET_KEY)
    return {
        "provider_plaintext": provider_plaintext,
        "provider_ciphertext": fernet.encrypt(provider_plaintext.encode()).decode(),
        "file_sha": file_sha,
        "storage_key": storage_key,
        "workspace_id": workspace_id,
        "agent_id": agent_id,
    }


def tool(
    name: str,
    args: list[str],
    *,
    network: str,
    mounts: list[str],
    extra_env: dict[str, str],
    timeout: int = 900,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    CREATED_CONTAINERS.append(name)
    command = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        network,
    ]
    if hasattr(os, "getuid"):
        # The tool image runs as root by default; files it writes into the
        # bind-mounted backup and restore directories would otherwise be
        # root-owned and unreadable by the host process that checks them.
        command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    command += [
        "--entrypoint",
        "python",
        *sum((["-v", mount] for mount in mounts), []),
        *sum((["-e", f"{key}={value}"] for key, value in extra_env.items()), []),
        TOOL_IMAGE,
        "-m",
        "app.backup",
        *args,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=False
    )
    if check and completed.returncode != 0:
        raise RuntimeError(
            f"backup tool failed ({completed.returncode}): {' '.join(args)}\n"
            f"stdout:\n{completed.stdout[-4000:]}\nstderr:\n{completed.stderr[-4000:]}"
        )
    return completed


def http_json(url: str, *, data: dict | None = None, token: str | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET")
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - local test host
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="keep containers and temporary files")
    parser.add_argument("--skip-build", action="store_true", help="reuse the existing tool image")
    args = parser.parse_args()

    suffix = secrets.token_hex(4)
    network = f"oneone-backup-net-{suffix}"
    source_container = f"oneone-backup-src-{suffix}"
    target_container = f"oneone-backup-tgt-{suffix}"
    workspace_id = f"ws_acceptance_{suffix}"
    agent_id = f"agent_acceptance_{suffix}"
    api_port = free_port()
    api_process: subprocess.Popen[str] | None = None
    temp_root = Path(tempfile.mkdtemp(prefix="oneone-backup-acceptance-"))
    backup_dir = temp_root / "backups ünïcode"
    storage_dir = temp_root / "source storage"
    restore_storage = temp_root / "restored storage"
    restore_root_dir = temp_root / "restore root"
    secrets_dir = temp_root / "backup secrets"
    restore_secrets = temp_root / "restore secrets"
    for directory in (
        backup_dir,
        storage_dir,
        restore_storage,
        restore_root_dir,
        secrets_dir,
        restore_secrets,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    passphrase_file = secrets_dir / "passphrase"
    write_private(passphrase_file, PASSPHRASE + "\n")

    def cleanup() -> None:
        nonlocal api_process
        if api_process is not None:
            api_process.terminate()
            try:
                api_process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                api_process.kill()
            api_process = None
        if not args.keep:
            subprocess.run(
                ["docker", "rm", "-f", source_container, target_container, *CREATED_CONTAINERS],
                capture_output=True,
                text=True,
                check=False,
            )
            subprocess.run(["docker", "network", "rm", network], capture_output=True, check=False)
            shutil.rmtree(temp_root, ignore_errors=True)

    try:
        if not args.skip_build:
            log("building the released backend/backup image")
            run(["docker", "build", "--load", "-t", TOOL_IMAGE, str(BACKEND)], timeout=1800)
        else:
            run(["docker", "image", "inspect", TOOL_IMAGE])

        run(["docker", "network", "create", network])
        script_mount = (
            f"{ROOT / 'deploy' / 'postgres-init.sh'}"
            ":/docker-entrypoint-initdb.d/10-oneone-app.sh:ro"
        )

        def start_database(container: str, port: int) -> None:
            run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    container,
                    "--network",
                    network,
                    "-p",
                    f"127.0.0.1:{port}:5432",
                    "-e",
                    "POSTGRES_DB=oneone",
                    "-e",
                    "POSTGRES_USER=oneone",
                    "-e",
                    f"POSTGRES_PASSWORD={DB_PASSWORD}",
                    "-e",
                    f"ONEONE_APP_DB_PASSWORD={APP_PASSWORD}",
                    "-v",
                    script_mount,
                    SOURCE_IMAGE,
                ]
            )
            wait_for_postgres(container)

        source_port = free_port()
        target_port = free_port()
        start_database(source_container, source_port)
        start_database(target_container, target_port)
        log(f"databases ready (source={source_port}, target={target_port})")

        os.environ["ONEONE_DATABASE_URL"] = database_url(source_port)
        run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            env={**os.environ, "ONEONE_DATABASE_URL": database_url(source_port)},
        )
        seeded = seed_source(source_port, storage_dir, workspace_id, agent_id)
        log("source installation migrated and seeded")

        backup_mounts = [
            f"{backup_dir}:/backups",
            f"{storage_dir}:/app/knowledge-storage",
            f"{secrets_dir}:/backup-secrets:ro",
        ]
        tool_env = {
            "ONEONE_DATABASE_URL": f"postgresql+psycopg://oneone:{DB_PASSWORD}@{source_container}:5432/oneone",
            "ONEONE_SECRET_KEY": SECRET_KEY,
            "ONEONE_KNOWLEDGE_STORAGE_DIR": "/app/knowledge-storage",
            "ONEONE_BACKUP_DIR": "/backups",
        }
        create = tool(
            f"oneone-backup-create-{suffix}",
            [
                "create",
                "--allow-in-flight",
                "--retain",
                "2",
                "--label",
                "acceptance",
                "--passphrase-file",
                "/backup-secrets/passphrase",
                "--json",
            ],
            network=network,
            mounts=backup_mounts,
            extra_env=tool_env,
        )
        created = json.loads(create.stdout)
        archive_name = Path(created["archive"]).name
        archive_path = backup_dir / archive_name
        log(f"backup created: {archive_name} ({created['archive_size_bytes']} bytes)")

        verify = tool(
            f"oneone-backup-verify-{suffix}",
            [
                "verify",
                f"/backups/{archive_name}",
                "--deep",
                "--passphrase-file",
                "/backup-secrets/passphrase",
                "--json",
            ],
            network=network,
            mounts=[f"{backup_dir}:/backups", f"{secrets_dir}:/backup-secrets:ro"],
            extra_env={},
        )
        verified = json.loads(verify.stdout)
        assert verified["verified"] is True
        assert verified["deep"]["entries"] > 0
        assert verified["manifest"]["installation"]["id"] == INSTALLATION_ID, verified["manifest"]
        log(f"backup verified; dump TOC entries={verified['deep']['entries']}")

        public = tool(
            f"oneone-backup-inspect-{suffix}",
            ["inspect", f"/backups/{archive_name}", "--public", "--json"],
            network=network,
            mounts=[f"{backup_dir}:/backups"],
            extra_env={},
        )
        public_payload = json.loads(public.stdout)
        assert public_payload["authenticated"] is False
        combined = create.stdout + verify.stdout + public.stdout
        assert PASSPHRASE not in combined
        assert SECRET_KEY not in combined
        assert seeded["provider_plaintext"] not in combined
        archive_bytes = archive_path.read_bytes()
        for secret in (PASSPHRASE, SECRET_KEY, seeded["provider_plaintext"]):
            assert secret.encode("utf-8") not in archive_bytes, "plaintext leaked into archive"

        wrong = secrets_dir / "wrong-passphrase"
        write_private(wrong, "the wrong passphrase entirely\n")
        wrong_result = tool(
            f"oneone-backup-wrong-{suffix}",
            [
                "verify",
                f"/backups/{archive_name}",
                "--passphrase-file",
                "/backup-secrets/wrong-passphrase",
            ],
            network=network,
            mounts=[f"{backup_dir}:/backups", f"{secrets_dir}:/backup-secrets:ro"],
            extra_env={},
            check=False,
        )
        assert wrong_result.returncode == 3, wrong_result.stderr
        log("wrong recovery credentials rejected")

        corrupt_dir = temp_root / "corrupt"
        corrupt_dir.mkdir()
        original = archive_path.read_bytes()
        (corrupt_dir / "truncated.oneone").write_bytes(original[: len(original) // 2])
        tampered = bytearray(original)
        tampered[-10] ^= 0x01
        (corrupt_dir / "tampered.oneone").write_bytes(bytes(tampered))
        for corrupt_name, expected_code in (("truncated.oneone", 4), ("tampered.oneone", 4)):
            result = tool(
                f"oneone-backup-corrupt-{suffix}-{corrupt_name[:1]}",
                [
                    "verify",
                    f"/corrupt/{corrupt_name}",
                    "--passphrase-file",
                    "/backup-secrets/passphrase",
                ],
                network=network,
                mounts=[f"{corrupt_dir}:/corrupt", f"{secrets_dir}:/backup-secrets:ro"],
                extra_env={},
                check=False,
            )
            assert result.returncode == expected_code, (corrupt_name, result.stderr)
        log("truncated and tampered archives rejected")

        restore_started = time.time()
        mismatch = tool(
            f"oneone-backup-restore-mismatch-{suffix}",
            [
                "restore",
                f"/backups/{archive_name}",
                "--storage-dir",
                "/restore/knowledge-storage",
                "--secret-key-out",
                "/restore-secrets/mismatch-key",
                "--expected-installation-id",
                "inst_" + "d" * 32,
                "--passphrase-file",
                "/backup-secrets/passphrase",
                "--json",
            ],
            network=network,
            mounts=[
                f"{backup_dir}:/backups",
                f"{restore_root_dir}:/restore",
                f"{restore_storage}:/restore/knowledge-storage",
                f"{secrets_dir}:/backup-secrets:ro",
                f"{restore_secrets}:/restore-secrets",
            ],
            extra_env={
                "ONEONE_DATABASE_URL": f"postgresql+psycopg://oneone:{DB_PASSWORD}@{target_container}:5432/oneone",
                "ONEONE_KNOWLEDGE_STORAGE_DIR": "/restore/knowledge-storage",
            },
            check=False,
        )
        assert mismatch.returncode == 2, mismatch.stderr
        assert not any(restore_storage.iterdir()), "mismatch attempt touched the target storage"
        assert not list(
            restore_root_dir.glob(".oneone-*")
        ), "mismatch attempt left restore staging"
        assert not (restore_secrets / "mismatch-key").exists()
        log("installation identity mismatch refused before target changes")

        restore_result = tool(
            f"oneone-backup-restore-{suffix}",
            [
                "restore",
                f"/backups/{archive_name}",
                "--storage-dir",
                "/restore/knowledge-storage",
                "--secret-key-out",
                "/restore-secrets/oneone-secret-key",
                "--runtime-role",
                "oneone_app",
                "--expected-installation-id",
                INSTALLATION_ID,
                "--passphrase-file",
                "/backup-secrets/passphrase",
                "--json",
            ],
            network=network,
            mounts=[
                f"{backup_dir}:/backups",
                f"{restore_root_dir}:/restore",
                f"{restore_storage}:/restore/knowledge-storage",
                f"{secrets_dir}:/backup-secrets:ro",
                f"{restore_secrets}:/restore-secrets",
            ],
            extra_env={
                "ONEONE_DATABASE_URL": f"postgresql+psycopg://oneone:{DB_PASSWORD}@{target_container}:5432/oneone",
                "ONEONE_KNOWLEDGE_STORAGE_DIR": "/restore/knowledge-storage",
            },
        )
        restore_seconds = round(time.time() - restore_started, 2)
        assert PASSPHRASE not in (restore_result.stdout + restore_result.stderr)
        assert seeded["provider_plaintext"] not in (restore_result.stdout + restore_result.stderr)
        restored_key = (restore_secrets / "oneone-secret-key").read_text(encoding="utf-8")
        assert restored_key == SECRET_KEY
        assert not list(backup_dir.glob(".*")), "retained temporary files in the backup directory"
        assert not list(temp_root.rglob(".oneone-*")), "retained restore staging files"
        log(f"restored into the fresh target in {restore_seconds}s")

        from sqlalchemy import create_engine, text

        engine = create_engine(database_url(target_port))
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
                == verified["manifest"]["database"]["migration_revision"]
            )
            assert (
                connection.execute(
                    text("SELECT status FROM runtime_sessions WHERE id = 'rs_acceptance'")
                ).scalar()
                == "ended"
            )
            assert (
                connection.execute(
                    text("SELECT status FROM knowledge_jobs WHERE id = 'job_acceptance'")
                ).scalar()
                == "failed"
            )
            assert (
                connection.execute(
                    text("SELECT status FROM calls WHERE id = 'call_acceptance'")
                ).scalar()
                == "interrupted"
            )
            assert (
                connection.execute(
                    text("SELECT status FROM outbound_campaigns WHERE id = 'camp_acceptance'")
                ).scalar()
                == "paused"
            )
            assert (
                connection.execute(
                    text(
                        "SELECT status FROM campaign_contacts "
                        "WHERE campaign_id = 'camp_acceptance'"
                    )
                ).scalar()
                == "interrupted"
            )
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM knowledge_chunks WHERE document_id = 'doc_acceptance'"
                    )
                ).scalar()
                == 1
            )
            ciphertext = connection.execute(
                text(
                    "SELECT credentials_encrypted FROM provider_connections "
                    "WHERE id = 'pc_acceptance'"
                )
            ).scalar()

            # Installation identity and entitlement survive a same-installation
            # recovery, and the interrupted index build is quarantined.
            assert connection.execute(
                text(
                    "SELECT installation_id FROM app_license_identity "
                    "WHERE id = 'installation'"
                )
            ).scalar() == INSTALLATION_ID
            assert connection.execute(
                text(
                    "SELECT current_entitlement_id FROM app_license_identity "
                    "WHERE id = 'installation'"
                )
            ).scalar() == ENTITLEMENT_ID
            assert connection.execute(
                text("SELECT signed_entitlement FROM app_license_entitlements WHERE id = :id"),
                {"id": ENTITLEMENT_ID},
            ).scalar() == "synthetic.signed.entitlement.payload"
            assert connection.execute(
                text(
                    "SELECT last_observed_at FROM app_license_identity "
                    "WHERE id = 'installation'"
                )
            ).scalar() is not None
            assert connection.execute(
                text("SELECT status FROM knowledge_index_versions WHERE id = 'kiv_ready'")
            ).scalar() == "ready"
            assert connection.execute(
                text("SELECT status FROM knowledge_index_versions WHERE id = 'kiv_building'")
            ).scalar() == "failed"
            assert connection.execute(
                text("SELECT status FROM knowledge_index_jobs WHERE id = 'kij_running'")
            ).scalar() == "failed"
            assert connection.execute(
                text("SELECT building_job_id FROM knowledge_indexes WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            ).scalar() is None
        engine.dispose()
        import base64

        from cryptography.fernet import Fernet

        fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(restored_key.encode()).digest()))
        assert fernet.decrypt(str(ciphertext).encode()) == seeded["provider_plaintext"].encode()
        log("encrypted provider credential decrypts with the restored key")

        restored_file = restore_storage / seeded["storage_key"]
        assert restored_file.is_file()
        assert hashlib.sha256(restored_file.read_bytes()).hexdigest() == seeded["file_sha"]
        log("stored file restored with matching digest")

        api_env = {
            **os.environ,
            "ONEONE_DATABASE_URL": database_url(target_port, "oneone_app", APP_PASSWORD),
            "ONEONE_SECRET_KEY": restored_key,
            "ONEONE_ENVIRONMENT": "development",
            "ONEONE_REDIS_URL": "",
            "ONEONE_AUTO_CREATE_TABLES": "false",
            "ONEONE_FRONTEND_URL": f"http://127.0.0.1:{api_port}",
            "ONEONE_ALLOW_UNPUBLISHED_AGENTS": "true",
            "ONEONE_KNOWLEDGE_STORAGE_DIR": str(restore_storage),
        }
        api_process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
                "--log-level",
                "warning",
            ],
            cwd=str(BACKEND),
            env=api_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        base = f"http://127.0.0.1:{api_port}"
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                login = http_json(
                    f"{base}/api/v1/auth/login",
                    data={"email": LOGIN_EMAIL, "password": LOGIN_PASSWORD},
                )
                break
            except (urllib.error.URLError, ConnectionError):
                time.sleep(1)
        else:
            raise RuntimeError("restored API did not become ready")
        token = login.get("token")
        assert token, login
        agents = http_json(f"{base}/api/v1/agents", token=token)
        agent_items = agents.get("items", agents) if isinstance(agents, dict) else agents
        assert any(item.get("id") == agent_id for item in agent_items), agents
        releases = http_json(f"{base}/api/v1/agents/{agent_id}/releases", token=token)
        release_items = releases.get("items", releases) if isinstance(releases, dict) else releases
        assert any(item.get("id") == "rel_acceptance" for item in release_items), releases
        conversations = http_json(f"{base}/api/v1/conversations", token=token)
        conversation_items = (
            conversations.get("items", conversations)
            if isinstance(conversations, dict)
            else conversations
        )
        assert any(item.get("id") == "conv_acceptance" for item in conversation_items), (
            conversations
        )
        log("restored API login, agent, release and conversation checks passed")

        os.environ["ONEONE_DATABASE_URL"] = database_url(target_port, "oneone_app", APP_PASSWORD)
        os.environ["ONEONE_EMBEDDING_BASE_URL"] = ""
        os.environ["ONEONE_EMBEDDING_MODEL"] = ""
        from app.core.config import get_settings

        get_settings.cache_clear()
        from app.core.db import TenantSession
        from app.knowledge import search_knowledge

        search_engine = create_engine(database_url(target_port, "oneone_app", APP_PASSWORD))
        with TenantSession(search_engine, workspace_id=workspace_id) as session:
            results = search_knowledge(session, "cancellation policy")
        search_engine.dispose()
        assert results.results, results
        log("knowledge retrieval returned the restored document")

        restore_payload = json.loads(restore_result.stdout)
        assert restore_payload["installation"]["action"] == "preserved", restore_payload[
            "installation"
        ]
        report = {
            "backup_archive": archive_name,
            "backup_bytes": created["archive_size_bytes"],
            "dump_bytes": created["database"]["dump_size_bytes"],
            "backup_seconds": created["duration_seconds"],
            "restore_seconds": restore_payload["duration_seconds"],
            "stored_files": restore_payload["storage"]["file_count"],
            "stored_bytes": restore_payload["storage"]["total_bytes"],
            "quarantine": restore_payload["quarantine"],
            "installation": restore_payload["installation"],
            "verification_warnings": restore_payload.get("verification_warnings", []),
        }
        log("report: " + json.dumps(report, sort_keys=True))
        if args.keep:
            log(f"kept containers {source_container}, {target_container} and {temp_root}")
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
