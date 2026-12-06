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
//   {type:"progress", playbackId, state:"drained"|"stopped", first:false, playedSamples, revision}
//   {type:"overrun", playbackId, droppedSamples, queuedSeconds}

const STARTUP_SECONDS = 0.07;
const RECOVERY_SECONDS = 0.02;
const MAX_QUEUE_SECONDS = 2;
const FADE_SECONDS = 0.004;
const PROGRESS_SECONDS = 0.1;

class VoicePlayback extends AudioWorkletProcessor {
  constructor() {
    super();
    this.fadeFrames = Math.max(1, Math.round(FADE_SECONDS * sampleRate));
    this.progressFrames = Math.max(1, Math.round(PROGRESS_SECONDS * sampleRate));
    this.port.onmessage = ({ data }) => this.handle(data);
    this.reset();
  }

  reset() {
    this.queue = [];
    this.available = 0;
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
  }

  handle(data) {
    if (data.type === "stop") {
      this.terminate("stopped");
      // Drop any stale audio still on the wire until the next reply begins.
      this.halted = true;
    } else if (data.type === "begin") {
      // A new reply supersedes anything still queued for the previous one.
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
      this.finished = false;
      if (data.revision != null) this.revision = data.revision;
      if (data.playbackId != null) this.playbackId = data.playbackId;
      this.enforceBound();
    }
  }

  // Bound queued duration so latency and render cost stay predictable. Oldest
  // audio is dropped first; the splice is an explicit, reported recovery.
  enforceBound() {
    const cap = MAX_QUEUE_SECONDS * sampleRate;
    if (this.available <= cap) return;
    let drop = this.available - cap;
    let dropped = 0;
    while (drop > 0 && this.queue.length) {
      const head = this.queue[0];
      const take = Math.min(drop, head.samples.length - this.offset);
      this.offset += take;
      this.available -= take;
      drop -= take;
      dropped += take;
      if (this.offset >= head.samples.length) {
        this.queue.shift();
        this.offset = 0;
      }
    }
    this.phase = 0;
    if (this.playing) this.fadeRemaining = this.fadeFrames;
    this.port.postMessage({
      type: "overrun",
      playbackId: this.playbackId,
      droppedSamples: dropped,
      queuedSeconds: this.available / sampleRate,
    });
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

  terminate(state) {
    if (this.firstReported || this.played > 0) this.report(state, { revision: this.revision });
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
        const lead = (this.started ? RECOVERY_SECONDS : STARTUP_SECONDS) * sampleRate;
        if (!this.finished && this.available < lead) break;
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
        this.report("playing", { first: true });
      } else if (this.framesSinceReport >= this.progressFrames) {
        this.framesSinceReport = 0;
        this.report("playing", { first: false });
      }
    }

    if (this.finished && !this.available && (this.firstReported || this.played > 0)) {
      // End of input reached and rendered: report the terminal drain once.
      this.terminate("drained");
    }
    return true;
  }
}

registerProcessor("voice-playback", VoicePlayback);
