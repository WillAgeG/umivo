/* Low-latency multilingual voice dictation (Cloud Web WS + Desktop HTTP fallback). */
(() => {
  "use strict";

  const btn = $("mic"), composer = $("composer"), mirror = $("voice-mirror");
  if (!btn || !composer || !mirror || typeof input === "undefined") return;

  const RATE = 16000, MAX_BYTES = 472000 * 2, MIN_BYTES = 3200 * 2; // 29.5 s cap, 0.2 s min
  const SVG_NS = "http://www.w3.org/2000/svg";
  const WORKLET_URL = `/voice-worklet.js${(() => {
    try { return new URL(document.currentScript?.src || "", location.href).search || ""; } catch { return ""; }
  })()}`;
  const tr = (en, ru) => ((document.documentElement.lang || "").toLowerCase().startsWith("ru") ? ru : en);

  const svgIcon = (cls, nodes) => {
    const s = document.createElementNS(SVG_NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("class", cls);
    s.setAttribute("aria-hidden", "true");
    for (const [tag, attrs] of nodes) {
      const n = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
      s.append(n);
    }
    return s;
  };
  const makeMicSvg = () => svgIcon("i", [[
    "path",
    { d: "M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3zM6.5 10.5a5.5 5.5 0 0 0 11 0M12 16v4.5M9 20.5h6" },
  ]]);
  const makeSpinnerSvg = () => svgIcon("i voice-spin", [
    ["circle", { cx: "12", cy: "12", r: "8", "stroke-dasharray": "34 18" }],
  ]);
  const makeBars = () => {
    const w = el("span", "voice-bars");
    w.setAttribute("aria-hidden", "true");
    w.append(el("span", "vbar b1"), el("span", "vbar b2"), el("span", "vbar b3"));
    return w;
  };

  // Zero-copy 16 kHz mono PCM16 WAV builder (Blob concatenates ArrayBuffers natively).
  const wavBlob = (chunks, bytes) => {
    const h = new DataView(new ArrayBuffer(44));
    [0x52494646, 36 + bytes, 0x57415645, 0x666d7420, 16, 0x00010001, RATE, RATE * 2, 0x00100002, 0x64617461, bytes]
      .forEach((v, i) => h.setUint32(i * 4, v, ![0, 2, 3, 9].includes(i)));
    return new Blob([h.buffer, ...chunks], { type: "audio/wav" });
  };

  const joinParts = (before, mid, after) => {
    const clean = (mid || "").trim();
    if (!clean) return { full: before + after, lead: "", mid: "", trail: "", caret: before.length };
    const lead = before && !/[\s(\[{«"']$/.test(before) ? " " : "";
    const trail = after && !/^[\s.,!?;:)\]}»"']/.test(after) ? " " : "";
    return { full: before + lead + clean + trail + after, lead, mid: clean, trail, caret: before.length + lead.length + clean.length };
  };

  let phase = "idle", seq = 0, settledTimer = 0;
  let stream = null, ctx = null, worklet = null, ws = null, wsReady = false, resolveFinal = null, abortCtrl = null;
  let orig = "", sel0 = 0, sel1 = 0, before = "", after = "", live = "";
  let totalBytes = 0, pcmChunks = [], pcmBytes = 0, wsQueue = [], wsEverReady = false, wsFailed = false;
  let ema = 0, tick = 0;

  const resetBuffers = () => { totalBytes = pcmBytes = 0; pcmChunks = []; wsQueue = []; };
  const finishWsWait = (ok, text = live) => { const r = resolveFinal; resolveFinal = null; r?.({ ok, text }); };
  const syncScroll = () => { if (!mirror.hidden) mirror.scrollTop = input.scrollTop; };

  function paintLevel(rms) {
    const norm = Math.min(1, Math.max(0, (rms - 0.008) / 0.16));
    ema = norm > ema ? ema * 0.45 + norm * 0.55 : ema * 0.72 + norm * 0.28;
    tick += 0.42 + ema * 0.65;
    const b = 0.5 + 0.5 * Math.sin(tick * 0.55);
    const h = (base, amp, k, off) => `${(base + b * 1.5 + ema * (amp + 6.8 * (0.6 + 0.4 * Math.sin(tick * k + off)))).toFixed(1)}px`;
    btn.style.setProperty("--vbar-1", h(4, 3.5, 1.0, 0.4));
    btn.style.setProperty("--vbar-2", h(5.5, 4.5, 1.25, 1.7));
    btn.style.setProperty("--vbar-3", h(4, 3.5, 0.92, 3.1));
    btn.style.setProperty("--voice-halo", `${(2.5 + b * 1.5 + ema * 6.5).toFixed(1)}px`);
  }

  function renderBtn() {
    btn.classList.toggle("recording", phase === "recording");
    btn.classList.toggle("polishing", phase === "polishing");
    btn.setAttribute("aria-pressed", String(phase === "recording"));
    btn.disabled = phase === "polishing";
    const [sel, make, en, ru] = phase === "recording"
      ? [".voice-bars", makeBars, "Stop recording (Esc to cancel)", "Остановить запись (Esc — отмена)"]
      : phase === "polishing"
        ? [".voice-spin", makeSpinnerSvg, "Finalizing…", "Завершаем…"]
        : ["svg:not(.voice-spin)", makeMicSvg, "Voice input", "Голосовой ввод"];
    if (phase === "idle") ["--vbar-1", "--vbar-2", "--vbar-3", "--voice-halo"].forEach((p) => btn.style.removeProperty(p));
    if (!btn.querySelector(sel)) btn.replaceChildren(make());
    btn.title = tr(en, ru);
    btn.setAttribute("aria-label", btn.title);
  }

  function renderMirror() {
    const active = phase === "recording" || phase === "polishing";
    composer.classList.toggle("voice-live-active", active);
    composer.classList.toggle("voice-polishing", phase === "polishing");
    mirror.hidden = !active;
    if (!active) return mirror.replaceChildren();

    const j = joinParts(before, live, after);
    view.settingInput = true;
    input.value = j.full;
    view.settingInput = false;
    grow();

    mirror.replaceChildren();
    if (before) mirror.append(el("span", "voice-fixed", before));
    if (j.lead) mirror.append(el("span", "voice-fixed", j.lead));
    if (j.mid) {
      mirror.append(el("span", "voice-interim", j.mid));
    } else {
      if (before && !/\s$/.test(before)) mirror.append(el("span", "voice-fixed", " "));
      mirror.append(el("span", "voice-interim voice-placeholder",
        phase === "polishing" ? tr("Finalizing…", "Завершаем…") : tr("Listening…", "Слушаю…")));
    }
    if (j.trail) mirror.append(el("span", "voice-fixed", j.trail));
    if (after) mirror.append(el("span", "voice-fixed", after));
    if (j.full.endsWith("\n")) mirror.append(document.createTextNode("\n"));
    input.scrollTop = input.scrollHeight;
    syncScroll();
  }

  function releaseAudio() {
    if (worklet) { try { worklet.port.onmessage = null; worklet.disconnect(); } catch {} worklet = null; }
    if (stream) { for (const t of stream.getTracks()) try { t.stop(); } catch {} stream = null; }
    if (ctx) { const c = ctx; ctx = null; c.close().catch(() => {}); }
  }

  function closeWs() {
    wsReady = false;
    finishWsWait(false);
    if (ws) { const s = ws; ws = null; try { s.close(); } catch {} }
  }

  function flushWs() {
    if (!wsReady || ws?.readyState !== WebSocket.OPEN) return;
    while (wsQueue.length) {
      try { ws.send(wsQueue.shift()); } catch { wsFailed = true; break; }
    }
  }

  function openWs(mySeq) {
    if (!window.umivoCloud) { wsFailed = true; return; }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    let sock;
    try { sock = new WebSocket(`${proto}//${location.host}/api/v1/audio/ws?future_context_ms=160`, ["gigastt-native-v4"]); }
    catch { wsFailed = true; return; }
    sock.binaryType = "arraybuffer";
    ws = sock;
    wsReady = false;

    sock.onmessage = (ev) => {
      if (mySeq !== seq || typeof ev.data !== "string") return;
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      if (m.type === "ready") { wsReady = wsEverReady = true; flushWs(); }
      else if (m.type === "partial" || m.type === "final") {
        const txt = typeof m.text === "string" ? m.text.trim() : "";
        if (txt) { live = txt; if (phase !== "idle") renderMirror(); }
        if (m.type === "final") finishWsWait(true, txt || live);
      } else if (m.type === "error") { wsReady = false; wsFailed = true; finishWsWait(false); }
    };
    sock.onclose = () => { if (ws === sock) { ws = null; wsReady = false; } finishWsWait(false); };
    sock.onerror = () => { wsReady = false; wsFailed = true; };
  }

  function waitWsFinal(ms = 1800) {
    if (!wsReady || ws?.readyState !== WebSocket.OPEN) return Promise.resolve({ ok: false, text: live });
    flushWs();
    return new Promise((resolve) => {
      const timer = setTimeout(() => finishWsWait(false), ms);
      resolveFinal = (v) => { clearTimeout(timer); resolve(v); };
      try { ws.send('{"type":"stop"}'); } catch { finishWsWait(false); }
    });
  }

  async function transcribeFallback(blob, signal) {
    const resp = await fetch(window.umivoCloud ? "/api/v1/audio/transcriptions" : "/api/audio/transcriptions", {
      method: "POST", credentials: "same-origin", signal, body: blob,
      headers: { "Content-Type": "audio/wav", ...(window.umivoCloud ? {} : (window.umivoAuthHeaders?.() || {})) },
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data?.error?.message || data?.error || `HTTP ${resp.status}`);
    return typeof data?.text === "string" ? data.text.trim() : "";
  }

  function finish(spoken) {
    phase = "idle";
    renderBtn();
    renderMirror();
    const j = joinParts(before, spoken, after);
    setInput(j.full, j.caret);
    grow();
    if ((spoken || "").trim()) {
      clearTimeout(settledTimer);
      input.classList.remove("voice-settled");
      void input.offsetWidth;
      input.classList.add("voice-settled");
      settledTimer = setTimeout(() => input.classList.remove("voice-settled"), 360);
    }
  }

  async function start() {
    if (phase !== "idle") return;
    if (!navigator.mediaDevices?.getUserMedia) {
      return toast(tr("Voice input requires HTTPS or localhost.", "Голосовой ввод доступен только по HTTPS или на localhost."));
    }
    const mySeq = ++seq;
    phase = "starting";
    window.umivoSuggestions?.editing();
    hidePopup();
    orig = input.value;
    sel0 = input.selectionStart ?? orig.length;
    sel1 = input.selectionEnd ?? orig.length;
    before = orig.slice(0, sel0);
    after = orig.slice(sel1);
    live = ""; ema = tick = 0; wsEverReady = wsFailed = false;
    resetBuffers();

    // 3-way parallel startup: WebSocket handshake + mic permission + AudioContext/Worklet load.
    closeWs();
    openWs(mySeq);
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    let audio;
    try { audio = new AudioCtx({ sampleRate: RATE }); } catch { audio = AudioCtx ? new AudioCtx() : null; }
    if (!audio?.audioWorklet || typeof AudioWorkletNode === "undefined") {
      audio?.close?.().catch(() => {}); closeWs();
      if (mySeq === seq) { phase = "idle"; renderBtn(); }
      return toast(tr("Audio capture is not supported in this browser.", "Запись аудио не поддерживается в этом браузере."));
    }
    const workletReady = audio.audioWorklet.addModule(WORKLET_URL, { credentials: "same-origin" });

    let mic;
    const micP = navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    try {
      [mic] = await Promise.all([micP, workletReady, audio.state === "suspended" ? audio.resume() : 0]);
    } catch (err) {
      micP.then((m) => m.getTracks().forEach((t) => t.stop()), () => {});
      audio.close().catch(() => {});
      if (mySeq !== seq) return;
      phase = "idle";
      closeWs();
      renderBtn();
      const n = err?.name || "";
      return toast(
        n === "NotAllowedError" || n === "PermissionDeniedError"
          ? tr("Microphone access denied — allow microphone permission in your browser.", "Нет доступа к микрофону — разрешите микрофон в настройках браузера.")
          : n === "NotFoundError" || n === "DevicesNotFoundError"
            ? tr("No microphone detected.", "Микрофон не найден.")
            : tr("Could not start microphone.", "Не удалось запустить микрофон."),
      );
    }
    if (mySeq !== seq) { mic.getTracks().forEach((t) => t.stop()); audio.close().catch(() => {}); return closeWs(); }

    let node;
    try {
      node = new AudioWorkletNode(audio, "umivo-pcm16-processor", { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1 });
      node.port.onmessage = (ev) => {
        if (mySeq !== seq || phase === "idle") return;
        if (typeof ev.data === "number") return phase === "recording" && paintLevel(ev.data);
        if (!(ev.data instanceof ArrayBuffer) || !ev.data.byteLength) return;
        const buf = ev.data;
        totalBytes += buf.byteLength;
        if (pcmBytes < MAX_BYTES) {
          const keep = buf.byteLength <= MAX_BYTES - pcmBytes ? buf : buf.slice(0, MAX_BYTES - pcmBytes);
          pcmChunks.push(keep);
          pcmBytes += keep.byteLength;
        }
        if (!wsFailed) { wsQueue.push(buf); flushWs(); }
      };
      const gain = audio.createGain();
      gain.gain.value = 0;
      audio.createMediaStreamSource(mic).connect(node).connect(gain).connect(audio.destination);
    } catch {
      try { node?.disconnect?.(); } catch {}
      mic.getTracks().forEach((t) => t.stop());
      audio.close().catch(() => {});
      closeWs();
      if (mySeq === seq) { phase = "idle"; renderBtn(); }
      return toast(tr("Could not start microphone.", "Не удалось запустить микрофон."));
    }
    stream = mic; ctx = audio; worklet = node;
    phase = "recording";
    renderBtn(); renderMirror(); input.focus(); flushWs();
  }

  async function stop() {
    if (phase !== "recording") return;
    const mySeq = seq;
    phase = "polishing";
    renderBtn(); renderMirror();
    if (worklet) {
      try { worklet.port.postMessage("flush"); } catch {}
      await new Promise((r) => setTimeout(r, 12));
      if (mySeq !== seq) return;
    }
    releaseAudio();
    const res = await waitWsFinal();
    closeWs();
    if (mySeq !== seq) return;

    let final = (res.text || live || "").trim();
    if (final && final !== live) { live = final; renderMirror(); }
    if ((totalBytes < MIN_BYTES && !final) || (wsEverReady && !wsFailed && res.ok)) {
      resetBuffers();
      return finish(final);
    }

    abortCtrl = new AbortController();
    const { signal } = abortCtrl;
    try {
      if (pcmBytes >= MIN_BYTES) {
        final = (await transcribeFallback(wavBlob(pcmChunks, pcmBytes), signal)) || final;
      }
    } catch (err) {
      if (mySeq !== seq || signal.aborted) return;
      if (!final) toast(err?.message || tr("Voice recognition failed.", "Не удалось распознать речь."));
    } finally {
      if (abortCtrl?.signal === signal) abortCtrl = null;
      resetBuffers();
    }
    if (mySeq === seq) finish(final);
  }

  function cancel() {
    if (phase === "idle") return;
    seq += 1;
    try { abortCtrl?.abort(); } catch {}
    abortCtrl = null;
    releaseAudio(); closeWs(); resetBuffers();
    live = ""; phase = "idle";
    renderBtn(); renderMirror();
    view.settingInput = true; input.value = orig; view.settingInput = false;
    input.setSelectionRange(sel0, sel1);
    grow();
  }

  const toggle = () => {
    if (phase === "recording") void stop();
    else if (phase === "starting") cancel();
    else if (phase === "idle") void start();
  };
  btn.addEventListener("click", toggle);
  input.addEventListener("scroll", syncScroll, { passive: true });
  window.addEventListener("pagehide", () => { if (phase !== "idle") cancel(); });
  renderBtn();

  window.umivoVoice = {
    active: () => phase !== "idle",
    recording: () => phase === "recording",
    polishing: () => phase === "polishing",
    toggle, start, stop, cancel,
  };
})();
