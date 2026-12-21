/* Off-thread 16 kHz mono PCM16 capture + 40 ms RMS meter for Umivo Voice. */
const RATE = 16000, PACKET = 1280, RMS_STEP = 640; // 80 ms PCM packet (2x GigaAM 40 ms frame), 40 ms RMS

class UmivoPcm16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.r = sampleRate / RATE;
    this.sum = this.w = this.sq = this.sqN = this.len = 0;
    this.buf = new Int16Array(PACKET);
    this.port.onmessage = (e) => {
      if (e.data !== "flush") return;
      this.done = true;
      if (this.len) this.emit(this.buf.slice(0, this.len));
    };
  }
  emit(arr) {
    this.port.postMessage(arr.buffer, [arr.buffer]);
    this.buf = new Int16Array(PACKET);
    this.len = 0;
  }
  push(s) {
    const c = s < -1 ? -1 : s > 1 ? 1 : s;
    this.sq += c * c;
    if (++this.sqN >= RMS_STEP) {
      this.port.postMessage(Math.sqrt(this.sq / this.sqN));
      this.sq = this.sqN = 0;
    }
    this.buf[this.len++] = c < 0 ? (c * 32768) | 0 : (c * 32767) | 0;
    if (this.len >= PACKET) this.emit(this.buf);
  }
  process(inputs) {
    if (this.done) return false;
    const ch = inputs[0]?.[0];
    if (!ch) return true;
    if (this.r === 1) {
      for (let i = 0; i < ch.length; i++) this.push(ch[i]);
      return true;
    }
    for (let i = 0; i < ch.length; i++) {
      let rem = 1;
      while (rem > 0) {
        const need = this.r - this.w;
        if (rem < need) { this.sum += ch[i] * rem; this.w += rem; break; }
        this.push((this.sum + ch[i] * need) / this.r);
        rem -= need; this.sum = this.w = 0;
      }
    }
    return true;
  }
}

registerProcessor("umivo-pcm16-processor", UmivoPcm16Processor);
