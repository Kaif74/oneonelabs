"""End-to-end licensing smoke test against real local processes.

Runs the separately deployed licensing service and the customer API as real
uvicorn processes over HTTP, then checks:

1. the licensing service starts, migrates, and reports healthy;
2. a one-time first-owner setup code is issued from the CLI, claimed through
   the same-origin API, and binds the account without reflecting the code;
3. a 7-day pass activates with an exact expiry;
4. local verification keeps working while the licensing service is stopped;
5. renewal fails closed while the service is down;
6. renewal after restart extends the active entitlement exactly once and
   repeated renewal returns the original result;
7. installation-identity rotation requires the explicit confirmation string.

Run with the backend virtual environment:

    backend/.venv/Scripts/python.exe scripts/license_smoke.py

Use ``--keep`` to preserve the temporary directory for inspection. The script
does not need real provider credentials and never prints activation tokens.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
LICENSING = ROOT / "licensing"
BACKEND = ROOT / "backend"
ADMIN_TOKEN = "smoke-admin-token-" + secrets.token_hex(16)
OWNER_EMAIL = "owner@smoke.local"
OWNER_PASSWORD = "Smoke!Passw0rd"
RELEASE = "oneone-1"


def _venv_python(directory: Path) -> str:
    candidates = [
        directory / ".venv" / "Scripts" / "python.exe",
        directory / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    raise SystemExit(f"No virtual environment found under {directory}. Run uv sync first.")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_http(url: str, *, timeout: float = 40.0) -> dict:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=3.0)
            if response.status_code == 200:
                return response.json()
            last_error = RuntimeError(f"{url} returned {response.status_code}")
        except httpx.HTTPError as exc:
            last_error = exc
        time.sleep(0.4)
    raise SystemExit(f"Timed out waiting for {url}: {last_error}")


def _start(name: str, python: str, cwd: Path, args: list[str], env: dict[str, str]):
    process = subprocess.Popen(
        [python, *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    print(f"[smoke] started {name} pid={process.pid}")
    return process


def _stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        process.kill()
        process.wait(timeout=5)


def _cli(python: str, env: dict[str, str], *args: str) -> dict:
    result = subprocess.run(
        [python, "-m", "license_service.cli", *args],
        cwd=str(LICENSING),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"CLI {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def _backend_cli(python: str, env: dict[str, str], *args: str) -> dict:
    result = subprocess.run(
        [python, "-m", "app.installation_cli", *args],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"installation CLI {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def _fail(message: str) -> None:
    print(f"[smoke] FAIL: {message}")
    raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--license-port", type=int, default=0)
    parser.add_argument("--api-port", type=int, default=0)
    options = parser.parse_args()

    service_python = _venv_python(LICENSING)
    backend_python = sys.executable
    license_port = options.license_port or _free_port()
    api_port = options.api_port or _free_port()

    workdir = Path(tempfile.mkdtemp(prefix="oneone-license-smoke-"))
    keys_dir = workdir / "keys"
    licensing_env = {
        **os.environ,
        "ONEONE_LICENSE_ENVIRONMENT": "development",
        "ONEONE_LICENSE_DATABASE_URL": f"sqlite:///{(workdir / 'licensing.db').as_posix()}",
        "ONEONE_LICENSE_ADMIN_TOKEN": ADMIN_TOKEN,
        "ONEONE_LICENSE_SIGNING_KEYRING_FILE": str(keys_dir / "private-keys.json"),
        "ONEONE_LICENSE_RELEASE": RELEASE,
    }
    customer_env = {
        **os.environ,
        "ONEONE_ENVIRONMENT": "development",
        "ONEONE_DATABASE_URL": f"sqlite:///{(workdir / 'customer.db').as_posix()}",
        "ONEONE_SECRET_KEY": secrets.token_hex(32),
        "ONEONE_AUTO_CREATE_TABLES": "true",
        "ONEONE_BOOTSTRAP_EMAIL": OWNER_EMAIL,
        "ONEONE_BOOTSTRAP_PASSWORD": OWNER_PASSWORD,
        "ONEONE_BOOTSTRAP_WORKSPACE_NAME": "Smoke Workspace",
        "ONEONE_LICENSE_SERVICE_URL": f"http://127.0.0.1:{license_port}",
        "ONEONE_LICENSE_PUBLIC_KEYS_FILE": str(keys_dir / "public-keys.json"),
        "ONEONE_LICENSE_REQUIRED_RELEASE": RELEASE,
        "ONEONE_LICENSE_DEV_MODE": "false",
        "ONEONE_LICENSE_ADMIN_EMAILS": f'["{OWNER_EMAIL}"]',
        "ONEONE_LOG_LEVEL": "WARNING",
    }

    service_process = None
    api_process = None
    results: dict[str, object] = {}
    try:
        _cli(
            service_python,
            licensing_env,
            "keygen",
            "--kid",
            "lic-smoke",
            "--out-dir",
            str(keys_dir),
        )
        _cli(service_python, licensing_env, "init-db")
        uvicorn_args = [
            "-m",
            "uvicorn",
            "license_service.api:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(license_port),
        ]
        service_process = _start(
            "licensing-service",
            service_python,
            LICENSING,
            uvicorn_args,
            licensing_env,
        )
        _wait_http(f"http://127.0.0.1:{license_port}/healthz")
        results["service_health"] = "ok"

        first_pass = _cli(
            service_python, licensing_env, "issue-pass", "--days", "7", "--note", "smoke"
        )
        second_pass = _cli(
            service_python, licensing_env, "issue-pass", "--days", "7", "--note", "smoke-renew"
        )
        assert first_pass["token"] and second_pass["token"]

        api_process = _start(
            "customer-api",
            backend_python,
            BACKEND,
            ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port)],
            customer_env,
        )
        _wait_http(f"http://127.0.0.1:{api_port}/healthz")

        with httpx.Client(base_url=f"http://127.0.0.1:{api_port}", timeout=20) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
            )
            if login.status_code != 200:
                _fail(f"login failed: {login.status_code} {login.text}")

            issued = _backend_cli(
                backend_python, customer_env, "issue-code", "--email", OWNER_EMAIL
            )
            if not issued.get("setup_code"):
                _fail("first-owner setup code was not issued")
            pending = client.get("/api/v1/installation/setup")
            if (
                pending.status_code != 200
                or not pending.json()["code_pending_for_current_user"]
            ):
                _fail(f"setup status did not report a pending code: {pending.text}")
            claim_payload = {
                "code": issued["setup_code"],
                "workspace_id": pending.json()["workspaces"][0]["id"],
            }
            claimed = client.post("/api/v1/installation/setup/claim", json=claim_payload)
            if claimed.status_code != 200:
                _fail(f"setup claim failed: {claimed.status_code} {claimed.text}")
            if issued["setup_code"] in claimed.text:
                _fail("setup claim reflected the plaintext code")
            if not client.get("/api/v1/installation/setup").json()[
                "administrator_is_current_user"
            ]:
                _fail("setup claim did not bind the current account")
            results["first_owner_setup"] = "claimed"

            before = client.get("/api/v1/license/status")
            if before.status_code != 200:
                _fail(f"status failed: {before.status_code} {before.text}")
            if before.json()["status"] != "missing":
                _fail(f"expected missing license, got {before.json()['status']}")
            installation_id = before.json()["installation_id"]

            activated = client.post(
                "/api/v1/license/activate", json={"token": first_pass["token"]}
            )
            if activated.status_code != 200:
                _fail(f"activation failed: {activated.status_code} {activated.text}")
            body = activated.json()
            if body["status"] != "active":
                _fail(f"expected active after activation, got {body['status']}")
            activated_at = datetime.fromisoformat(body["activated_at"].replace("Z", "+00:00"))
            expires_at = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
            if expires_at - activated_at != timedelta(days=7):
                _fail("7-day expiry is not exact")
            results["activation"] = {
                "status": body["status"],
                "days": body["days"],
                "installation_id": installation_id,
            }

            _stop(service_process)
            service_process = None
            offline = client.get("/api/v1/license/status")
            if offline.status_code != 200 or offline.json()["status"] != "active":
                _fail(f"local verification failed during outage: {offline.text}")
            results["offline_verification"] = "active"

            renew_down = client.post("/api/v1/license/renew", json={"token": second_pass["token"]})
            if renew_down.status_code != 503:
                _fail(f"renewal should fail closed during outage, got {renew_down.status_code}")
            results["renewal_during_outage"] = renew_down.json().get("code")

            service_process = _start(
                "licensing-service",
                service_python,
                LICENSING,
                uvicorn_args,
                licensing_env,
            )
            _wait_http(f"http://127.0.0.1:{license_port}/healthz")

            renewed = client.post("/api/v1/license/renew", json={"token": second_pass["token"]})
            if renewed.status_code != 200:
                _fail(f"renewal failed: {renewed.status_code} {renewed.text}")
            renewed_body = renewed.json()
            if renewed_body["status"] != "active":
                _fail(f"expected active after renewal, got {renewed_body['status']}")
            new_expiry = datetime.fromisoformat(renewed_body["expires_at"].replace("Z", "+00:00"))
            if new_expiry != expires_at + timedelta(days=7):
                _fail(f"active renewal did not extend exactly: {new_expiry} vs {expires_at}")
            results["renewal"] = {
                "status": renewed_body["status"],
                "expires_at": renewed_body["expires_at"],
            }

            replay = client.post("/api/v1/license/renew", json={"token": second_pass["token"]})
            replay_id = replay.json().get("entitlement_id")
            if replay.status_code != 200 or replay_id != renewed_body["entitlement_id"]:
                _fail("repeated renewal did not return the original result")
            results["renewal_replay"] = "same-entitlement"

            bad_rotate = client.post(
                "/api/v1/license/installation/rotate", json={"confirm": "nope"}
            )
            if bad_rotate.status_code != 422:
                _fail(f"rotation without confirmation should be 422, got {bad_rotate.status_code}")
            rotated = client.post(
                "/api/v1/license/installation/rotate",
                json={"confirm": "rotate-installation-identity"},
            )
            if rotated.status_code != 200 or rotated.json()["installation_id"] == installation_id:
                _fail("installation identity rotation did not change the identity")
            results["rotation"] = "rotated"

        print(json.dumps({"smoke": "PASS", "results": results}, indent=2, sort_keys=True))
        return 0
    finally:
        _stop(api_process)
        _stop(service_process)
        if options.keep:
            print(f"[smoke] kept temporary directory {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
