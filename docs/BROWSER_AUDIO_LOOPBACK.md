# Optional local Chromium audio loopback

This is **synthetic browser evidence**. It exercises the repository's actual
`src/lib/audio-client.ts` and capture, playback, and resampler worklets in a
fresh headless Chromium profile. The verdict verifies real PCM capture and
an active playback worklet, but does not assert which capture path or
resampler implementation the browser used. It does not open the OneOne app or use an
account, external provider, microphone, speaker output, phone call, or WebRTC.
The localhost server sends fake protocol events and PCM; it is not the OneOne
backend. For deterministic virtual-clock replay, see
[the separate offline harness](VOICE_REPLAY_HARNESS.md).

## Run

Use an existing trusted Chromium executable, Node with built-in WebSocket
support (Node 22+), and this repo's already-installed TypeScript and Next.js
packages. No browser package, download, or CI change is required. The runner
uses the WebSocket server bundled with the locked Next.js package.

```bash
CHROMIUM_BIN=/absolute/path/to/chromium node scripts/browser_audio_loopback.mjs
```

Chromium uses its normal sandbox by default. Add `--no-sandbox` only when
testing inside a disposable, already-isolated container that cannot run the
Chromium sandbox. Never point this at an existing browser profile.

The script binds ephemeral ports on `127.0.0.1` only, uses a throwaway profile,
disables physical microphone permission and browser output, and routes
non-loopback browser HTTP through a local non-forwarding proxy. The page
replaces media acquisition with an oscillator-generated, in-browser
MediaStream. All frames are synthetic. The browser inherits only selected system,
loader, and locale settings, not arbitrary application environment variables.
The report contains no recordings, waveform data, secrets, or transcripts.

Exit codes: **0** synthetic pass; **1** failed or inconclusive; **2** invalid
invocation; **77** missing optional tool (**SKIP**, not a pass). The automated
opt-in wrapper is:

```bash
CHROMIUM_BIN=/absolute/path/to/chromium node --test tests/browser-audio-loopback.test.mjs
```

The runner gives all browser startup and fixture interaction a shared 24-second
deadline. Timeout or caught SIGINT/SIGTERM closes the local server and the
disposable browser, then removes its profile. POSIX cleanup signals the isolated
Chromium process group, with a bounded grace period before force kill. A hard
kill or host failure can always prevent cleanup. The test wrapper leaves extra
time for teardown.

The test-runner wrapper skips the browser case without `CHROMIUM_BIN`. Set
`ONEONE_BROWSER_LOOPBACK_ALLOW_NO_SANDBOX=1` only in the same disposable
container case described above. No browser job is added to CI.

## What a pass means

- The native browser WebSocket receives the fixture's `audio.ready` declaring
  mono PCM16 at 16 kHz. The actual capture path sends nonzero 1,024-byte binary
  frames (512 samples, 32 ms at 16 kHz).
- The localhost socket sends a 6,400-byte synthetic PCM reply delimited by
  `audio.started` and `audio.completed`. The actual playback worklet reports
  positive graph progress and a drain of 3,200 source samples. Ordinary stop
  ends the generated track and closes the WebSocket normally.
- If context construction fails after media is acquired, the generated track
  is stopped before fixture teardown. Canceling pending capture rejects before
  the delayed generated stream arrives and stops its track when delivered.
  Older checkouts without cleanup or cancel support are expected to fail, even
  if their happy paths pass.

`firstPcmReceivedMs` and `firstGraphProgressMs` are local browser observations
from the fixture button: the first reply bytes arrived, and the first
positive playback worklet progress report arrived, respectively. The latter
is **not** the first audible sample or exact first render. It includes time
to report progress. Neither number is a production latency benchmark.

An ordinary pass does not qualify native permission prompts, the React Preview
screen, cross-browser behavior (including Firefox and Safari), backend
readiness, physical output, live providers, telephony, or production load.
