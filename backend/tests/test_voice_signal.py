"""Signal-fidelity tests for the telephone (16 kHz -> 8 kHz) audio boundary.

All signals are synthetic.  ``numpy`` is a declared backend dependency and is
used only here to build a trusted offline reference conversion against which the
production ``PhoneAudioEncoder`` is compared.
"""

from __future__ import annotations

import math
import random

import numpy as np

from app.telephony_media import (
    _PHONE_LOW_PASS,
    PhoneAudioEncoder,
    mulaw_to_pcm16,
    pcm16_to_mulaw,
    resample_pcm16,
)

SAMPLE_RATE = 16000
PHONE_RATE = 8000
PHONE_CUTOFF_HZ = 3400


def _tone(freq: float, samples: int, amplitude: float = 12000) -> np.ndarray:
    t = np.arange(samples)
    values = amplitude * np.sin(2 * math.pi * freq * t / SAMPLE_RATE)
    return np.clip(np.round(values), -32768, 32767).astype(np.int16)


def _speech_like(samples: int) -> np.ndarray:
    """A stable low-frequency multitone, all inside the telephone passband."""
    t = np.arange(samples) / SAMPLE_RATE
    values = (
        0.5 * np.sin(2 * math.pi * 180 * t)
        + 0.3 * np.sin(2 * math.pi * 650 * t)
        + 0.22 * np.sin(2 * math.pi * 1500 * t)
        + 0.12 * np.sin(2 * math.pi * 2600 * t)
    )
    values *= 1 + 0.2 * np.sin(2 * math.pi * 3.1 * t)
    return np.clip(np.round(values * 9000), -32768, 32767).astype(np.int16)


def _decode(ulaw: bytes) -> np.ndarray:
    return np.frombuffer(mulaw_to_pcm16(ulaw, sample_rate=PHONE_RATE), dtype=np.int16).astype(float)


def _encode_all(pcm: np.ndarray) -> bytes:
    encoder = PhoneAudioEncoder()
    return encoder.encode(pcm.tobytes(), sample_rate=SAMPLE_RATE) + encoder.flush()


def _encode_split(pcm: np.ndarray, lengths: list[int]) -> bytes:
    encoder = PhoneAudioEncoder()
    out = bytearray()
    offset = 0
    index = 0
    while offset < len(pcm):
        length = lengths[index % len(lengths)]
        index += 1
        out += encoder.encode(pcm[offset : offset + length].tobytes(), sample_rate=SAMPLE_RATE)
        offset += length
    out += encoder.flush()
    return bytes(out)


def _filter_gain_db(freq: float) -> float:
    taps = np.array(_PHONE_LOW_PASS)
    omega = 2 * math.pi * freq / SAMPLE_RATE
    indices = np.arange(len(taps))
    return 20 * math.log10(abs(np.sum(taps * np.exp(-1j * omega * indices))) + 1e-12)


def _trusted_phone_reference(pcm: np.ndarray) -> np.ndarray:
    """High-quality offline 16 kHz -> 8 kHz phone conversion (Kaiser FIR)."""
    taps = 513
    cutoff = PHONE_CUTOFF_HZ / SAMPLE_RATE
    offsets = np.arange(taps) - taps // 2
    kernel = 2 * cutoff * np.sinc(2 * cutoff * offsets) * np.kaiser(taps, 8.0)
    kernel /= kernel.sum()
    filtered = np.convolve(pcm.astype(float), kernel, mode="same")[::2]
    referenced = np.clip(np.round(filtered), -32768, 32767).astype(np.int16)
    ulaw = pcm16_to_mulaw(referenced.tobytes(), sample_rate=PHONE_RATE)
    return _decode(ulaw)


def test_phone_filter_shape_is_sane() -> None:
    assert len(_PHONE_LOW_PASS) == 63
    assert abs(sum(_PHONE_LOW_PASS) - 1.0) < 1e-9
    # Flat across the telephone passband.
    for freq in (300, 1000, 2000, 3000):
        assert _filter_gain_db(freq) > -1.0, freq
    # The -6 dB point is the 3.4 kHz cutoff.
    assert -7.0 < _filter_gain_db(3400) < -5.0
    # Foldover above 4 kHz is pushed below the 16-bit noise floor.
    for freq in (4200, 4500, 5000, 6000, 8000):
        assert _filter_gain_db(freq) < -60.0, freq


def test_ulaw_codec_round_trip_stays_in_phone_band() -> None:
    assert mulaw_to_pcm16(b"\xff", sample_rate=PHONE_RATE) == b"\x00\x00"
    assert pcm16_to_mulaw(b"\x00\x00", sample_rate=PHONE_RATE) == b"\xff"
    samples = _tone(1000, 4000)
    encoded = pcm16_to_mulaw(samples.tobytes(), sample_rate=PHONE_RATE)
    restored = np.frombuffer(
        mulaw_to_pcm16(encoded, sample_rate=PHONE_RATE), dtype=np.int16
    )
    assert len(restored) == len(samples)
    # G.711 is lossy, but the correlation must stay very high.
    correlation = np.corrcoef(samples.astype(float), restored.astype(float))[0, 1]
    assert correlation > 0.99


def test_phone_encoder_is_split_invariant() -> None:
    pcm = _speech_like(20000)
    reference = _encode_all(pcm)
    lengths = [1, 2, 3, 7, 20, 159, 160, 161, 320, 321]
    random.Random(3).shuffle(lengths)
    assert _encode_split(pcm, lengths) == reference
    # Odd, prime and one-sample packets all reproduce the contiguous stream.
    assert _encode_split(pcm, [1]) == reference
    assert _encode_split(pcm, [17, 1, 4096]) == reference


def test_phone_encoder_flush_recovers_the_reply_tail() -> None:
    pcm = _tone(1000, 3200)
    encoder = PhoneAudioEncoder()
    body = encoder.encode(pcm.tobytes(), sample_rate=SAMPLE_RATE)
    tail = encoder.flush()

    assert len(body) == len(pcm) // 2
    assert 0 < len(tail) <= len(_PHONE_LOW_PASS) // 2 + 1
    # Flushing twice must not duplicate the tail.
    assert encoder.flush() == b""

    body_rms = np.sqrt(np.mean(_decode(body)[100:300] ** 2))
    tail_pcm = _decode(tail)
    assert np.sqrt(np.mean(tail_pcm[:8] ** 2)) > 0.5 * body_rms


def test_phone_encoder_reset_leaves_no_residual() -> None:
    pcm = _tone(1000, 3200)
    encoder = PhoneAudioEncoder()
    first = encoder.encode(pcm.tobytes(), sample_rate=SAMPLE_RATE)
    encoder.flush()
    encoder.reset()
    assert encoder.flush() == b""
    second = encoder.encode(pcm.tobytes(), sample_rate=SAMPLE_RATE)
    assert second == first == PhoneAudioEncoder().encode(pcm.tobytes(), sample_rate=SAMPLE_RATE)


def test_phone_band_speech_matches_trusted_offline_conversion() -> None:
    pcm = _speech_like(16000)
    ours = _decode(_encode_all(pcm))
    reference = _trusted_phone_reference(pcm)

    length = min(len(ours), len(reference))
    ours = ours[:length]
    reference = reference[:length]

    # Align the small group delay, then compare.  Both signals are G.711
    # encoded, so agreement is bounded by the codec, not by resampling error.
    best_lag, best_corr = 0, -2.0
    for lag in range(-40, 41):
        if lag >= 0:
            a, b = ours[lag:], reference[: length - lag]
        else:
            a, b = ours[: length + lag], reference[-lag:]
        if len(a) < 200:
            continue
        corr = np.corrcoef(a, b)[0, 1]
        if corr > best_corr:
            best_lag, best_corr = lag, corr
    lag = best_lag
    if lag >= 0:
        a, b = ours[lag:], reference[: length - lag]
    else:
        a, b = ours[: length + lag], reference[-lag:]

    snr_db = 10 * math.log10(np.var(b) / max(1e-9, np.var(a - b)))
    assert snr_db > 30.0, f"phone-band SNR vs reference was {snr_db:.1f} dB"
    rms_delta_db = abs(20 * math.log10(np.sqrt(np.mean(a**2)) / np.sqrt(np.mean(b**2))))
    assert rms_delta_db < 1.0, f"phone-band level differs by {rms_delta_db:.2f} dB"


def test_phone_filter_stops_aliasing_of_a_high_tone() -> None:
    # 4.2 kHz is out of band; if it is not filtered before decimation it folds
    # to 3.8 kHz inside the phone band.  Measure the steady state only: the
    # filter's start/end transients of an abruptly gated tone are broadband.
    pcm = _tone(4200, 8000, amplitude=16000)
    encoded = _encode_all(pcm)
    decoded = _decode(encoded)
    steady = decoded[400:-400]
    alias = np.sqrt(np.mean(steady**2))
    assert 20 * math.log10((alias + 1e-9) / (16000 / math.sqrt(2))) < -50.0


def test_phone_input_contract_is_fixed_at_16khz() -> None:
    # Identical rates must be byte-preserving, and the phone adapter always
    # consumes the pipeline's 16 kHz PCM16 regardless of any browser device rate.
    pcm = _tone(440, 1000)
    assert resample_pcm16(pcm.tobytes(), SAMPLE_RATE, SAMPLE_RATE) == pcm.tobytes()
    encoder = PhoneAudioEncoder()
    encoded = encoder.encode(pcm.tobytes(), sample_rate=SAMPLE_RATE)
    assert len(encoded) == len(pcm) // 2


def test_resample_pcm16_duration_is_stable() -> None:
    pcm = _tone(1000, 1600)
    up = resample_pcm16(pcm.tobytes(), SAMPLE_RATE, 48000)
    down = resample_pcm16(pcm.tobytes(), SAMPLE_RATE, PHONE_RATE)
    assert len(up) == len(pcm) * 3 * 2
    assert len(down) == len(pcm) // 2 * 2
