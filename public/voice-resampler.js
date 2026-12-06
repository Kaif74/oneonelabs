/**
 * Continuous band-limited PCM16 -> Float32 resampler for reply playback.
 *
 * The player renders at the audio device's native rate, which is not always the
 * provider's reply rate (16, 24 or 48 kHz).  Naive linear interpolation both
 * loses the speech passband and folds energy above the device Nyquist back into
 * the audible band (a 10 kHz component of a 48 kHz reply becomes a 6 kHz whistle
 * at a 16 kHz device rate).  This module keeps a windowed-sinc
 * (Blackman-Harris) low-pass and its fractional phase across calls so split and
 * contiguous input produce the same output and no per-packet discontinuity or
 * allocation is introduced.
 *
 * Shared contract (Track B integrates this):
 *
 *   const resampler = new VoiceResampler(sourceRate, deviceRate);
 *   const status = resampler.process(input, output, final);
 *   // status = { consumed, written, drained }
 *   resampler.reset();
 *
 * - `input`  is a mono Int16Array (may be empty while flushing).
 * - `output` is a preallocated Float32Array; samples are normalized to [-1, 1)
 *   by dividing by 32768, so identical rates reproduce input[k] / 32768 exactly.
 * - `final`  marks the last input of this reply.  It may be passed together
 *   with the final samples or on a later flush call with empty input.
 * - `consumed` counts input samples taken this call.  The caller retains any
 *   untouched tail and passes it again (possibly with `final`).
 * - `written` counts output samples produced this call.
 * - `drained` is true once `final` input has been fully converted; keep calling
 *   with empty input until it is true (it is usually true on the call that
 *   writes the last sample).
 *
 * The filter is symmetric around the output position, so it has no group delay
 * to compensate; at end-of-input the remaining partial-support outputs are
 * produced with zero padding so the rendered duration is ceil(source/ratio)
 * samples rather than dropping the reply tail.
 *
 * Loaded as a classic script, an AudioWorklet module or CommonJS: the class is
 * published on `globalThis` and, when available, `module.exports`.
 */
(function (root) {
  "use strict";

  // Fractional phase table resolution.  Adjacent phases are linearly
  // interpolated during processing, so 512 rows keeps kernel error well below
  // the 16-bit PCM floor while holding the table to a few hundred KiB.
  var PHASES = 512;

  function sinc(z) {
    if (z === 0) return 1;
    var pz = Math.PI * z;
    return Math.sin(pz) / pz;
  }

  // Blackman-Harris 4-term window over t in [-1, 1]; ~92 dB sidelobes.
  function blackmanHarris(x, halfWidth) {
    var t = x / halfWidth;
    return (
      0.35875 +
      0.48829 * Math.cos(Math.PI * t) +
      0.14128 * Math.cos(2 * Math.PI * t) +
      0.01168 * Math.cos(3 * Math.PI * t)
    );
  }

  function nextPowerOfTwo(value) {
    var power = 1;
    while (power < value) power <<= 1;
    return power;
  }

  function VoiceResampler(sourceRate, deviceRate) {
    sourceRate = Number(sourceRate);
    deviceRate = Number(deviceRate);
    if (!(sourceRate > 0) || !(deviceRate > 0)) {
      throw new RangeError("VoiceResampler requires positive sample rates");
    }
    this.sourceRate = Math.round(sourceRate);
    this.deviceRate = Math.round(deviceRate);
    // Integer position arithmetic keeps long streams drift-free.
    this._srcInt = this.sourceRate;
    this._dstInt = this.deviceRate;
    // Input samples advanced per output sample.
    this.ratio = this._srcInt / this._dstInt;
    this.identical = this._srcInt === this._dstInt;
    this.halfWidth = 0;
    this.taps = 0;
    this.table = null;
    if (!this.identical) this._buildKernel();
    this.reset();
  }

  VoiceResampler.prototype._buildKernel = function () {
    var limited = Math.min(1, 1 / this.ratio);
    var cutoff = 0.5 * limited; // cycles per input sample
    // Transition band: 0.8*fc .. 1.2*fc, so speech up to 0.8 of the target
    // Nyquist is flat and everything past it is rejected.  When downsampling
    // only slightly (for example 48 -> 44.1 kHz) also keep the transition no
    // wider than the fold band so aliases near the source Nyquist are rejected.
    var deltaN = limited < 1
      ? Math.min(0.2 * limited, 0.5 * (1 - limited))
      : 0.2;
    var attenuation = 80; // dB estimate for the Kaiser length rule
    var estimate = (attenuation - 7.95) / (2.285 * 2 * Math.PI * deltaN);
    var halfWidth = Math.ceil((estimate - 1) / 2);
    halfWidth = Math.max(8, Math.min(96, halfWidth));
    var taps = 2 * halfWidth + 1;

    this.halfWidth = halfWidth;
    this.taps = taps;

    var table = new Float32Array((PHASES + 1) * taps);
    var gain = 2 * cutoff;
    for (var phase = 0; phase <= PHASES; phase += 1) {
      var frac = phase / PHASES;
      var base = phase * taps;
      var sum = 0;
      for (var j = 0; j < taps; j += 1) {
        var x = j - halfWidth - frac; // tap offset minus fractional delay
        var inWindow = x > -halfWidth && x < halfWidth;
        var window = inWindow ? blackmanHarris(x, halfWidth) : 0;
        var value = window === 0 ? 0 : gain * sinc(2 * cutoff * x) * window;
        table[base + j] = value;
        sum += value;
      }
      // Normalize DC gain to unity so low-frequency speech is preserved
      // regardless of the fractional phase.
      var norm = sum || 1;
      for (var k = 0; k < taps; k += 1) table[base + k] /= norm;
    }
    this.table = table;

    var capacity = nextPowerOfTwo(
      taps + Math.ceil(Math.min(this.ratio, 64)) + 32
    );
    this._capacity = capacity;
    this._mask = capacity - 1;
    this._buf = new Float64Array(capacity);
  };

  VoiceResampler.prototype.reset = function () {
    // History is addressed by global input index modulo capacity.
    this._write = 0; // global index of the next input sample
    this._oldest = 0; // oldest global index still valid in the ring
    this._outCount = 0; // global output samples produced
    if (!this.identical) this._buf.fill(0);
  };

  VoiceResampler.prototype.process = function (input, output, final) {
    var outLen = output.length;
    if (!outLen) return { consumed: 0, written: 0, drained: false };

    if (this.identical) {
      var copy = Math.min(input.length, outLen);
      for (var c = 0; c < copy; c += 1) output[c] = input[c] / 32768;
      return {
        consumed: copy,
        written: copy,
        drained: !!final && copy === input.length,
      };
    }

    var finalFlag = !!final;
    var buf = this._buf;
    var mask = this._mask;
    var table = this.table;
    var taps = this.taps;
    var halfWidth = this.halfWidth;
    var srcInt = this._srcInt;
    var dstInt = this._dstInt;
    var phases = PHASES;
    var write = this._write;
    var oldest = this._oldest;
    var outCount = this._outCount;
    var inIndex = 0;
    var written = 0;

    while (written < outLen) {
      // Position of output sample `outCount` as the exact rational
      // outCount * src / dst, evaluated with integers so it never drifts.
      var numerator = outCount * srcInt;
      var i0 = Math.floor(numerator / dstInt);
      var remainder = numerator - i0 * dstInt;
      var newest = i0 + halfWidth;
      while (write <= newest && inIndex < input.length) {
        buf[write & mask] = input[inIndex] / 32768;
        inIndex += 1;
        write += 1;
      }
      var exhausted = inIndex >= input.length;
      // At end-of-input, stop once the next output position is past the last
      // real sample.  Partial-support outputs are computed with zero padding.
      if (finalFlag && exhausted && numerator >= write * dstInt) break;
      if (!finalFlag && write <= newest) break; // need more input

      var q = (remainder * phases) / dstInt;
      var qi = q | 0;
      var alpha = q - qi;
      var row0 = qi * taps;
      var row1 = row0 + taps;
      var acc = 0;
      var g = i0 - halfWidth;
      for (var j = 0; j < taps; j += 1, g += 1) {
        var sample = g < 0 || g >= write ? 0 : buf[g & mask];
        var c0 = table[row0 + j];
        acc += sample * (c0 + (table[row1 + j] - c0) * alpha);
      }
      output[written] = acc;
      written += 1;
      outCount += 1;

      var nextI0 = Math.floor((outCount * srcInt) / dstInt);
      var minNeeded = nextI0 - halfWidth + 1;
      if (minNeeded > oldest) oldest = minNeeded;
    }

    this._write = write;
    this._oldest = oldest;
    this._outCount = outCount;
    return {
      consumed: inIndex,
      written: written,
      drained:
        finalFlag && inIndex >= input.length && outCount * srcInt >= write * dstInt,
    };
  };

  // Expose in every loader this project uses: AudioWorklet module scope
  // (globalThis), classic <script>, and Node's CommonJS test runner.
  root.VoiceResampler = VoiceResampler;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { VoiceResampler: VoiceResampler };
  }
})(typeof globalThis !== "undefined" ? globalThis : this);