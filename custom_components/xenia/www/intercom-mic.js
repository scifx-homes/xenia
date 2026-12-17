/* Xenia intercom: the microphone, as 16 kHz 16-bit mono PCM in 20 ms frames (640 bytes).
 * An AudioWorklet processor, loaded by intercom.js only when talk goes over the home's
 * own connection to the camera ("stream"). Low-pass, then linear resampling from the
 * context's rate; each frame is posted to the page, which sends it on the talk WebSocket. */
'use strict';

const FRAME = 320;   // 20 ms at 16 kHz

function lowpass(fs, f0) {
  // RBJ biquad, Q = 1/sqrt(2)
  const w0 = 2 * Math.PI * f0 / fs;
  const cos = Math.cos(w0);
  const alpha = Math.sin(w0) / (2 * Math.SQRT1_2);
  const a0 = 1 + alpha;
  const b0 = (1 - cos) / 2 / a0, b1 = (1 - cos) / a0, b2 = (1 - cos) / 2 / a0;
  const a1 = -2 * cos / a0, a2 = (1 - alpha) / a0;
  let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
  return (x) => {
    const y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2;
    x2 = x1; x1 = x; y2 = y1; y1 = y;
    return y;
  };
}

class XeniaMic extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const out = (options && options.processorOptions && options.processorOptions.rate) || 16000;
    this.ratio = sampleRate / out;          // input samples per output sample
    this.t = 0;                             // where the next output sample sits between prev (0) and the new one (1)
    this.prev = 0;
    this.filters = this.ratio > 1.01 ? [lowpass(sampleRate, out * 0.45), lowpass(sampleRate, out * 0.45)] : [];
    this.frame = new Int16Array(FRAME);
    this.n = 0;
  }

  emit(v) {
    const s = v > 1 ? 1 : v < -1 ? -1 : v;
    this.frame[this.n++] = Math.round(s * 32767);
    if (this.n === FRAME) {
      this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
      this.frame = new Int16Array(FRAME);
      this.n = 0;
    }
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      let x = ch[i];
      for (const f of this.filters) x = f(x);
      while (this.t <= 1) {
        this.emit(this.prev + (x - this.prev) * this.t);
        this.t += this.ratio;
      }
      this.t -= 1;
      this.prev = x;
    }
    return true;
  }
}

registerProcessor('xenia-mic', XeniaMic);
