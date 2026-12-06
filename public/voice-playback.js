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
        const tail = this.queue.at(-1);
        if (tail) {
          tail.endsReply = true;
          this.finishedThrough = tail.revision;
        } else {
          this.finishReply();
        }
      } else if (data.type === "pcm") {
        const samples = new Int16Array(data.chunk, 0, Math.floor(data.chunk.byteLength / 2));
        this.queue.push({ samples, rate: data.rate, revision: data.revision, reported: 0 });
        this.available += samples.length;
      }
    };
  }

  reset() {
    this.queue = [];
    this.available = 0;
    this.offset = 0;
    this.phase = 0;
    this.playing = false;
    this.finishedThrough = 0;
    this.underrun = false;
  }

  finishReply() {
    if (!this.underrun) this.lead = Math.max(0.06, this.lead - 0.01);
    this.phase = 0;
    this.playing = false;
    this.underrun = false;
  }

  process(_inputs, outputs) {
    const output = outputs[0][0];
    output.fill(0);
    for (let index = 0; index < output.length && this.available; index += 1) {
      const { samples, rate, revision, endsReply } = this.queue[0];
      const finished = revision <= this.finishedThrough;
      if (!this.playing) {
        if (!finished && this.available < rate * this.lead) break;
        this.playing = true;
      }
      const step = rate / sampleRate;
      const advance = Math.floor(this.phase + step);
      const needed = Math.max(advance, this.phase ? 2 : 1);
      if (!finished && this.available < needed) break;

      const value = samples[this.offset];
      const next = samples[this.offset + 1] ?? (endsReply ? value : this.queue[1]?.samples[0]) ?? value;
      output[index] = (value + (next - value) * this.phase) / 32768;
      this.phase += step - advance;
      let remaining = Math.min(advance, this.available);
      while (remaining) {
        const head = this.queue[0];
        const headLength = head.samples.length;
        const consumed = Math.min(remaining, headLength - this.offset);
        this.offset += consumed;
        remaining -= consumed;
        this.available -= consumed;
        const complete = this.offset === headLength;
        if (complete || this.offset - head.reported >= head.rate * 0.01) {
          head.reported = this.offset;
          this.port.postMessage({ revision: head.revision, consumed: this.offset, complete });
        }
        if (complete) {
          this.queue.shift();
          this.offset = 0;
          if (head.endsReply) {
            this.finishReply();
            break;
          }
        }
      }
      if (index + 1 === output.length) return true;
    }

    if (this.playing) {
      // An empty queue before synthesis finishes needs more headroom.
      this.playing = false;
      this.underrun = true;
      this.lead = Math.min(0.12, this.lead + 0.02);
    }
    return true;
  }
}

registerProcessor("voice-playback", VoicePlayback);
