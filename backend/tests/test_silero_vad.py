"""Silero VAD gate transitions and bundled-model loading."""

from __future__ import annotations

from app.silero_vad import SileroGate, build_silero_gate


class FakeVad:
    def __init__(self, probabilities: list[float]) -> None:
        self._probabilities = iter(probabilities)
        self.resets = 0

    def probability(self, samples) -> float:  # noqa: ANN001 - test double
        return next(self._probabilities)

    def reset(self) -> None:
        self.resets += 1


def _windows(count: int) -> bytes:
    return b"\x00\x00" * (512 * count)


def test_gate_emits_one_start_and_one_end() -> None:
    gate = SileroGate(
        FakeVad([0.9, 0.9, 0.9, 0.1, 0.1, 0.1, 0.1]),
        threshold=0.5,
        min_speech_ms=64,
        min_silence_ms=96,
    )
    assert gate.push(_windows(1)) is None
    assert gate.push(_windows(1)) == "start"
    assert gate.push(_windows(1)) is None
    assert gate.push(_windows(3)) == "end"


def test_gate_does_not_end_without_prior_speech() -> None:
    gate = SileroGate(
        FakeVad([0.1, 0.1, 0.1, 0.1]),
        threshold=0.5,
        min_speech_ms=64,
        min_silence_ms=96,
    )
    assert gate.push(_windows(4)) is None
    assert gate._active is False  # noqa: SLF001 - asserting internal state


def test_bundled_silero_model_loads() -> None:
    gate = build_silero_gate()
    assert gate is not None
    # Eight windows of digital silence should not open the gate.
    assert gate.push(_windows(8)) is None