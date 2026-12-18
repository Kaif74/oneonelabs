# Optional Browser Transport Comparison

Run an offline, paired Chromium fixture from the repository root:

```sh
CHROMIUM_BIN=/absolute/path/to/chromium \
PYTHON_BIN=/absolute/path/to/python \
node scripts/browser_transport_compare.mjs --pairs=3
```

Prerequisites: the existing frontend dependencies, a Node version with the built-in WebSocket client, Chromium, FFmpeg built with the `flite` filter, and Python with `aiortc==1.17.2`. The fixture never installs anything. `PYTHON_BIN` defaults to `python3`; an already-created environment from the WebRTC pilot can supply this dependency. Use `--no-sandbox` only in an already-isolated, disposable container that cannot run Chromium's own sandbox.

## What the two arms share

- One locally synthesized fictional reply. Both responders consume the exact same 48 kHz mono PCM16 bytes. The output includes their SHA-256 so that different FFmpeg builds are not silently assumed to generate the same waveform.
- One browser and one 48 kHz render meter. The WebSocket arm paces 20 ms PCM chunks through the repository’s `voice-playback.js` worklet at device rate. The WebRTC arm receives an Opus track from a loopback `aiortc` peer. No network shaping is applied. Alternating the trial order reduces first-run bias; connections are established before timing starts.
- An explicit interrupt control roughly 340 ms after first rendered speech. WebSocket stops its paced producer and clears the local queue when the interrupt is acknowledged. WebRTC stops producing speech and lets buffered audio settle. This compares those two playback designs, not merely network transport.

The runner reports every trial, including `requestToRenderedSpeechMs` (reply request to the first above-threshold render window), `commandToLastActiveRenderMs` (interrupt command to the end of the final above-threshold window, clipped at zero), and `observedQuietTailMs`. The meter uses 20 ms RMS windows. A measurement needs audible-energy evidence before the command, acknowledgment, and at least 160 ms of quiet render before the trial ends. WebRTC additionally requires received Opus RTP and a selected UDP peer on `127.0.0.1`. A zero tail means no above-threshold window after the command at this resolution, not instant physical silence.

The page is disposable, bound to the loopback interface, and has microphone permission disabled. It creates no authenticated preview, uses no real mic or device speaker, calls no vendor, and connects to no STUN or TURN service. There is no app or default transport change.

## Interpreting a result

`status: "measured"` means both arms completed and passed the fixture checks, **not** that either transport won or met a latency target. A failed or incomplete trial is exit 1. A missing local prerequisite is exit 77, not a pass. CLI misuse is exit 2.

This is a **downlink and scripted interrupt** check; it does not exercise caller audio capture, speech-based barge-in, a real second turn, WebSocket resampling, Pipecat, OneOne’s authenticated application path, physical speaker latency, or an impaired network, relay, mobile device, or live voice provider. For a release decision, run a later same-speech end-to-end test using real second turns and interruption handling on both application paths, with matched clean and impaired network profiles.
