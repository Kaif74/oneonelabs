// Only served by browser_audio_loopback.mjs over its private loopback server.
import { createPcmPlayer, startMicrophone } from "/audio-client.js";

const rate = 16_000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function overrideMedia(callback) {
  const media = navigator.mediaDevices;
  const original = Object.getOwnPropertyDescriptor(media, "getUserMedia");
  Object.defineProperty(media, "getUserMedia", { configurable: true, value: callback });
  return () => {
    if (original) Object.defineProperty(media, "getUserMedia", original);
    else delete media.getUserMedia;
  };
}

function generatedStream() {
  const context = new AudioContext({ sampleRate: rate });
  const sink = context.createMediaStreamDestination();
  const track = sink.stream.getAudioTracks()[0];
  return {
    context, destination: sink, stream: sink.stream, track,
    async close() {
      track.stop();
      await context.close();
    },
  };
}

async function happyPath() {
  const timeline = performance.now();
  const elapsed = () => Math.round(performance.now() - timeline);
  const outcome = {
    events: [], replyBytes: 0, syntheticMediaRequests: 0, nonzeroCapture: false,
    pcm16Mono16k: false, firstPcmReceivedMs: null, firstGraphProgressMs: null, drainedSamples: 0,
  };
  const source = generatedStream();
  const oscillator = source.context.createOscillator();
  let restore, capture, player, socket, timer;
  let completed = false;
  try {
    // Use a real browser-generated track, never the browser's native getUserMedia.
    restore = overrideMedia(async () => { outcome.syntheticMediaRequests++; return source.stream; });
    // The generated track is not connected to the physical speaker.
    oscillator.connect(source.destination);
    oscillator.start();
    player = createPcmPlayer(rate);
    player.resume();
    await source.context.resume();
    player.onProgress = (progress) => {
      if (progress.state === "playing" && progress.playedSamples > 0 && outcome.firstGraphProgressMs === null) {
        outcome.firstGraphProgressMs = elapsed();
      }
      if (progress.state === "drained") outcome.drainedSamples = progress.playedSamples;
    };

    let resolveReply, rejectReply;
    const reply = new Promise((resolve, reject) => { resolveReply = resolve; rejectReply = reject; });
    // The socket or timeout may fail while the microphone is still starting.
    void reply.catch(() => {});
    timer = setTimeout(() => rejectReply(new Error("No complete local PCM reply")), 7_000);
    socket = new WebSocket(`ws://${location.host}/wire`);
    socket.binaryType = "arraybuffer";
    socket.onerror = () => rejectReply(new Error("Local audio fixture socket failed"));
    socket.onclose = () => {
      if (!completed) rejectReply(new Error("Local fixture socket closed before drain"));
    };
    socket.onmessage = async ({ data }) => {
      try {
        if (typeof data !== "string") {
          outcome.firstPcmReceivedMs ??= elapsed();
          outcome.replyBytes += data.byteLength;
          player.play(data);
          return;
        }
        const event = JSON.parse(data);
        outcome.events.push(event.type);
        if (event.type === "audio.ready") {
          outcome.pcm16Mono16k = event.format === "pcm16" && event.channels === 1 && event.sample_rate === rate;
        } else if (event.type === "audio.started") {
          player.setSampleRate(event.sample_rate);
          player.beginReply(event.playback_id, "fixture");
        } else if (event.type === "audio.completed") {
          player.finish();
          await player.drained();
          completed = true;
          resolveReply();
        }
      } catch (error) {
        rejectReply(error);
      }
    };
    let sent = 0;
    capture = await startMicrophone((chunk) => {
      if (!outcome.pcm16Mono16k || socket.readyState !== WebSocket.OPEN || sent >= 8) return;
      sent++;
      outcome.nonzeroCapture ||= new Int16Array(chunk).some((value) => value !== 0);
      socket.send(chunk);
    }, rate);
    await reply;
    const diagnostics = player.diagnostics();
    outcome.player = diagnostics.player;
    outcome.deviceRate = diagnostics.deviceRate;
    outcome.resampling = diagnostics.resampling;
    capture.stop();
    capture = null;
    outcome.trackAfterStop = source.track.readyState;
    return outcome;
  } finally {
    clearTimeout(timer);
    capture?.stop();
    player?.close();
    socket?.close(1000);
    try { oscillator.stop(); } catch {}
    restore?.();
    await source.close();
  }
}

async function contextFailure() {
  const nativeAudio = window.AudioContext;
  const source = generatedStream();
  const restore = overrideMedia(async () => source.stream);
  const outcome = {};
  try {
    window.AudioContext = class {
      constructor() {
        throw new DOMException("Generated fixture context failure", "NotSupportedError");
      }
    };
    try {
      const unexpectedCapture = await startMicrophone(() => {});
      unexpectedCapture.stop();
    } catch (error) {
      outcome.error = error.name;
    }
    outcome.track = source.track.readyState;
    return outcome;
  } finally {
    window.AudioContext = nativeAudio;
    restore();
    await source.close();
  }
}

async function cancelBeforeMediaArrives() {
  const source = generatedStream();
  let returnMedia;
  const restore = overrideMedia(() => new Promise((resolve) => { returnMedia = resolve; }));
  const controller = new AbortController();
  const setup = startMicrophone(() => {}, rate, controller.signal).then(
    (capture) => { capture.stop(); return { error: null }; },
    (error) => ({ error: error.name })
  );
  try {
    controller.abort();
    const early = await Promise.race([setup, sleep(150).then(() => null)]);
    returnMedia?.(source.stream);
    const outcome = await setup;
    return { rejectedBeforeMedia: early?.error === "AbortError", error: outcome.error, track: source.track.readyState };
  } finally {
    returnMedia?.(source.stream);
    restore();
    await source.close();
  }
}

document.querySelector("button").onclick = async () => {
  const result = {};
  try {
    result.audio = await happyPath();
    result.contextFailure = await contextFailure();
    result.cancel = await cancelBeforeMediaArrives();
  } catch (error) {
    result.error = error instanceof Error ? error.message : "Fixture failed";
  }
  window.fixtureResult = result;
};
window.fixtureLoaded = true;
