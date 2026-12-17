// Render queued PCM for one reply at the audio device's rate.
//
// Continuity policy: start once STARTUP_SECONDS of source audio is buffered
// (covers a one-off delivery offset plus one packet interval), then resume after
// an underrun once RECOVERY_SECONDS is buffered so a stall does not snowball.
// Queue growth is bounded by MAX_QUEUE_SECONDS and every discontinuity gets a
// short fade. Playback work per render quantum is bounded by the output length.
//
// Messages in:
//   {type:"begin", playbackId, sourceRate}         open a new reply, drop stale audio
//   {type:"pcm", chunk, rate, format?, revision}   queue audio ("pcm16" | "f32")
//   {type:"finish"}                                no more input for this reply
//   {type:"stop"}                                  drop queued audio immediately
// Messages out:
//   {type:"progress", playbackId, state:"playing", first, playedSamples}
//   {type:"progress", playbackId, state:"drained"|"stopped", first:false, playedSamples, revision, queueDepthSamples}
//   {type:"underrun", playbackId, underrunMs}      one report per render stall
//   {type:"overrun", playbackId, droppedSamples, queuedSeconds}

const STARTUP_SECONDS = 0.07;
const RECOVERY_SECONDS = 0.02;
const MAX_QUEUE_SECONDS = 15;
const FADE_SECONDS = 0.004;
const PROGRESS_SECONDS = 0.1;

class VoicePlayback extends AudioWorkletProcessor {
  constructor() {
    super();
    this.fadeFrames = Math.max(1, Math.round(FADE_SECONDS * sampleRate));
    this.progressFrames = Math.max(1, Math.round(PROGRESS_SECONDS * sampleRate));
    this.port.onmessage = ({ data }) => this.handle(data);
    this.following = [];
    this.queuedSeconds = 0;
    this.reset();
  }

  reset() {
    this.queue = [];
    this.available = 0;
    // Unlike queuedSeconds (the cap across active + following replies), only
    // audio belonging to this reply can satisfy its startup/recovery lead.
    this.activeQueuedSeconds = 0;
    this.offset = 0;
    this.phase = 0;
    this.playing = false;
    this.finished = false;
    this.started = false;
    this.played = 0;
    this.fadeRemaining = 0;
    this.framesSinceReport = 0;
    this.firstReported = false;
    this.revision = null;
    this.playbackId = null;
    this.sourceRate = sampleRate;
    this.halted = false;
    this.pendingUnderrunFrames = 0;
    this.underrunFrames = 0;
  }

  handle(data) {
    if (data.type === "stop") {
      this.following = [];
      this.queuedSeconds = 0;
      this.terminate("stopped");
      // Drop any stale audio still on the wire until the next reply begins.
      this.halted = true;
      return;
    }
    if (data.type === "pcm") {
      if (this.halted && !this.following.length) return;
      const samples = data.chunk.byteLength / (data.format === "f32" ? 4 : 2);
      this.queuedSeconds += samples / (data.rate || sampleRate);
      if (this.queuedSeconds > MAX_QUEUE_SECONDS) {
        this.port.postMessage({
          type: "overrun", playbackId: data.playbackId ?? this.playbackId,
          droppedSamples: samples, queuedSeconds: this.queuedSeconds,
        });
        this.handle({ type: "stop" });
        return;
      }
    }
    if (
      this.following.length ||
      (data.type === "begin" && (this.available > 0 || (this.finished && this.firstReported)))
    ) {
      this.following.push(data);
      return;
    }
    this.apply(data);
  }

  apply(data) {
    if (data.type === "begin") {
      this.reset();
      this.playbackId = data.playbackId ?? null;
      if (data.sourceRate) this.sourceRate = data.sourceRate;
    } else if (data.type === "finish") {
      this.finished = true;
    } else if (data.type === "pcm") {
      if (this.halted) return;
      const format = data.format === "f32" ? "f32" : "pcm16";
      const samples =
        format === "f32"
          ? new Float32Array(data.chunk)
          : new Int16Array(data.chunk, 0, Math.floor(data.chunk.byteLength / 2));
      if (!samples.length) return;
      this.queue.push({ samples, format, rate: data.rate || sampleRate });
      this.available += samples.length;
      this.activeQueuedSeconds += samples.length / (data.rate || sampleRate);
      this.finished = false;
      if (data.revision != null) this.revision = data.revision;
      if (data.playbackId != null) this.playbackId = data.playbackId;
    }
  }

  report(state, extra) {
    this.port.postMessage({
      type: "progress",
      state,
      playbackId: this.playbackId,
      playedSamples: Math.round(this.played),
      first: false,
      ...extra,
    });
  }

  // One report per render stall, emitted when playback resumes or the reply ends.
  flushUnderrun() {
    if (this.pendingUnderrunFrames <= 0) return;
    this.underrunFrames += this.pendingUnderrunFrames;
    this.port.postMessage({
      type: "underrun",
      playbackId: this.playbackId,
      underrunMs: (this.pendingUnderrunFrames / sampleRate) * 1000,
    });
    this.pendingUnderrunFrames = 0;
  }

  terminate(state) {
    this.flushUnderrun();
    if (this.firstReported || this.played > 0) {
      this.report(state, { revision: this.revision, queueDepthSamples: this.available });
    }
    this.reset();
  }

  process(_inputs, outputs) {
    const output = outputs[0][0];
    output.fill(0);
    const frames = output.length;
    let index = 0;

    while (index < frames) {
      if (!this.available) {
        this.playing = false;
        break;
      }
      if (!this.playing) {
        const lead = this.started ? RECOVERY_SECONDS : STARTUP_SECONDS;
        const remainingSeconds = this.activeQueuedSeconds - this.phase / this.queue[0].rate;
        if (!this.finished && remainingSeconds + 1e-9 < lead) break;
        // Resuming after a stall ends the stall; report it once.
        this.flushUnderrun();
        this.playing = true;
        // Fade only when resuming after a discontinuity, not on the first start.
        this.fadeRemaining = this.started ? this.fadeFrames : 0;
        this.started = true;
      }

      const head = this.queue[0];
      const step = head.format === "f32" ? 1 : head.rate / sampleRate;
      const advance = Math.floor(this.phase + step);
      const needed = Math.max(advance, this.phase ? 2 : 1);
      if (!this.finished && this.available < needed) {
        this.playing = false;
        break;
      }

      const value = head.samples[this.offset];
      const next = head.samples[this.offset + 1] ?? this.queue[1]?.samples[0] ?? value;
      let sample =
        head.format === "f32" ? value : (value + (next - value) * this.phase) / 32768;
      if (this.fadeRemaining > 0) {
        sample *= 1 - this.fadeRemaining / this.fadeFrames;
        this.fadeRemaining -= 1;
      }
      output[index] = sample;

      this.phase += step - advance;
      let remaining = Math.min(advance, this.available);
      this.available -= remaining;
      // Report progress in source samples; a pre-resampled float chunk feeds
      // one device frame per source-sample fraction.
      this.played +=
        head.format === "f32" ? remaining * (this.sourceRate / sampleRate) : remaining;
      while (remaining > 0) {
        const headLength = this.queue[0].samples.length;
        const consumed = Math.min(remaining, headLength - this.offset);
        const seconds = consumed / this.queue[0].rate;
        this.queuedSeconds = Math.max(0, this.queuedSeconds - seconds);
        this.activeQueuedSeconds = Math.max(0, this.activeQueuedSeconds - seconds);
        this.offset += consumed;
        remaining -= consumed;
        if (this.offset === headLength) {
          this.queue.shift();
          this.offset = 0;
        }
      }

      index += 1;
      this.framesSinceReport += 1;
      if (!this.firstReported) {
        this.firstReported = true;
        this.framesSinceReport = 0;
        // This is graph render time, not arrival at the physical speaker.
        this.report("playing", { first: true, renderTimeSeconds: currentTime + (index - 1) / sampleRate });
      } else if (this.framesSinceReport >= this.progressFrames) {
        this.framesSinceReport = 0;
        this.report("playing", { first: false });
      }
    }

    if (this.finished && !this.available && (this.firstReported || this.played > 0)) {
      // End of input reached and rendered: report the terminal drain once.
      this.terminate("drained");
    }
    // A started reply that ran out of data mid-stream is a render stall; count
    // the device frames it left silent this quantum.
    // A residual sample may be waiting for its interpolation neighbour, or
    // recovery may still be buffering. Both leave real output frames silent.
    if (this.started && !this.finished && index < frames) {
      this.pendingUnderrunFrames += frames - index;
    }
    if (!this.available && this.following.length) {
      // Open the next reply only after the old reply's drain was reported.
      this.apply(this.following.shift());
      while (this.following.length && this.following[0].type !== "begin") {
        this.apply(this.following.shift());
      }
    }
    return true;
  }
}

registerProcessor("voice-playback", VoicePlayback);
