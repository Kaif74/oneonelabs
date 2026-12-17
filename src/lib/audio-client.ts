"use client";

/**
 * Minimal browser audio helpers for the preview: microphone capture as mono
 * PCM16 at 16 kHz, and queued playback of PCM16 chunks from the runtime.
 */

export interface MicrophoneCapture {
  stop: () => void;
}

function floatToPcm16(samples: Float32Array): Int16Array {
  const pcm = new Int16Array(samples.length);
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, samples[index]));
    pcm[index] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return pcm;
}

function resample(samples: Float32Array, from: number, to: number): Float32Array {
  if (from === to) return samples;
  const ratio = from / to;
  const length = Math.max(1, Math.floor(samples.length / ratio));
  const output = new Float32Array(length);
  for (let index = 0; index < length; index += 1) {
    const position = index * ratio;
    const lower = Math.floor(position);
    const upper = Math.min(lower + 1, samples.length - 1);
    const fraction = position - lower;
    output[index] = samples[lower] * (1 - fraction) + samples[upper] * fraction;
  }
  return output;
}

function createContext(sampleRate: number): AudioContext {
  try {
    return new AudioContext({ sampleRate });
  } catch {
    return new AudioContext();
  }
}

/**
 * Output context for the reply player. Rendered at the device's native rate so
 * Web Audio resamples our 16 kHz buffers; forcing a non-native context rate can
 * leave some output devices silent even though the graph is running.
 */
function createOutputContext(bufferRate: number): AudioContext {
  try {
    return new AudioContext();
  } catch {
    return createContext(bufferRate);
  }
}

function untilAborted<T>(pending: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return pending;
  return new Promise((resolve, reject) => {
    const abort = () => reject(signal.reason);
    pending.then(
      (value) => { signal.removeEventListener("abort", abort); resolve(value); },
      (error) => { signal.removeEventListener("abort", abort); reject(error); },
    );
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  });
}

export async function startMicrophone(
  onChunk: (chunk: ArrayBuffer) => void,
  sampleRate = 16000,
  signal?: AbortSignal,
): Promise<MicrophoneCapture> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("Microphone capture is not available in this browser.");
  }
  signal?.throwIfAborted();

  let stream: MediaStream | undefined;
  let context: AudioContext | undefined;
  let source: MediaStreamAudioSourceNode | undefined;
  let capture: AudioWorkletNode | undefined;
  let processor: ScriptProcessorNode | undefined;
  let mute: GainNode | undefined;
  let stopped = false;

  function clearGraph() {
    if (capture) {
      capture.port.onmessage = null;
      capture.port.close();
    }
    if (processor) processor.onaudioprocess = null;
    source?.disconnect();
    capture?.disconnect();
    processor?.disconnect();
    mute?.disconnect();
    source = capture = processor = mute = undefined;
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    signal?.removeEventListener("abort", stop);
    try {
      clearGraph();
    } finally {
      stream?.getTracks().forEach((track) => track.stop());
      if (context) void context.close().catch(() => undefined);
    }
  }

  signal?.addEventListener("abort", stop, { once: true });
  try {
    // Browsers cannot cancel their native permission prompt. If it returns
    // after cancellation, release the newly returned tracks before building
    // any audio graph (or allowing them to reach another preview attempt).
    const media = await untilAborted(navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    }).then((value) => {
      if (stopped) {
        value.getTracks().forEach((track) => track.stop());
        throw signal?.reason ?? new DOMException("Microphone setup canceled", "AbortError");
      }
      stream = value;
      return value;
    }), signal);
    signal?.throwIfAborted();

    const audioContext = createContext(sampleRate);
    context = audioContext;
    await untilAborted(audioContext.resume(), signal);
    signal?.throwIfAborted();
    if (audioContext.state !== "running") throw new Error("The browser did not enable microphone audio.");
    if (audioContext.audioWorklet && audioContext.sampleRate === sampleRate) {
      try {
        await untilAborted(audioContext.audioWorklet.addModule("/voice-capture.js"), signal);
        signal?.throwIfAborted();
        capture = new AudioWorkletNode(audioContext, "voice-capture");
        source = audioContext.createMediaStreamSource(media);
        capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
          if (!stopped) onChunk(event.data);
        };
        source.connect(capture);
        // The worklet's output is silent. Connecting keeps capture rendering.
        capture.connect(audioContext.destination);
        return { stop };
      } catch {
        signal?.throwIfAborted();
        clearGraph();
        // Some embedded browsers expose audioWorklet but cannot load modules.
      }
    }

    source = audioContext.createMediaStreamSource(media);
    processor = audioContext.createScriptProcessor(audioContext.sampleRate === sampleRate ? 512 : 2048, 1, 1);
    mute = audioContext.createGain();
    mute.gain.value = 0;
    processor.onaudioprocess = (event) => {
      if (stopped || audioContext.state !== "running") return;
      const input = event.inputBuffer.getChannelData(0);
      const prepared = audioContext.sampleRate === sampleRate ? input : resample(input, audioContext.sampleRate, sampleRate);
      onChunk(floatToPcm16(prepared).buffer as ArrayBuffer);
    };

    source.connect(processor);
    processor.connect(mute);
    mute.connect(audioContext.destination);
    return { stop };
  } catch (error) {
    stop();
    throw error;
  }
}

export type PlaybackState = "playing" | "drained" | "stopped";

/** One `playback.progress` report for a single spoken reply. */
export interface PlaybackProgress {
  state: PlaybackState;
  playbackId: string | null;
  playedSamples: number;
  first: boolean;
}

/** A bounded-queue drop; the player skips forward to recover. */
export interface PlaybackOverrun {
  playbackId: string | null;
  droppedSamples: number;
  queuedSeconds: number;
}

export type PlaybackTimingSource = "aligned" | "proxy";

export interface PlaybackDiagnostics {
  player: "worklet" | "buffer" | "pending";
  deviceRate: number;
  sourceRate: number;
  overruns: number;
  /** Conversion path selected for this reply; local-only, not a wire metric. */
  resampling: "band-limited" | "linear" | "device-rate" | "browser" | "pending";
  /** Render stalls for the current reply. */
  underruns: number;
  /** Summed stalled duration for the current reply, in milliseconds. */
  underrunMs: number;
  /** Source samples still queued when the reply drained or stopped. */
  queueDepthSamples: number;
  /** `performance.now() - audioClock*1000`, or null when unmeasurable. */
  clockOffsetMs: number | null;
  timingSource: PlaybackTimingSource;
}

/**
 * One bounded, terminal summary per spoken reply. It carries only enumerated
 * values, IDs and counts - never browser text - and is advisory: a slow or
 * absent summary must never block teardown.
 */
export interface PlaybackSummary {
  playbackId: string;
  turnId: string | null;
  status: "drained" | "stopped";
  engine: "worklet" | "buffer";
  sampleRate: number;
  firstRenderMs: number;
  engineSeconds: number;
  underruns: number;
  underrunMs: number;
  droppedSamples: number;
  queueDepthSamples: number;
  timingSource: PlaybackTimingSource;
  /** Always null until a validated local speech-end reference exists. */
  captureEndMs: number | null;
}

export interface PcmPlayer {
  setSampleRate: (rate: number) => void;
  play: (chunk: ArrayBuffer) => void;
  finish: () => void;
  stop: () => void;
  close: () => void;
  resume: () => Promise<boolean>;
  isRunning: () => boolean;
  /** Resolves when every scheduled chunk has played or been stopped. */
  drained: () => Promise<void>;
  /** Open a new spoken reply so progress is reported against its playback id. */
  beginReply: (playbackId: string | null, turnId?: string | null) => void;
  diagnostics: () => PlaybackDiagnostics;
  onProgress?: (progress: PlaybackProgress) => void;
  onOverrun?: (overrun: PlaybackOverrun) => void;
  onSummary?: (summary: PlaybackSummary) => void;
}

/** F's resampler contract from public/voice-resampler.js. */
export interface VoiceResamplerInstance {
  process(
    input: Int16Array,
    output: Float32Array,
    final: boolean
  ): { consumed: number; written: number; drained: number };
  reset(): void;
}

export type VoiceResamplerCtor = new (
  sourceRate: number,
  deviceRate: number
) => VoiceResamplerInstance;

export interface PcmPlayerOptions {
  /** Test seam: overrides the dynamic /voice-resampler.js loader. */
  loadResampler?: () => Promise<VoiceResamplerCtor | null>;
  /** How long the first frames wait for the worklet to load. */
  workletLoadBoundMs?: number;
  /** Test seam: monotonic wall clock; defaults to `performance.now()`. */
  now?: () => number;
  /** Test seam: audio clock in seconds; defaults to `context.currentTime`. */
  audioClock?: () => number | null;
  /** Max drift between two offset samples for a stable ("aligned") clock. */
  clockStabilityMs?: number;
}

const INITIAL_PLAYBACK_LEAD = 0.07;
const MAX_PLAYBACK_LEAD = 0.12;
const PLAYBACK_LEAD_DECREASE = 0.01;
const WORKLET_LOAD_BOUND_MS = 250;
const MAX_PENDING_SECONDS = 2;
const CLOCK_STABILITY_MS = 25;

interface QueuedChunk {
  chunk: ArrayBuffer;
  rate: number;
}

interface WorkletMessage {
  type: "progress" | "overrun" | "underrun";
  state?: PlaybackState;
  playbackId?: string | null;
  playedSamples?: number;
  first?: boolean;
  renderTimeSeconds?: number;
  revision?: number;
  droppedSamples?: number;
  queuedSeconds?: number;
  underrunMs?: number;
  queueDepthSamples?: number;
}

let resamplerModule: Promise<VoiceResamplerCtor | null> | null = null;

function loadResamplerModule(): Promise<VoiceResamplerCtor | null> {
  if (!resamplerModule) {
    resamplerModule = Promise.resolve().then(async () => {
      try {
        // The public asset registers a constructor in this realm. Import
        // its fixed same-origin URL natively: no eval or CSP relaxation.
        const url = "/voice-resampler.js";
        await import(/* webpackIgnore: true */ url);
        const candidate = (globalThis as { VoiceResampler?: unknown }).VoiceResampler;
        if (typeof candidate !== "function" ||
            typeof candidate.prototype?.process !== "function" ||
            typeof candidate.prototype?.reset !== "function") return null;
        return candidate as VoiceResamplerCtor;
      } catch {
        return null;
      }
    });
  }
  return resamplerModule;
}

function concatenateI16(first: Int16Array, second: Int16Array): Int16Array {
  if (first.length === 0) return second;
  if (second.length === 0) return first;
  const output = new Int16Array(first.length + second.length);
  output.set(first, 0);
  output.set(second, first.length);
  return output;
}

function concatenateF32(parts: Float32Array[]): Float32Array | undefined {
  if (parts.length === 0) return undefined;
  let length = 0;
  for (const part of parts) length += part.length;
  const output = new Float32Array(length);
  let offset = 0;
  for (const part of parts) {
    output.set(part, offset);
    offset += part.length;
  }
  return output;
}

/**
 * Drives F's VoiceResampler over streamed Int16 input, retaining whatever the
 * module does not consume so callers can flush it with empty input later.
 * @internal
 */
export class ResamplerBridge {
  private readonly ctor: VoiceResamplerCtor;
  private readonly deviceRate: number;
  private sourceRate: number;
  private resampler: VoiceResamplerInstance;
  private tail = new Int16Array(0);

  constructor(ctor: VoiceResamplerCtor, sourceRate: number, deviceRate: number) {
    this.ctor = ctor;
    this.sourceRate = sourceRate;
    this.deviceRate = deviceRate;
    this.resampler = new ctor(sourceRate, deviceRate);
  }

  get rate(): number {
    return this.sourceRate;
  }

  setSourceRate(rate: number): void {
    if (rate === this.sourceRate) return;
    this.sourceRate = rate;
    this.resampler = new this.ctor(rate, this.deviceRate);
    this.tail = new Int16Array(0);
  }

  push(input: Int16Array): Float32Array | undefined {
    return this.run(input, false);
  }

  flush(): Float32Array | undefined {
    const tail = this.tail;
    this.tail = new Int16Array(0);
    return this.run(tail, true);
  }

  reset(): void {
    this.resampler.reset();
    this.tail = new Int16Array(0);
  }

  private run(input: Int16Array, final: boolean): Float32Array | undefined {
    const source =
      !final && this.tail.length > 0 ? concatenateI16(this.tail, input) : input;
    this.tail = new Int16Array(0);
    const parts: Float32Array[] = [];
    let position = 0;
    for (let guard = 0; guard < 1024; guard += 1) {
      const remaining = source.subarray(position);
      const capacity =
        Math.ceil(Math.max(remaining.length, 1) * (this.deviceRate / this.sourceRate)) + 64;
      const output = new Float32Array(capacity);
      const result = this.resampler.process(remaining, output, final);
      if (result.written > 0) parts.push(output.subarray(0, result.written));
      position += result.consumed;
      if (position >= source.length && (!final || result.drained)) break;
      if (result.consumed === 0 && result.written === 0) break;
    }
    if (position < source.length) this.tail = source.slice(position);
    return concatenateF32(parts);
  }
}

export function createPcmPlayer(
  sampleRate = 16000,
  options: PcmPlayerOptions = {}
): PcmPlayer {
  const context = createOutputContext(sampleRate);
  const deviceRate = context.sampleRate || sampleRate;
  const loadBound = options.workletLoadBoundMs ?? WORKLET_LOAD_BOUND_MS;
  const nowFn = options.now ?? (() => performance.now());
  const clockFn = options.audioClock ?? (() => context.currentTime);
  const clockStabilityMs = options.clockStabilityMs ?? CLOCK_STABILITY_MS;
  const sources = new Set<AudioBufferSourceNode>();
  const bufferTiming = new Map<AudioBufferSourceNode, { start: number; samples: number; rate: number; epoch: number }>();
  const pending: QueuedChunk[] = [];
  let drainWaiters: Array<() => void> = [];
  let nextStart = context.currentTime;
  let playbackLead = INITIAL_PLAYBACK_LEAD;
  let receiving = false;
  let underrun = false;
  let worklet: AudioWorkletNode | undefined;
  let mode: "pending" | "worklet" | "buffer" = context.audioWorklet ? "pending" : "buffer";
  let closed = false;
  let revision = 0;
  let pendingRevision = 0;
  let workletPending = false;
  let playbackId: string | null = null;
  let overruns = 0;
  let pendingSamples = 0;
  let loadTimer: number | undefined;
  let finished = false;
  let replyActive = false;
  let replyReportedPlaying = false;
  let replyScheduledSamples = 0;
  let replyPlayedSamples = 0;
  let replyEpoch = 0;
  let resamplerCtor: VoiceResamplerCtor | null = null;
  let bridge: ResamplerBridge | null = null;
  let replyResampler: VoiceResamplerCtor | null | undefined;
  let resampling: PlaybackDiagnostics["resampling"] = "pending";
  // Player diagnostics for the current reply.
  let replyUnderruns = 0;
  let replyUnderrunMs = 0;
  let replyQueueDepthSamples = 0;
  // A stable `performance.now()`↔audio-clock offset needs two close samples.
  let offsetAtCreate: number | null = measureClockOffset();
  let offsetAtFirstRender: number | null = null;
  // Terminal summary bookkeeping for the current reply.
  let replyTurnId: string | null = null;
  let replyStartedAtMs: number | null = null;
  let replyFirstRenderAtMs: number | null = null;
  let replyDroppedSamples = 0;
  let replySummarySent = false;

  const player: PcmPlayer = {
    onProgress: undefined,
    onOverrun: undefined,
    onSummary: undefined,
    setSampleRate(rate) {
      sampleRate = rate;
    },
    play,
    finish,
    stop,
    close,
    async resume() {
      if (closed) return false;
      try {
        await context.resume();
        return context.state === "running";
      } catch {
        return false;
      }
    },
    isRunning: () => context.state === "running",
    drained() {
      if (sources.size === 0 && !workletPending) return Promise.resolve();
      return new Promise<void>((resolve) => drainWaiters.push(resolve));
    },
    beginReply,
    diagnostics() {
      const timingSource: PlaybackTimingSource =
        offsetAtCreate !== null &&
        offsetAtFirstRender !== null &&
        Math.abs(offsetAtFirstRender - offsetAtCreate) <= clockStabilityMs
          ? "aligned"
          : "proxy";
      return {
        player: mode,
        resampling: mode === "buffer" ? "browser" : resampling,
        deviceRate,
        sourceRate: sampleRate,
        overruns,
        underruns: replyUnderruns,
        underrunMs: replyUnderrunMs,
        queueDepthSamples: replyQueueDepthSamples,
        clockOffsetMs: timingSource === "aligned" ? offsetAtFirstRender : null,
        timingSource,
      };
    },
  };

  function settleDrain() {
    if (sources.size > 0 || workletPending) return;
    const waiters = drainWaiters;
    drainWaiters = [];
    for (const resolve of waiters) resolve();
  }

  function clearLoadTimer() {
    if (loadTimer !== undefined) {
      window.clearTimeout(loadTimer);
      loadTimer = undefined;
    }
  }

  function emitOverrun(droppedSamples: number, queuedSeconds: number) {
    overruns += 1;
    replyDroppedSamples += Math.max(0, droppedSamples);
    player.onOverrun?.({ playbackId, droppedSamples, queuedSeconds });
  }

  function measureClockOffset(): number | null {
    const wall = nowFn();
    const clock = clockFn();
    if (typeof wall !== "number" || !Number.isFinite(wall)) return null;
    if (typeof clock !== "number" || !Number.isFinite(clock)) return null;
    return wall - clock * 1000;
  }

  // Sample the clock offset once when this reply first produces audio.
  function noteFirstRender(renderTimeSeconds?: number) {
    if (replyFirstRenderAtMs !== null) return;
    offsetAtFirstRender = measureClockOffset();
    const observedAt = nowFn();
    const aligned = offsetAtCreate !== null && offsetAtFirstRender !== null &&
      Math.abs(offsetAtFirstRender - offsetAtCreate) <= clockStabilityMs;
    // If clocks cannot be aligned, message receipt is a proxy, never enqueue time.
    replyFirstRenderAtMs = aligned && offsetAtFirstRender !== null &&
      renderTimeSeconds !== undefined && Number.isFinite(renderTimeSeconds)
        ? Math.min(observedAt, renderTimeSeconds * 1000 + offsetAtFirstRender)
        : observedAt;
  }

  // Build and emit the reply's single terminal summary. Idempotent per reply.
  function emitSummary(status: "drained" | "stopped") {
    if (replySummarySent || replyStartedAtMs === null) return;
    replySummarySent = true;
    const diag = player.diagnostics();
    const summary: PlaybackSummary = {
      playbackId: playbackId ?? "",
      turnId: replyTurnId,
      status,
      engine: mode === "worklet" ? "worklet" : "buffer",
      sampleRate,
      firstRenderMs:
        replyFirstRenderAtMs !== null ? Math.max(0, replyFirstRenderAtMs - replyStartedAtMs) : 0,
      engineSeconds: Math.max(0, nowFn() - replyStartedAtMs) / 1000,
      underruns: replyUnderruns,
      underrunMs: replyUnderrunMs,
      droppedSamples: replyDroppedSamples,
      queueDepthSamples: replyQueueDepthSamples,
      timingSource: diag.timingSource,
      captureEndMs: null,
    };
    player.onSummary?.(summary);
  }

  function beginReply(id: string | null, turnId: string | null = null) {
    playbackId = id;
    finished = false;
    replyActive = true;
    replyReportedPlaying = false;
    replyScheduledSamples = 0;
    replyPlayedSamples = 0;
    replyEpoch += 1;
    replyUnderruns = 0;
    replyUnderrunMs = 0;
    replyQueueDepthSamples = 0;
    offsetAtFirstRender = null;
    replyTurnId = turnId;
    replyStartedAtMs = nowFn();
    replyFirstRenderAtMs = null;
    replyDroppedSamples = 0;
    replySummarySent = false;
    bridge?.reset();
    replyResampler = undefined;
    resampling = "pending";
    pending.length = 0;
    pendingSamples = 0;
    if (mode === "worklet" && worklet) {
      worklet.port.postMessage({ type: "begin", playbackId: id, sourceRate: sampleRate });
    }
  }

  function play(chunk: ArrayBuffer) {
    if (chunk.byteLength < 2) return;
    if (context.state === "suspended") void player.resume();
    if (mode === "worklet") {
      routeToWorklet(chunk, sampleRate);
    } else if (mode === "buffer") {
      scheduleBuffer(chunk);
    } else {
      preservePending(chunk);
    }
  }

  // Preserve the opening frames while the worklet initializes so the first
  // syllable is not lost; fall back if the module never loads.
  function preservePending(chunk: ArrayBuffer) {
    pending.push({ chunk, rate: sampleRate });
    pendingSamples += chunk.byteLength / 2;
    const cap = MAX_PENDING_SECONDS * sampleRate;
    while (pendingSamples > cap && pending.length > 1) {
      const dropped = pending.shift();
      if (!dropped) break;
      const samples = dropped.chunk.byteLength / 2;
      pendingSamples -= samples;
      emitOverrun(samples, pendingSamples / sampleRate);
    }
    if (loadTimer === undefined) {
      loadTimer = window.setTimeout(() => {
        loadTimer = undefined;
        useFallback();
      }, loadBound);
    }
  }

  function flushPending() {
    const queued = pending.splice(0, pending.length);
    pendingSamples = 0;
    for (const item of queued) {
      if (mode === "worklet") routeToWorklet(item.chunk, item.rate);
      else scheduleBuffer(item.chunk);
    }
  }

  function routeToWorklet(chunk: ArrayBuffer, rate: number) {
    if (!worklet) return;
    const usable = chunk.byteLength - (chunk.byteLength % 2);
    // Never change converters half way through a reply when an optional
    // module arrives late. The next reply may use the newly loaded module.
    if (replyResampler === undefined) replyResampler = resamplerCtor;
    if (replyResampler && usable >= 2 && rate !== deviceRate) {
      resampling = "band-limited";
      if (!bridge || bridge.rate !== rate) {
        bridge = new ResamplerBridge(replyResampler, rate, deviceRate);
      }
      const output = bridge.push(new Int16Array(chunk, 0, usable / 2));
      if (output && output.length) postFloat(output);
      return;
    }
    resampling = rate === deviceRate ? "device-rate" : "linear";
    workletPending = true;
    revision += 1;
    pendingRevision = revision;
    worklet.port.postMessage(
      { type: "pcm", chunk, rate, revision, playbackId },
      [chunk]
    );
  }

  function postFloat(output: Float32Array) {
    if (!worklet) return;
    workletPending = true;
    revision += 1;
    pendingRevision = revision;
    worklet.port.postMessage(
      { type: "pcm", chunk: output.buffer, rate: deviceRate, format: "f32", revision, playbackId },
      [output.buffer]
    );
  }

  function scheduleBuffer(chunk: ArrayBuffer) {
    const usable = chunk.byteLength - (chunk.byteLength % 2);
    const pcm = new Int16Array(chunk, 0, usable / 2);
    const buffer = context.createBuffer(1, pcm.length, sampleRate);
    const channel = buffer.getChannelData(0);
    for (let index = 0; index < pcm.length; index += 1) {
      channel[index] = pcm[index] / 0x8000;
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    const now = context.currentTime;
    if (nextStart <= now && receiving) {
      underrun = true;
      replyUnderruns += 1;
      replyUnderrunMs += Math.max(0, now - nextStart) * 1000;
      playbackLead = Math.min(MAX_PLAYBACK_LEAD, playbackLead + 0.02);
    }
    // Keep scheduled audio contiguous. Add headroom only when starting from
    // silence, including recovery when a delayed chunk missed its deadline.
    const startAt = nextStart > now ? nextStart : now + playbackLead;
    source.start(startAt);
    noteFirstRender();
    nextStart = startAt + buffer.duration;
    receiving = true;
    sources.add(source);
    bufferTiming.set(source, { start: startAt, samples: pcm.length, rate: sampleRate, epoch: replyEpoch });
    replyScheduledSamples += pcm.length;
    if (!replyReportedPlaying) {
      replyReportedPlaying = true;
      player.onProgress?.({ state: "playing", playbackId, playedSamples: 0, first: true });
    }
    source.onended = () => {
      sources.delete(source);
      const timing = bufferTiming.get(source);
      bufferTiming.delete(source);
      if (timing?.epoch === replyEpoch) replyPlayedSamples += timing.samples;
      settleDrain();
      if (finished && sources.size === 0 && replyActive && replyReportedPlaying) {
        replyActive = false;
        replyQueueDepthSamples = 0;
        player.onProgress?.({
          state: "drained",
          playbackId,
          playedSamples: replyScheduledSamples,
          first: false,
        });
        emitSummary("drained");
      }
    };
  }

  function handleWorkletMessage(message: WorkletMessage) {
    if (message.type === "progress") {
      if (message.state === "playing" && message.first && replyActive &&
          (message.playbackId ?? null) === playbackId) {
        noteFirstRender(message.renderTimeSeconds);
      }
      if (message.state === "drained" || message.state === "stopped") {
        if (message.queueDepthSamples !== undefined) {
          replyQueueDepthSamples = message.queueDepthSamples;
        } else if (message.state === "drained") {
          replyQueueDepthSamples = 0;
        }
      }
      if (message.state === "drained") {
        // Ignore a drain acknowledgment that does not match the latest post.
        if (message.revision === undefined || message.revision === pendingRevision) {
          workletPending = false;
          replyActive = false;
          settleDrain();
          // Gate the summary on this reply's own id, never the current one.
          if (message.playbackId == null || message.playbackId === playbackId) {
            emitSummary("drained");
          }
        }
      }
      if (message.state) {
        player.onProgress?.({
          state: message.state,
          playbackId: message.playbackId ?? null,
          playedSamples: message.playedSamples ?? 0,
          first: message.first === true,
        });
      }
    } else if (message.type === "underrun") {
      // Gate the count on this reply's own id, never the current one, so a
      // stale worklet message cannot inflate a later reply's diagnostics.
      if (message.playbackId == null || message.playbackId === playbackId) {
        replyUnderruns += 1;
        replyUnderrunMs += Math.max(0, message.underrunMs ?? 0);
      }
    } else if (message.type === "overrun") {
      overruns += 1;
      player.onOverrun?.({
        playbackId: message.playbackId ?? null,
        droppedSamples: message.droppedSamples ?? 0,
        queuedSeconds: message.queuedSeconds ?? 0,
      });
    }
  }

  function installWorklet() {
    if (closed || mode !== "pending" || !context.audioWorklet) return;
    const node = new AudioWorkletNode(context, "voice-playback", {
      numberOfInputs: 0,
      outputChannelCount: [1],
    });
    node.port.onmessage = (event: MessageEvent<WorkletMessage>) =>
      handleWorkletMessage(event.data);
    node.onprocessorerror = () => {
      node.disconnect();
      node.port.close();
      if (worklet === node) worklet = undefined;
      workletPending = false;
      if (mode === "worklet") mode = "buffer";
      settleDrain();
    };
    node.connect(context.destination);
    worklet = node;
    mode = "worklet";
    clearLoadTimer();
    // Frames were held before the module loaded, so open the reply first.
    if (replyActive) {
      worklet.port.postMessage({ type: "begin", playbackId, sourceRate: sampleRate });
    }
    flushPending();
  }

  function useFallback() {
    if (mode !== "pending") return;
    mode = "buffer";
    clearLoadTimer();
    flushPending();
  }

  function stop() {
    if (worklet) worklet.port.postMessage({ type: "stop" });
    revision += 1;
    workletPending = false;
    pending.length = 0;
    pendingSamples = 0;
    let playedSamples = replyPlayedSamples;
    const now = context.currentTime;
    for (const source of sources) {
      const timing = bufferTiming.get(source);
      if (timing?.epoch === replyEpoch) {
        playedSamples += Math.min(timing.samples, Math.max(0, Math.floor((now - timing.start) * timing.rate)));
      }
      try {
        source.stop();
      } catch {
        // The source may have already finished.
      }
    }
    sources.clear();
    bufferTiming.clear();
    nextStart = context.currentTime;
    receiving = false;
    underrun = false;
    finished = false;
    // Whatever the reply had queued but not yet rendered is its drain depth.
    replyQueueDepthSamples =
      mode === "worklet"
        ? replyQueueDepthSamples
        : Math.max(0, replyScheduledSamples - playedSamples);
    // The worklet reports its own accurate count; the buffer path reports here.
    if (mode !== "worklet" && replyActive && replyReportedPlaying) {
      player.onProgress?.({
        state: "stopped",
        playbackId,
        playedSamples,
        first: false,
      });
    }
    // A manual stop is the reply's terminal event: report it once.
    emitSummary("stopped");
    replyActive = false;
    bridge?.reset();
    settleDrain();
  }

  function finish() {
    finished = true;
    if (mode === "worklet" && worklet) {
      if (bridge) {
        const tail = bridge.flush();
        if (tail && tail.length) postFloat(tail);
      }
      worklet.port.postMessage({ type: "finish" });
    } else if (mode === "pending") {
      // The reply ended before the module loaded: keep the frames via fallback.
      useFallback();
    }
    if (receiving && !underrun) {
      playbackLead = Math.max(INITIAL_PLAYBACK_LEAD, playbackLead - PLAYBACK_LEAD_DECREASE);
    }
    receiving = false;
    underrun = false;
    if (mode === "buffer" && sources.size === 0 && replyActive && replyReportedPlaying) {
      replyActive = false;
      replyQueueDepthSamples = 0;
      player.onProgress?.({
        state: "drained",
        playbackId,
        playedSamples: replyScheduledSamples,
        first: false,
      });
      emitSummary("drained");
    }
  }

  function close() {
    if (closed) return;
    closed = true;
    clearLoadTimer();
    stop();
    worklet?.disconnect();
    worklet?.port.close();
    worklet = undefined;
    void context.close().catch(() => undefined);
  }

  if (context.audioWorklet) {
    context.audioWorklet
      .addModule("/voice-playback.js")
      .then(() => installWorklet())
      .catch(() => useFallback());
  }

  const loadResampler = options.loadResampler ?? loadResamplerModule;
  void loadResampler().then((ctor) => {
    resamplerCtor = ctor;
  });

  return player;
}

export const STALE_AUDIO_BUFFER_MS = 1500;

/** The wire frame for a browser `playback.summary` (snake_case, bounded). */
export interface PlaybackSummaryFrame {
  type: "playback.summary";
  playback_id: string;
  turn_id?: string;
  status: "drained" | "stopped";
  engine: "worklet" | "buffer";
  sample_rate: number;
  first_render_ms: number;
  engine_seconds: number;
  underruns: number;
  underrun_ms: number;
  dropped_samples: number;
  queue_depth_samples: number;
  timing_source: PlaybackTimingSource;
  capture_end_ms?: number;
}

/**
 * Build the bounded wire frame for one summary. Counts are clamped to
 * non-negative integers; `turn_id` and `capture_end_ms` are omitted when absent
 * so an unsupported or unknown field never reaches the strict server parser.
 */
export function buildPlaybackSummaryFrame(summary: PlaybackSummary): PlaybackSummaryFrame {
  const clampCount = (value: number) => Math.max(0, Math.round(value));
  const frame: PlaybackSummaryFrame = {
    type: "playback.summary",
    playback_id: summary.playbackId,
    status: summary.status,
    engine: summary.engine,
    sample_rate: summary.sampleRate,
    first_render_ms: summary.firstRenderMs,
    engine_seconds: summary.engineSeconds,
    underruns: clampCount(summary.underruns),
    underrun_ms: clampCount(summary.underrunMs),
    dropped_samples: clampCount(summary.droppedSamples),
    queue_depth_samples: clampCount(summary.queueDepthSamples),
    timing_source: summary.timingSource,
  };
  if (summary.turnId) frame.turn_id = summary.turnId;
  if (summary.captureEndMs !== null && Number.isFinite(summary.captureEndMs)) {
    frame.capture_end_ms = summary.captureEndMs;
  }
  return frame;
}

/** Convert queued outgoing audio bytes into playback time. */
export function bufferedAudioMs(socket: WebSocket): number {
  return socket.bufferedAmount / 32;
}
