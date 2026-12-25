// Microphone to 16 kHz PCM16, 100 ms chunks. No build step, no npm.
class MicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;   // input samples per output sample
    this.pos = 0;                       // position in the input stream, in input samples
    this.buf = [];
    this.carry = new Float32Array(0);
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    const x = new Float32Array(this.carry.length + ch.length);
    x.set(this.carry); x.set(ch, this.carry.length);
    let i = this.pos;
    while (i + this.ratio <= x.length) {
      // average the input samples that fall into one output sample (a simple low-pass before decimation)
      const a = Math.floor(i), b = Math.max(a + 1, Math.floor(i + this.ratio));
      let s = 0; for (let k = a; k < b && k < x.length; k++) s += x[k];
      this.buf.push(Math.max(-1, Math.min(1, s / (b - a))));
      i += this.ratio;
    }
    const used = Math.floor(i);
    this.carry = x.slice(used);
    this.pos = i - used;
    while (this.buf.length >= 1600) {
      const out = new Int16Array(1600);
      for (let k = 0; k < 1600; k++) out[k] = Math.round(this.buf[k] * 32767);
      this.buf.splice(0, 1600);
      this.port.postMessage(out.buffer, [out.buffer]);
    }
    return true;
  }
}
registerProcessor('mic-processor', MicProcessor);
