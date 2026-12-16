"""Synthetic tests: no sockets, providers, tools, or lifecycle deliveries."""

import asyncio
import hashlib
import importlib.util
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_voice.py"
AGENT = "agent-qa"
PIN = "rel-fixture"
CURRENT = "rel-newer"
DIGEST = "a" * 64
FRAMES = [bytes(640)]


@pytest.fixture
def bench_module(monkeypatch):
    spec = importlib.util.spec_from_file_location("pinned_benchmark_fixture", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setenv("ONEONE_BENCH_SESSION_TOKEN", "synthetic-token")
    return module


class _Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class _Socket:
    def __init__(self, state, audio_format):
        self.state = state
        self.audio_format = audio_format

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def recv(self):
        return json.dumps({"type": "audio.ready", "session": self.state, **self.audio_format})

    async def send(self, value):
        assert json.loads(value) == {"type": "end"}


class _Transport:
    def __init__(
        self,
        *,
        created_release=PIN,
        created_overrides=None,
        ready_releases=None,
        ready_format_overrides=None,
        digests=None,
        missing_audio_on=None,
    ):
        self.created_release = created_release
        self.created_overrides = created_overrides or {}
        self.ready_releases = ready_releases
        self.ready_format_overrides = ready_format_overrides or {}
        self.digests = digests or [DIGEST, DIGEST]
        self.missing_audio_on = missing_audio_on
        self.session_requests = []
        self.metadata_requests = []
        self.tickets = []
        self.closed = []
        self.played = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, path):
        assert path == f"/api/v1/agents/{AGENT}/releases"
        digest = self.digests[len(self.metadata_requests)]
        self.metadata_requests.append(path)
        return _Response([
            {"id": CURRENT, "agent_id": AGENT, "digest": "b" * 64},
            {"id": PIN, "agent_id": AGENT, "digest": digest},
        ])

    @staticmethod
    def _state(session_id, release_id):
        return {
            "id": session_id,
            "agent_id": AGENT,
            "release_id": release_id,
            "preview": True,
            "turn_count": 0,
            "transcript": [],
        }

    async def post(self, path, json=None):
        if path == "/api/v1/runtime/sessions":
            self.session_requests.append(json)
            state = self._state(f"rt_{len(self.session_requests)}", self.created_release)
            for key, value in self.created_overrides.items():
                if value is None:
                    state.pop(key, None)
                else:
                    state[key] = value
            return _Response(state)
        if path.endswith("/connection-ticket?transport=audio"):
            self.tickets.append(path)
            return _Response({"protocol": "oneone.test", "ticket": "fixture"})
        assert path.endswith("/end")
        self.closed.append(path)
        return _Response({})

    def connect(self, url, **_kwargs):
        session_id = url.split("/")[-2]
        index = int(session_id.rsplit("_", 1)[-1]) - 1
        release_id = self.ready_releases[index] if self.ready_releases else PIN
        audio_format = {"format": "pcm16", "sample_rate": 16000, "channels": 1}
        for key, value in self.ready_format_overrides.items():
            if value is None:
                audio_format.pop(key, None)
            else:
                audio_format[key] = value
        return _Socket(self._state(session_id, release_id), audio_format)

    async def measure(self, ws, frames, *, turn_index):
        assert frames == FRAMES
        self.played.append((ws.state["id"], turn_index))
        result = {"was_interrupted": False}
        if ws.state["id"] != self.missing_audio_on:
            result["first_audio"] = 123.4
        return result


def _run(bench_module, monkeypatch, capsys, transport, **overrides):
    monkeypatch.setattr(bench_module.httpx, "AsyncClient", lambda **_kwargs: transport)
    monkeypatch.setattr(bench_module, "connect", transport.connect)
    monkeypatch.setattr(bench_module, "measure_turn", transport.measure)
    args = SimpleNamespace(**{
        "origin": "https://voice-fixture.invalid",
        "agent": AGENT,
        "release_id": PIN,
        "published": False,
        "calls": 2,
        "turns": 1,
        "target_ms": 1200,
        **overrides,
    })
    passed = asyncio.run(bench_module.benchmark(args, FRAMES))
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] == passed
    assert "synthetic-token" not in json.dumps(report)
    return report


def test_pinned_report_requires_same_release_at_session_and_audio_ready(
    bench_module, monkeypatch, capsys,
):
    transport = _Transport()
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert transport.session_requests == [
        {"agent_id": AGENT, "preview": True, "release_id": PIN},
        {"agent_id": AGENT, "preview": True, "release_id": PIN},
    ]
    assert len(transport.metadata_requests) == 2
    assert report["passed"] and report["first_audio_samples"] == 2
    assert "not playout" in report["measurement_scope"]
    assert report["release_identity"] == {
        "requested_release_id": PIN,
        "configuration_digest": DIGEST,
        "matched_sessions": 2,
        "fixture_pcm_sha256": hashlib.sha256(b"".join(FRAMES)).hexdigest(),
        "verified": True,
    }


def test_mismatched_create_session_never_opens_an_audio_socket(
    bench_module, monkeypatch, capsys,
):
    transport = _Transport(created_release=CURRENT)
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert not report["passed"]
    assert report["release_identity"]["matched_sessions"] == 0
    assert not transport.tickets and not transport.played and not transport.closed


@pytest.mark.parametrize(
    "unexpected",
    [{"agent_id": "different-agent"}, {"preview": False}, {"agent_id": None}],
)
def test_untrusted_create_identity_is_not_used_for_ticket_or_cleanup(
    bench_module, monkeypatch, capsys, unexpected,
):
    transport = _Transport(created_overrides=unexpected)
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert not report["passed"] and not report["release_identity"]["verified"]
    assert not transport.tickets and not transport.played and not transport.closed


def test_duplicate_create_id_cannot_claim_two_calls(bench_module, monkeypatch, capsys):
    transport = _Transport(created_overrides={"id": "rt_1"})
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert not report["passed"] and not report["release_identity"]["verified"]
    assert report["release_identity"]["matched_sessions"] == 1
    assert len(transport.tickets) == 1 and transport.played == [("rt_1", 1)]
    assert transport.closed == ["/api/v1/runtime/sessions/rt_1/end"]


def test_mixed_audio_ready_release_cannot_pass(bench_module, monkeypatch, capsys):
    transport = _Transport(ready_releases=[PIN, CURRENT])
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert not report["passed"]
    assert report["release_identity"]["matched_sessions"] == 1
    assert not report["release_identity"]["verified"]
    assert report["release_identity"]["configuration_digest"] is None
    assert transport.played == [("rt_1", 1)]
    assert sorted(transport.closed) == [
        "/api/v1/runtime/sessions/rt_1/end", "/api/v1/runtime/sessions/rt_2/end",
    ]


@pytest.mark.parametrize(
    "unexpected",
    [{"sample_rate": 8000}, {"format": "mulaw"}, {"channels": None}, {"channels": True}],
)
def test_incompatible_pinned_audio_ready_never_sends_pcm(
    bench_module, monkeypatch, capsys, unexpected,
):
    transport = _Transport(ready_format_overrides=unexpected)
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert not report["passed"] and not report["release_identity"]["verified"]
    assert report["release_identity"]["matched_sessions"] == 0
    assert not transport.played and len(transport.closed) == 2


def test_missing_sample_cannot_pass_even_when_turn_completed(bench_module, monkeypatch, capsys):
    transport = _Transport(missing_audio_on="rt_2")
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert report["completed"] == 2
    assert report["first_audio_samples"] == 1
    assert not report["passed"] and not report["release_identity"]["verified"]


def test_digest_change_invalidates_all_samples(bench_module, monkeypatch, capsys):
    transport = _Transport(digests=[DIGEST, "c" * 64])
    report = _run(bench_module, monkeypatch, capsys, transport)
    assert report["first_audio_samples"] == 2
    assert not report["passed"] and not report["release_identity"]["verified"]
    assert report["release_identity"]["configuration_digest"] is None


def test_missing_release_metadata_blocks_session_creation(bench_module, monkeypatch, capsys):
    transport = _Transport()
    report = _run(bench_module, monkeypatch, capsys, transport, release_id="rel-absent")
    assert not report["passed"] and not report["release_identity"]["verified"]
    assert not transport.session_requests and not transport.played


def test_existing_moving_published_mode_does_not_claim_release_evidence(
    bench_module, monkeypatch, capsys,
):
    transport = _Transport()
    report = _run(
        bench_module, monkeypatch, capsys, transport, release_id=None, published=True, calls=1,
    )
    assert transport.session_requests == [{"agent_id": AGENT, "preview": False}]
    assert report["passed"] and report["release_identity"] is None
    assert not transport.metadata_requests


@pytest.mark.parametrize("other_mode", ["--published", "--replay"])
def test_cli_refuses_conflicting_mode_before_any_io(monkeypatch, capsys, other_mode):
    monkeypatch.setattr(sys, "argv", [str(_SCRIPT), "--release-id", PIN, other_mode])
    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(_SCRIPT), run_name="__main__")
    assert raised.value.code == 2
    assert "uses a pinned preview" in capsys.readouterr().err
