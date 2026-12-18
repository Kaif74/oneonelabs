/* Common render-graph tap for both transport arms. Reports no sample values. */
class TransportMeter extends AudioWorkletProcessor {
  constructor() {
    super();
    this.windowSize = Math.round(sampleRate / 50);
    this.count = 0;
    this.energy = 0;
  }

  process(inputs, outputs) {
    const input = inputs[0]?.[0];
    const output = outputs[0][0];
    // Do not send speech to a physical speaker.
    output.fill(0);
    for (let i = 0; i < output.length; i++) {
      const sample = input?.[i] ?? 0;
      this.energy += sample * sample;
      this.count += 1;
      if (this.count === this.windowSize) {
        const end = (currentFrame + i + 1) / sampleRate;
        this.port.postMessage({
          begin: end - this.windowSize / sampleRate,
          end,
          active: this.energy / this.count > 0.006 ** 2,
        });
        this.count = 0;
        this.energy = 0;
      }
    }
    return true;
  }
}
registerProcessor("transport-meter", TransportMeter);
