"""Focused tests for the offline voice replay harness (Track A).

These tests validate the generated fixtures and the reproduction numbers. They
are deterministic and need only Node plus the real ``public/voice-playback.js``.
Results are SIMULATED/OFFLINE, never live-browser evidence.
"""

from __future__ import annotations

import hashlib
import wave
from pathlib import Path

import pytest
from voice_latency_fixture import (
    PRIOR_BASELINE_SILENCE_MS,
    baseline_by_delay,
    node_executable,
    run_replay,
    scenario_by_name,
)

pytestmark = pytest.mark.skipif(node_executable() is None, reason="Node.js is not installed")


@pytest.fixture(scope="module")
def full_report() -> dict:
    return run_replay("all")


def test_harness_labels_simulated_offline_evidence(full_report: dict) -> None:
    harness = full_report["harness"]
    assert harness["mode"] == "offline-node-vm"
    assert "SIMULATED/OFFLINE" in harness["label"]
    assert harness["worklet"] == "public/voice-playback.js"
    assert len(harness["worklet_sha256"]) == 64
    # The fixture uses the real worklet source, pinned by digest.
    worklet = Path(__file__).resolve().parents[2] / "public" / "voice-playback.js"
    assert hashlib.sha256(worklet.read_bytes()).hexdigest() == harness["worklet_sha256"]

    environment = full_report["environment"]
    assert environment["active_player"] == "worklet:voice-playback"
    assert "offline" in environment["browser"].lower()
    assert environment["concurrency"] == 1


def test_integrated_baseline_absorbs_small_offsets(full_report: dict) -> None:
    """The 50x20 ms @ 48 kHz baseline with offsets from packet 16.

    The pinned ``PRIOR_BASELINE_SILENCE_MS`` is the pre-Track-B worklet. Track B's
    jitter buffer absorbs the 50 ms offset entirely and reduces the larger
    offsets, so this asserts the integrated behavior against that reference.
    """
    by_delay = baseline_by_delay(full_report)
    assert set(by_delay) == set(PRIOR_BASELINE_SILENCE_MS)
    for delay in by_delay:
        assert by_delay[delay]["metrics"]["render_block_frames"] == 128

    # A 50 ms permanent offset is now absorbed: no gap, no underrun.
    assert by_delay[0]["metrics"]["inserted_silence_total_ms"] == 0
    assert by_delay[50]["metrics"]["inserted_silence_total_ms"] == 0
    assert by_delay[0]["metrics"]["underruns"] == 0
    assert by_delay[50]["metrics"]["underruns"] == 0

    # Longer offsets exceed the buffer but still improve on the prior worklet.
    for delay, prior in PRIOR_BASELINE_SILENCE_MS.items():
        if delay in (0, 50):
            continue
        measured = by_delay[delay]["metrics"]["inserted_silence_total_ms"]
        assert 0 < measured < prior, (delay, measured, prior)


def test_baseline_silence_grows_with_the_delivery_offset(full_report: dict) -> None:
    by_delay = baseline_by_delay(full_report)
    ordered = [by_delay[d]["metrics"]["inserted_silence_total_ms"] for d in (0, 50, 70, 100, 150)]
    assert ordered == sorted(ordered)
    assert ordered[0] == 0
    assert ordered[-1] > 0
    # 50 ms is inside the buffer; larger offsets exceed it and underrun.
    assert by_delay[50]["metrics"]["underruns"] == 0
    for delay in (70, 100, 150):
        assert by_delay[delay]["metrics"]["underruns"] >= 1


def test_replay_is_deterministic() -> None:
    first = run_replay("baseline")
    second = run_replay("baseline")
    assert first["harness"]["worklet_sha256"] == second["harness"]["worklet_sha256"]
    for left, right in zip(first["scenarios"], second["scenarios"], strict=True):
        assert left["name"] == right["name"]
        assert left["metrics"] == right["metrics"]
        assert left["fixture"]["arrivals_ms"] == right["fixture"]["arrivals_ms"]
        assert left["fixture"]["source_sha256"] == right["fixture"]["source_sha256"]


def test_seeded_jitter_differs_but_stays_within_the_buffer(full_report: dict) -> None:
    jitter = [s for s in full_report["scenarios"] if s["name"].startswith("jitter-seed-")]
    assert len(jitter) == 3
    schedules = {tuple(s["fixture"]["arrivals_ms"]) for s in jitter}
    assert len(schedules) == 3  # each seed produces a distinct arrival schedule
    for scenario in jitter:
        metrics = scenario["metrics"]
        # +-25 ms of jitter is absorbed by the 60 ms startup lead.
        assert metrics["underruns"] == 0
        assert metrics["inserted_silence_total_ms"] == 0
        assert metrics["waveform_equivalent"] is True


def test_stalls_exceed_the_buffer_and_insert_silence(full_report: dict) -> None:
    stalls = [s for s in full_report["scenarios"] if s["name"].startswith("stall-")]
    assert stalls
    for scenario in stalls:
        metrics = scenario["metrics"]
        assert metrics["underruns"] >= 1
        assert metrics["inserted_silence_total_ms"] > 0
        assert metrics["inserted_silence_longest_ms"] <= metrics["inserted_silence_total_ms"]


def test_fidelity_bytes_identical_and_waveforms_aligned(full_report: dict) -> None:
    fidelity = [s for s in full_report["scenarios"] if s["name"].startswith("fidelity-")]
    assert fidelity
    for scenario in fidelity:
        params = scenario["params"]
        metrics = scenario["metrics"]
        verification = scenario["verification"]
        # Same PCM at provider ingress and browser receive.
        assert verification["ingress_equals_receive"] is True
        assert verification["concatenated_bytes_before_resample_match"] is True
        # Rendered output equals the reference resample once inserted silence is
        # removed (here there is none).
        assert metrics["inserted_silence_total_ms"] == 0
        assert verification["rendered_equals_reference_waveform"] is True
        assert verification["rendered_waveform_sample_errors"] == 0
        assert metrics["lost_source_samples"] == 0
        assert metrics["repeated_source_samples"] == 0
        assert metrics["clipping_samples"] == 0
        # One second of source renders one second at the device rate.
        expected = round(
            params["packets"] * params["packet_ms"] / 1000 * params["device_rate_hz"]
        )
        assert metrics["rendered_samples"] == expected == metrics["ideal_samples"]


def test_intentional_speech_pause_is_not_an_underrun(full_report: dict) -> None:
    scenario = scenario_by_name(full_report, "fidelity-48k-to-48k")
    assert scenario["fixture"]["pauses_ms"] == [[240.0, 440.0]]
    metrics = scenario["metrics"]
    assert metrics["underruns"] == 0
    assert metrics["inserted_silence_total_ms"] == 0
    assert metrics["waveform_equivalent"] is True


def test_interruption_residual_is_bounded(full_report: dict) -> None:
    scenario = scenario_by_name(full_report, "interruption-stop-at-320ms")
    metrics = scenario["metrics"]
    assert metrics["stop_sent_ms"] == 322
    # Audio stops within one render quantum of the stop command.
    assert 0 <= metrics["interruption_residual_ms"] <= metrics["render_block_ms"] + 0.01
    # Queued audio is intentionally discarded, not lost to a defect.
    assert metrics["lost_source_samples"] == 0
    assert metrics["intentionally_discarded_source_samples"] > 0
    assert metrics["discarded_on_stop_samples"] > 0


def test_all_scenarios_complete_without_failed_turns(full_report: dict) -> None:
    for scenario in full_report["scenarios"]:
        metrics = scenario["metrics"]
        assert metrics["failed_turns"] == 0, scenario["name"]
        assert metrics["turn_completed"] is True, scenario["name"]
        assert metrics["failure_reasons"] == []
        assert metrics["first_audible_ms"] is not None
        assert metrics["non_finite_samples"] == 0


def test_emitted_audio_fixtures_are_valid_wavs(tmp_path: Path) -> None:
    report = run_replay("fidelity", emit_audio=tmp_path)
    for scenario in report["scenarios"]:
        name = scenario["name"]
        params = scenario["params"]
        source = tmp_path / f"{name}.source.wav"
        rendered = tmp_path / f"{name}.rendered.wav"
        reference = tmp_path / f"{name}.reference.wav"
        assert source.exists() and rendered.exists() and reference.exists()

        with wave.open(str(source), "rb") as wav:
            assert wav.getnchannels() == 1
            assert wav.getsampwidth() == 2
            assert wav.getframerate() == params["source_rate_hz"]
            assert wav.getnframes() == scenario["fixture"]["source_samples"]
            # The WAV payload is exactly the fixture PCM the report hashes.
            raw = wav.readframes(wav.getnframes())
        assert hashlib.sha256(raw).hexdigest() == scenario["fixture"]["source_sha256"]

        with wave.open(str(rendered), "rb") as wav:
            assert wav.getframerate() == params["device_rate_hz"]
            assert wav.getnframes() == scenario["metrics"]["rendered_samples"]
