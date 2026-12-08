# Offline voice replay harness (Track A)

`scripts/replay_voice.mjs` is the shared reproduction fixture for the
voice-quality repair. It loads the **real** `public/voice-playback.js` inside a
Node `vm` context with a minimal `AudioWorkletProcessor` / `registerProcessor` /
`sampleRate` shim, feeds it a scripted packet-arrival schedule, and measures
what the worklet renders.

> **These results are SIMULATED / OFFLINE.** There is no browser, audio device
> or audio clock. Every JSON report carries
> `"label": "SIMULATED/OFFLINE …"`, `"mode": "offline-node-vm"`,
> `"active_player": "worklet:voice-playback"` and `"browser": "none (offline Node vm)"`.
> Never present them as live-browser evidence.

## One-command reproduction

```powershell
node scripts/replay_voice.mjs --scenario all
```

Equivalent through the Python benchmark entry point:

```powershell
backend/.venv/Scripts/python.exe scripts/benchmark_voice.py --replay all
```

Focused tests:

```powershell
cd backend
.venv/Scripts/python.exe -m pytest tests/test_voice_replay.py -q
```

## Options

| Flag | Meaning |
| --- | --- |
| `--scenario all\|baseline\|stalls\|jitter\|fidelity\|interruption` | Scenario group (default `all`) |
| `--delay MS` | Run a single baseline offset from packet 16 |
| `--source-rate HZ` / `--device-rate HZ` | Override the 48 kHz defaults |
| `--render-block FRAMES` | Override the 128-frame render quantum |
| `--emit-audio DIR` | Write `*.source.wav`, `*.rendered.wav`, `*.reference.wav` fixtures |
| `--json` / `--out PATH` | Machine-readable report |

## What is measured

Per scenario the report contains:

* **first render / first audible** output in ms,
* **longest and total inserted silence** (data-backed vs zero-filled render
  samples, so a silent *source* pause is not an underrun),
* **underruns**, **clipping**, non-finite samples,
* **lost / repeated source samples** (FIFO consumption accounting),
* **failed turns** and the reason the turn failed (if any),
* **waveform equivalence** after removing inserted silence, compared with an
  exact linear-interpolation reference of the source,
* for the interruption scenario: **stop residual** and discarded queued audio.

Fidelity scenarios additionally verify that provider-ingress bytes equal
browser-receive bytes (`ingress_equals_receive`) and that the rendered waveform
equals the reference (`rendered_equals_reference_waveform`).

The report always records sample rate, render block size/timing, active player,
browser, provider model, network profile and concurrency.

## Baseline (offline reproduction)

50 packets × 20 ms at 48 kHz; a permanent delivery offset applied from packet 16
to the end of the reply. Values are total inserted silence in ms.

| Delay | Prior audit sim | This harness | Δ |
| --- | --- | --- | --- |
| 0 ms | 0.0 | 0.0 | 0.0 |
| 50 ms | 70.7 | 72.0 | +1.3 |
| 70 ms | 92.0 | 90.7 | −1.3 |
| 100 ms | 121.3 | 120.0 | −1.3 |
| 150 ms | 172.0 | 170.7 | −1.3 |

Differences are at most half a render block (128 / 48000 = 2.667 ms); the
harness measures in whole render quanta.

## Notes for other tracks

* The harness uses the live `public/voice-playback.js`; it will pick up player
  changes automatically. Drain detection is state-based, so added
  `playback.progress` messages do not confuse it.
* Track F's `public/voice-resampler.js` does not exist at this checkpoint; the
  worklet's own linear interpolation is what is exercised today.
* `voice_latency_fixture.py` exposes `run_replay(...)` for reuse.
