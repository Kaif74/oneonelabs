"""Exercise the real gateway and two Linux workers with deterministic providers.

Requires migrated docker-compose.test.yml services, runtime role grants, and
oneone-voice-review:local built with INSTALL_AUDIO=true. Set ONEONE_DATABASE_URL
and ONEONE_REDIS_URL to the disposable local verification services.
"""

import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import delete, text
from sqlmodel import Session, SQLModel
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import get_settings
from app.core.db import get_engine
from app.knowledge_indexes import process_index_job
from app.knowledge_jobs import process_job
from app.models import KnowledgeIndex, User, Workspace
from app.publication import AgentRelease
from app.voice_registry import list_workers, verify_voice_session


def docker(*args, timeout=60):
    result = subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return (result.stdout + (result.stderr if args[0] == "logs" else "")).strip()


def main():
    os.environ["ONEONE_EMBEDDING_BASE_URL"] = ""
    os.environ["ONEONE_EMBEDDING_MODEL"] = ""
    get_settings.cache_clear()
    assert get_settings().redis_url == "redis://127.0.0.1:56379/0"
    engine = get_engine()
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
    docker("image", "inspect", "oneone-voice-review:local")
    prefix = f"voice-review-{uuid4().hex[:10]}"
    names = [f"{prefix}-api", f"{prefix}-a", f"{prefix}-b"]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    fixture = (
        Path(__file__).resolve().parents[1] / "backend/tests/voice_worker_fixture.py"
    )
    secret = "disposable-voice-smoke-service-key"
    environment = {
        "ONEONE_DATABASE_URL": "postgresql+psycopg://oneone_app:local-app-verification-only@db:5432/oneone_test",
        "ONEONE_REDIS_URL": "redis://redis:6379/0",
        "ONEONE_SECRET_KEY": "disposable-voice-smoke-encryption-key",
        "ONEONE_VOICE_WORKER_SECRET": secret,
        "ONEONE_VOICE_WORKER_ENABLED": "true",
        "ONEONE_FRONTEND_URL": origin,
        "ONEONE_COOKIE_SECURE": "false",
        "ONEONE_ALLOW_PRIVATE_WEBHOOKS": "true",
        "ONEONE_LICENSE_DEV_MODE": "true",
        "ONEONE_VOICE_WORKER_HEARTBEAT_SECONDS": "1",
        "ONEONE_VOICE_OWNERSHIP_LEASE_SECONDS": "5",
        "ONEONE_VOICE_WORKER_DRAIN_SECONDS": "8",
        "ONEONE_VOICE_WORKER_MAX_SESSIONS": "1",
    }
    workspace_id = user_id = None
    sockets = []
    report = {}
    client = httpx.Client(base_url=origin, headers={"origin": origin}, timeout=30)

    def request(method, path, **kwargs):
        response = client.request(method, f"/api/v1{path}", **kwargs)
        assert response.is_success, (
            f"{method} {path}: {response.status_code} {response.text}"
        )
        response.raise_for_status()
        return response.json()

    def start_session(agent_id):
        return request(
            "POST", "/runtime/sessions", json={"agent_id": agent_id, "preview": False}
        )["id"]

    def open_session(session_id):
        ticket = request(
            "POST", f"/runtime/sessions/{session_id}/connection-ticket?transport=audio"
        )
        cookie = "; ".join(f"{key}={value}" for key, value in client.cookies.items())
        ws = connect(
            f"ws://127.0.0.1:{port}/api/v1/runtime/sessions/{session_id}/audio",
            origin=origin,
            additional_headers={"Cookie": cookie},
            subprotocols=[ticket["protocol"], f"ticket.{ticket['ticket']}"],
            max_size=128_000,
        )
        sockets.append(ws)
        return ws

    def until(ws, event_type, timeout=60):
        deadline = time.monotonic() + timeout
        events, pcm = [], 0
        while time.monotonic() < deadline:
            raw = ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            if isinstance(raw, bytes):
                pcm += len(raw)
                continue
            event = json.loads(raw)
            assert event["type"] != "error", event
            events.append(event)
            if event["type"] == event_type:
                return events, pcm
        raise AssertionError(f"Missing event {event_type}")

    try:
        for index, name in enumerate(names):
            args = [
                "run",
                "-d",
                "--pull=never",
                "--name",
                name,
                "--network",
                "oneone-verification_default",
                "--no-healthcheck",
                "-v",
                f"{fixture}:/app/voice_worker_fixture.py:ro",
            ]
            env = dict(environment)
            if index == 0:
                args += ["-p", f"127.0.0.1:{port}:8000"]
                command = [
                    "uvicorn",
                    "voice_worker_fixture:api",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8000",
                    "--no-access-log",
                ]
            else:
                env.update(
                    ONEONE_VOICE_WORKER_ID=name,
                    ONEONE_VOICE_WORKER_ADVERTISE_URL=f"ws://{name}:8100/internal/voice",
                )
                command = ["python", "-m", "voice_worker_fixture"]
            for key, value in env.items():
                args += ["-e", f"{key}={value}"]
            docker(
                *args,
                "--entrypoint",
                command[0],
                "oneone-voice-review:local",
                *command[1:],
            )
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            try:
                workers = [
                    worker
                    for worker in list_workers()
                    if worker.worker_id in names
                ]
                if (
                    client.get("/healthz").status_code == 200
                    and len(workers) == 2
                    and all(
                        worker.active < worker.capacity and not worker.draining
                        for worker in workers
                    )
                ):
                    break
            except (httpx.HTTPError, OSError):
                pass
            time.sleep(0.5)
        else:
            raise AssertionError("Gateway/workers did not become ready")

        account = request(
            "POST",
            "/auth/register",
            json={
                "name": "Voice smoke",
                "workspace_name": prefix,
                "email": f"{prefix}@example.invalid",
                "password": f"Test-{uuid4().hex}!",
            },
        )
        workspace_id = account["workspace"]["id"]
        user_id = account["user"]["id"]
        agent_id = request(
            "POST",
            "/agents",
            json={
                "name": "Voice smoke",
                "status": "active",
                "first_message": "Hello from the fixture.",
            },
        )["id"]
        connections = []
        for kind in ("llm", "speech"):
            connection = request(
                "POST",
                "/provider-connections",
                json={
                    "name": f"Fixture {kind}",
                    "kind": kind,
                    "endpoint": "https://api.openai.com/v1"
                    if kind == "llm"
                    else "https://api.deepgram.com",
                    "model": "fixture-model" if kind == "llm" else "nova-3",
                    "voice": "flux-hannah-hi",
                    "api_key": "intentionally-fake-provider-key",
                },
            )
            connections.append(connection["id"])
        request(
            "PUT",
            f"/provider-connections/agents/{agent_id}",
            json={
                "llm_connection_id": connections[0],
                "speech_connection_id": connections[1],
            },
        )
        request(
            "POST",
            "/tools",
            json={
                "name": "fixture_lookup",
                "kind": "webhook",
                "method": "POST",
                "endpoint": f"http://{names[0]}:8000/fixture/tool",
                "agent_ids": [agent_id],
            },
        )
        source = request(
            "POST",
            "/knowledge/documents",
            json={
                "name": "Pool hours",
                "type": "Text",
                "content": "The pool closes at 10 PM.",
                "agent_ids": [agent_id],
            },
        )
        assert (
            process_job(source["job"]["id"], workspace_id, engine=engine)["status"]
            == "completed"
        )
        with Session(engine) as session:
            index_row = session.get(KnowledgeIndex, workspace_id)
            index_job_id = index_row.building_job_id if index_row else None
        assert index_job_id, "Ingestion should request an index build"
        assert (
            process_index_job(index_job_id, workspace_id, engine=engine)["status"]
            == "completed"
        )
        request(
            "PUT",
            f"/agents/{agent_id}/workflow",
            json={
                "schema_version": 2,
                "nodes": [
                    {"id": "start", "kind": "trigger", "config": {}},
                    {
                        "id": "check",
                        "kind": "tool",
                        "config": {
                            "tool": "fixture_lookup",
                            "completion": {
                                "type": "tool_result",
                                "tool": "fixture_lookup",
                                "status": "success",
                                "field": "available",
                                "operator": "equals",
                                "value": True,
                            },
                        },
                    },
                    {"id": "close", "kind": "end", "config": {"message": "Thank you."}},
                ],
                "edges": [
                    {"id": "a", "from": "start", "to": "check"},
                    {"id": "b", "from": "check", "to": "close"},
                ],
            },
        )
        release = request("POST", f"/agents/{agent_id}/publish", json={})
        with Session(engine) as session:
            assert (
                session.get(AgentRelease, release["id"]).snapshot["agent"][
                    "first_message"
                ]
                == "Hello from the fixture."
            )
        first_id, second_id = start_session(agent_id), start_session(agent_id)
        first, second = open_session(first_id), open_session(second_id)
        first_ready = until(first, "audio.ready")[0][-1]
        second_ready = until(second, "audio.ready")[0][-1]
        assert first_ready["worker_id"] != second_ready["worker_id"]
        assert first_ready["worker_pid"] > 0 and second_ready["worker_pid"] > 0
        until(first, "audio.completed")
        until(second, "audio.completed")
        denied = open_session(start_session(agent_id))
        assert json.loads(denied.recv(timeout=10))["type"] == "error"
        denied.close()
        report["two_worker_assignment_and_capacity"] = True

        request(
            "PATCH",
            f"/agents/{agent_id}",
            json={"system_prompt": "Edited after admission"},
        )
        request("POST", f"/agents/{agent_id}/publish", json={})
        began = time.monotonic()
        first.send(b"\0\1" * 160)
        events, pcm = until(first, "session.ended")
        completed = next(
            event for event in events if event["type"] == "assistant.completed"
        )
        assert (
            completed["citations"] and completed["tool_calls"][0]["status"] == "success"
        )
        assert pcm > 0 and completed["workflow_state"]["ended"]
        stored = request("GET", f"/runtime/sessions/{first_id}")
        assert stored["status"] == "ended" and stored["release_id"] == release["id"]
        report["fixture_conversation_ms"] = round((time.monotonic() - began) * 1000)
        first.close()

        second.send(json.dumps({"type": "user_message", "text": "slow pool hours"}))
        until(second, "assistant.started")
        began = time.monotonic()
        second.send(json.dumps({"type": "interrupt"}))
        until(second, "audio.interrupted")
        report["fixture_interruption_ms"] = round((time.monotonic() - began) * 1000)
        time.sleep(2.2)
        assert request("GET", f"/runtime/sessions/{second_id}")["turn_count"] == 0
        second.send(json.dumps({"type": "end"}))
        until(second, "session.ended")
        second.close()
        report["interruption_prevents_cancelled_commit"] = True

        third_id, fourth_id = start_session(agent_id), start_session(agent_id)
        third, fourth = open_session(third_id), open_session(fourth_id)
        third_ready = until(third, "audio.ready")[0][-1]
        fourth_ready = until(fourth, "audio.ready")[0][-1]
        report["worker_stats"] = docker(
            "stats", "--no-stream", "--format", "{{json .}}", *names
        ).splitlines()
        with ThreadPoolExecutor(max_workers=1) as pool:
            stopped = pool.submit(
                docker, "stop", "-t", "150", third_ready["worker_id"], timeout=160
            )
            time.sleep(5.5)  # Longer than the lease, shorter than the drain deadline.
            with Session(engine) as session:
                from app.models import RuntimeSession

                runtime = session.get(RuntimeSession, third_id)
                assert verify_voice_session(
                    third_id, runtime.voice_worker_id, runtime.voice_generation
                )
            third.send(json.dumps({"type": "end"}))
            until(third, "session.ended")
            stopped.result(timeout=150)
        report["drain_renews_beyond_original_lease"] = True
        fourth.send(json.dumps({"type": "user_message", "text": "hang pool hours"}))
        until(fourth, "assistant.started")
        docker("kill", fourth_ready["worker_id"])
        try:
            until(fourth, "session.ended", timeout=15)
        except ConnectionClosed:
            pass
        assert request("GET", f"/runtime/sessions/{fourth_id}")["status"] == "ended"
        assert request("GET", f"/runtime/sessions/{fourth_id}")["turn_count"] == 0
        report["worker_kill_preserves_data_and_ends_session"] = True
        print(json.dumps(report, indent=2))
    except Exception:
        for name in names:
            try:
                print(docker("logs", "--tail", "35", name), file=sys.stderr)
            except subprocess.SubprocessError:
                pass
        raise
    finally:
        for ws in sockets:
            ws.close()
        client.close()
        for name in names:
            subprocess.run(
                ["docker", "rm", "-f", name],
                check=False,
                capture_output=True,
                timeout=30,
            )
        if workspace_id is not None:
            with engine.begin() as connection:
                for table in reversed(SQLModel.metadata.sorted_tables):
                    if "workspace_id" in table.c:
                        connection.execute(
                            delete(table).where(table.c.workspace_id == workspace_id)
                        )
                connection.execute(
                    delete(Workspace).where(Workspace.id == workspace_id)
                )
                if user_id:
                    connection.execute(delete(User).where(User.id == user_id))
        engine.dispose()


if __name__ == "__main__":
    main()
