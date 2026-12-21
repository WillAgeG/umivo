// Web Audio chime for background reply notices; failed turns play an octave lower and softer.
"use strict";

const VOICES = { epiano: [[1, 1, 1], [2, 0.3, 0.6], [7.02, 0.06, 0.08]] };
const n = (f, at, len, voice) => [f, at, len, voice];
const CHIMES = {
  chord: {
    label: "Soft chord", level: 0.09,
    notes: [n(523.25, 0, 1.2, "epiano"), n(659.25, 0.012, 1.2, "epiano"),
            n(783.99, 0.024, 1.2, "epiano"), n(1046.5, 0.036, 1.2, "epiano")],
  },
};
const DEFAULT_CHIME = "chord";

function strike(ctx, out, freq, at, length, voice) {
  let last = null, lastEnd = 0;
  for (const [ratio, level, fade] of VOICES[voice] || VOICES.epiano) {
    const osc = ctx.createOscillator(), gain = ctx.createGain(), end = at + length * fade;
    osc.type = "sine";
    osc.frequency.value = freq * ratio;
    gain.gain.setValueAtTime(0.0001, at);
    gain.gain.exponentialRampToValueAtTime(level, at + 0.005);
    gain.gain.exponentialRampToValueAtTime(0.0001, end);
    osc.connect(gain).connect(out);
    osc.start(at);
    osc.stop(end + 0.02);
    if (end >= lastEnd) { lastEnd = end; last = osc; }
  }
  return { osc: last, end: lastEnd };
}

function chime(ctx, ok = true, at = ctx.currentTime, name = DEFAULT_CHIME) {
  const spec = CHIMES[name] || CHIMES[DEFAULT_CHIME], shift = ok ? 1 : 0.5;
  const out = ctx.createGain(), tone = ctx.createBiquadFilter();
  out.gain.value = spec.level * (ok ? 1 : 0.8);
  tone.type = "lowpass";
  tone.frequency.value = 5200;
  out.connect(tone).connect(ctx.destination);
  let tail = { osc: null, end: 0 };
  for (const [freq, delay, length, voice] of spec.notes) {
    const hit = strike(ctx, out, freq * shift, at + delay, length, voice);
    if (hit.end >= tail.end) tail = hit;
  }
  if (tail.osc) tail.osc.onended = () => { out.disconnect?.(); tone.disconnect?.(); };
  return Math.max(...spec.notes.map(([, delay, length]) => delay + length));
}

if (typeof module !== "undefined") module.exports = { chime, CHIMES, VOICES, DEFAULT_CHIME };
