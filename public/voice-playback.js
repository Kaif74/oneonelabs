// Render one continuous PCM stream at the audio device's rate.
class VoicePlayback extends AudioWorkletProcessor {
  constructor() {
    super();
    this.lead = 0.06;
    this.reset();
    this.port.onmessage = ({ data }) => {
      if (data.type === "stop") {
        this.reset();
      } else if (data.type === "finish") {
        this.finished = true;
      } else if (data.type === "pcm") {
        const samples = new Int16Array(data.chunk, 0, Math.floor(data.chunk.byteLength / 2));
        this.queue.push({ samples, rate: data.rate, revision: data.revision, reported: 0 });
        this.available += samples.length;
        this.revision = data.revision;
        this.finished = false;
      }
    };
  }

  reset() {
    this.queue = [];
    this.available = 0;
    this.offset = 0;
    this.phase = 0;
    this.playing = false;
    this.finished = false;
    this.underrun = false;
    this.revision = null;
  }

  process(_inputs, outputs) {
    const output = outputs[0][0];
    output.fill(0);
    for (let index = 0; index < output.length && this.available; index += 1) {
      const { samples, rate } = this.queue[0];
      if (!this.playing) {
        if (!this.finished && this.available < rate * this.lead) break;
        this.playing = true;
      }
      const step = rate / sampleRate;
      const advance = Math.floor(this.phase + step);
      const needed = Math.max(advance, this.phase ? 2 : 1);
      if (!this.finished && this.available < needed) break;

      const value = samples[this.offset];
      const next = samples[this.offset + 1] ?? this.queue[1]?.samples[0] ?? value;
      output[index] = (value + (next - value) * this.phase) / 32768;
      this.phase += step - advance;
      let remaining = Math.min(advance, this.available);
      this.available -= remaining;
      while (remaining) {
        const head = this.queue[0];
        const headLength = head.samples.length;
        const consumed = Math.min(remaining, headLength - this.offset);
        this.offset += consumed;
        remaining -= consumed;
        const complete = this.offset === headLength;
        if (complete || this.offset - head.reported >= head.rate * 0.01) {
          head.reported = this.offset;
          this.port.postMessage({ revision: head.revision, consumed: this.offset, complete });
        }
        if (complete) {
          this.queue.shift();
          this.offset = 0;
        }
      }
      if (index + 1 === output.length) return true;
    }

    if (this.finished && !this.available && this.revision !== null) {
      if (!this.underrun) this.lead = Math.max(0.06, this.lead - 0.01);
      this.reset();
    } else if (this.playing && !this.finished) {
      // An empty queue before synthesis finishes needs more headroom.
      this.playing = false;
      this.underrun = true;
      this.lead = Math.min(0.12, this.lead + 0.02);
    }
    return true;
  }
}

registerProcessor("voice-playback", VoicePlayback);
