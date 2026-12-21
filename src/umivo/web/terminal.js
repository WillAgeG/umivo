// A terminal screen for the integrated shell: enough of xterm (colours, cursor movement, scroll regions, the
// alternate screen, wide characters) for shells, git, test runners and full-screen programs like less, vim or htop.
// Plain JavaScript with no dependency, like the rest of the page. The screen model has no DOM in it, so it is
// tested on its own; render() draws it.
(() => {
  const BASE16 = ["#1e1e1e", "#cd3131", "#0dbc79", "#e5e510", "#2472c8", "#bc3fbc", "#11a8cd", "#e5e5e5",
    "#666666", "#f14c4c", "#23d18b", "#f5f543", "#3b8eea", "#d670d6", "#29b8db", "#ffffff"];
  const CUBE = [0, 95, 135, 175, 215, 255];
  const palette = (n) => {
    if (n < 16) return BASE16[n];
    if (n < 232) {
      const i = n - 16;
      return `rgb(${CUBE[Math.floor(i / 36)]},${CUBE[Math.floor(i / 6) % 6]},${CUBE[i % 6]})`;
    }
    const g = 8 + (n - 232) * 10;
    return `rgb(${g},${g},${g})`;
  };
  // the characters that take two columns: CJK, Hangul, fullwidth forms and most emoji
  const wide = (code) => code >= 0x1100 && (code <= 0x115f || code === 0x2329 || code === 0x232a
    || (code >= 0x2e80 && code <= 0xa4cf && code !== 0x303f) || (code >= 0xac00 && code <= 0xd7a3)
    || (code >= 0xf900 && code <= 0xfaff) || (code >= 0xfe30 && code <= 0xfe4f) || (code >= 0xff00 && code <= 0xff60)
    || (code >= 0xffe0 && code <= 0xffe6) || (code >= 0x1f300 && code <= 0x1f64f)
    || (code >= 0x1f900 && code <= 0x1f9ff) || (code >= 0x20000 && code <= 0x3fffd));
  const PLAIN = Object.freeze({ fg: null, bg: null, bold: false, dim: false, italic: false, underline: false,
    inverse: false });
  const BLANK_PLAIN = Object.freeze({ ch: " ", attr: PLAIN });
  const blank = (attr) => (attr === PLAIN ? BLANK_PLAIN : { ch: " ", attr });
  const ROW_VER = new WeakMap(), STYLE_NORMAL = new WeakMap(), STYLE_CURSOR = new WeakMap();
  let nextRowVer = 1;
  const touch = (line) => { ROW_VER.set(line, ++nextRowVer); return line; };

  class Screen {
    constructor(rows = 24, cols = 80, respond = () => {}) {
      this.respond = respond;                 // what the terminal answers (cursor position, device attributes)
      this.scrollbackMax = 3000;
      this.rows = rows; this.cols = cols;
      this.reset();
    }
    reset() {
      this.attr = PLAIN;
      this.main = this.grid(this.rows);
      this.alt = null;
      this.lines = this.main;
      this.scrollback = []; this.scrolledOut = 0;
      this.x = 0; this.y = 0; this.pendingWrap = false;
      this.top = 0; this.bottom = this.rows - 1;
      this.saved = { x: 0, y: 0, attr: PLAIN };
      this.cursorVisible = true; this.appCursor = false; this.bracketedPaste = false;
      this.state = "text"; this.params = ""; this.osc = "";
      this.title = "";
      this.version = (this.version || 0) + 1;
    }
    grid(n) { return Array.from({ length: n }, () => this.row()); }
    row(attr = PLAIN) { return touch(new Array(this.cols).fill(blank(attr))); }
    resize(rows, cols) {
      rows = Math.max(2, rows | 0); cols = Math.max(10, cols | 0);
      if (rows === this.rows && cols === this.cols) return;
      const fit = (lines) => {
        for (const line of lines) {
          if (line.length > cols) { line.length = cols; touch(line); }
          else if (line.length < cols) { while (line.length < cols) line.push(BLANK_PLAIN); touch(line); }
        }
      };
      this.cols = cols;
      fit(this.main); fit(this.scrollback); if (this.alt) fit(this.alt);
      const adjust = (lines, isMain) => {
        while (lines.length > rows) {
          // keep the cursor's line in sight: the lines above it go to the scrollback first
          if (this.lines === lines && this.y > 0) {
            const gone = lines.shift();
            if (isMain) this.scrollback.push(gone);
            this.y -= 1;
          } else lines.pop();
        }
        while (lines.length < rows) {
          if (isMain && this.lines === lines && this.scrollback.length) {
            lines.unshift(this.scrollback.pop()); this.y++;
          } else lines.push(this.row());
        }
      };
      adjust(this.main, true); if (this.alt) adjust(this.alt, false);
      this.rows = rows; this.top = 0; this.bottom = rows - 1;
      this.x = Math.min(this.x, cols - 1); this.y = Math.min(this.y, rows - 1); this.pendingWrap = false;
      // a cursor saved before the resize (ESC 7, CSI s, the alternate screen) is restored onto this screen
      this.saved = { ...this.saved, x: Math.min(this.saved.x, cols - 1), y: Math.min(this.saved.y, rows - 1) };
      this.version++;
    }
    scrollUp(n = 1, top = this.top, bottom = this.bottom) {
      // Scrolling past the region's height would only push newly blank rows into scrollback.
      const count = Math.min(n, bottom - top + 1);
      const bg = this.bgOnly();
      for (let i = 0; i < count; i++) {
        const gone = this.lines.splice(top, 1)[0];
        if (this.lines === this.main && top === 0) {
          this.scrollback.push(gone);
          if (this.scrollback.length > this.scrollbackMax) { this.scrollback.shift(); this.scrolledOut++; }
        }
        this.lines.splice(bottom, 0, this.row(bg));
      }
    }
    scrollDown(n = 1, top = this.top, bottom = this.bottom) {
      const count = Math.min(n, bottom - top + 1);
      const bg = this.bgOnly();
      for (let i = 0; i < count; i++) {
        this.lines.splice(bottom, 1);
        this.lines.splice(top, 0, this.row(bg));
      }
    }
    bgOnly() { return this.attr.bg === null ? PLAIN : Object.freeze({ ...PLAIN, bg: this.attr.bg }); }
    newline() {
      if (this.y === this.bottom) this.scrollUp();
      else if (this.y < this.rows - 1) this.y++;
    }
    put(ch) {
      const code = ch.codePointAt(0), width = wide(code) ? 2 : 1;
      if (this.pendingWrap || this.x + width > this.cols) { this.x = 0; this.newline(); this.pendingWrap = false; }
      const line = this.lines[this.y];
      line[this.x] = { ch, attr: this.attr };
      if (width === 2 && this.x + 1 < this.cols) line[this.x + 1] = { ch: "", attr: this.attr };
      touch(line);
      this.x += width;
      if (this.x >= this.cols) { this.x = this.cols - 1; this.pendingWrap = true; }
    }
    write(data) {
      for (const ch of String(data)) this.step(ch);
      this.version++;
    }
    step(ch) {
      const state = this.state;
      if (state === "esc") return this.escape(ch);
      if (state === "csi") {
        if (/[0-9;?>=!:<]/.test(ch)) { this.params += ch; return; }
        if (ch >= " " && ch <= "/") { this.params += ch; return; }   // intermediate bytes, as in CSI ! p
        this.state = "text";
        return this.csi(ch, this.params);
      }
      if (state === "osc") {
        if (ch === "\x07") { this.endOsc(); return; }
        if (ch === "\x1b") { this.state = "osc-esc"; return; }
        if (this.osc.length < 4000) this.osc += ch;
        return;
      }
      if (state === "osc-esc") { this.endOsc(); if (ch !== "\\") this.step(ch); return; }
      if (state === "charset") { this.state = "text"; return; }
      switch (ch) {
        case "\x1b": this.state = "esc"; return;
        case "\r": this.x = 0; this.pendingWrap = false; return;
        case "\n": case "\x0b": case "\x0c": this.pendingWrap = false; this.newline(); return;
        case "\b": if (this.x > 0) this.x--; this.pendingWrap = false; return;
        case "\t": this.x = Math.min(this.cols - 1, (Math.floor(this.x / 8) + 1) * 8); return;
        case "\x07": case "\x00": case "\x0e": case "\x0f": return;
        default:
          if (ch < " " || ch === "\x7f") return;
          this.put(ch);
      }
    }
    endOsc() {
      const [code, ...rest] = this.osc.split(";");
      if (code === "0" || code === "2") this.title = rest.join(";");
      this.osc = ""; this.state = "text";
    }
    escape(ch) {
      this.state = "text";
      switch (ch) {
        case "[": this.state = "csi"; this.params = ""; return;
        case "]": this.state = "osc"; this.osc = ""; return;
        case "(": case ")": case "*": case "+": this.state = "charset"; return;
        case "7": this.saved = { x: this.x, y: this.y, attr: this.attr }; return;
        case "8": ({ x: this.x, y: this.y, attr: this.attr } = this.saved); this.pendingWrap = false; return;
        case "D": this.newline(); return;
        case "E": this.x = 0; this.newline(); return;
        case "M": if (this.y === this.top) this.scrollDown(); else if (this.y > 0) this.y--; return;
        case "c": this.reset(); return;
        default:
      }
    }
    clear(line, from, to) {
      if (from < to) { line.fill(blank(this.bgOnly()), from, to); touch(line); }
    }
    csi(final, raw) {
      const priv = raw.startsWith("?");
      const args = raw.replace(/^[?>=!]/, "").split(";").map((v) => parseInt(v, 10));
      const n = (i = 0, d = 1) => (Number.isFinite(args[i]) && args[i] > 0 ? args[i] : d);
      const line = this.lines[this.y];
      this.pendingWrap = false;
      switch (final) {
        case "A": this.y = Math.max(this.y < this.top ? 0 : this.top, this.y - n()); break;
        case "B": case "e": this.y = Math.min(this.y > this.bottom ? this.rows - 1 : this.bottom, this.y + n()); break;
        case "C": case "a": this.x = Math.min(this.cols - 1, this.x + n()); break;
        case "D": this.x = Math.max(0, this.x - n()); break;
        case "E": this.x = 0; this.y = Math.min(this.rows - 1, this.y + n()); break;
        case "F": this.x = 0; this.y = Math.max(0, this.y - n()); break;
        case "G": case "`": this.x = Math.min(this.cols - 1, n() - 1); break;
        case "d": this.y = Math.min(this.rows - 1, n() - 1); break;
        case "H": case "f": this.y = Math.min(this.rows - 1, n(0) - 1); this.x = Math.min(this.cols - 1,
          n(1) - 1); break;
        case "J": {
          const mode = args[0] || 0;
          if (mode === 0) { this.clear(line, this.x,
            this.cols); for (let r = this.y + 1; r < this.rows; r++) this.clear(this.lines[r], 0, this.cols); }
          else if (mode === 1) { this.clear(line, 0,
            this.x + 1); for (let r = 0; r < this.y; r++) this.clear(this.lines[r], 0, this.cols); }
          else if (mode === 2 || mode === 3) {
            for (let r = 0; r < this.rows; r++) this.clear(this.lines[r], 0, this.cols);
            if (mode === 3) { this.scrollback = []; this.scrolledOut = 0; }
          }
          break;
        }
        case "K": {
          const mode = args[0] || 0;
          if (mode === 0) this.clear(line, this.x, this.cols);
          else if (mode === 1) this.clear(line, 0, this.x + 1);
          else this.clear(line, 0, this.cols);
          break;
        }
        case "L": if (this.y >= this.top && this.y <= this.bottom) this.scrollDown(n(), this.y, this.bottom); break;
        case "M": if (this.y >= this.top && this.y <= this.bottom) this.scrollUp(n(), this.y, this.bottom); break;
        case "P": {
          const fill = blank(this.bgOnly());
          line.splice(this.x, Math.min(n(), this.cols - this.x));
          while (line.length < this.cols) line.push(fill);
          touch(line); break;
        }
        case "@": {
          const end = Math.min(this.x + n(), this.cols);
          line.copyWithin(end, this.x);
          this.clear(line, this.x, end);
          break;
        }
        case "X": this.clear(line, this.x, Math.min(this.cols, this.x + n())); break;
        case "S": this.scrollUp(n()); break;
        case "T": this.scrollDown(n()); break;
        case "r": {
          const top = n(0) - 1, bottom = (Number.isFinite(args[1]) && args[1] > 0 ? args[1] : this.rows) - 1;
          if (top < bottom && bottom < this.rows) { this.top = top; this.bottom = bottom; this.x = 0; this.y = 0; }
          break;
        }
        case "s": this.saved = { x: this.x, y: this.y, attr: this.attr }; break;
        case "u": ({ x: this.x, y: this.y, attr: this.attr } = this.saved); break;
        case "m": this.sgr(raw === "" ? [0] : args); break;
        case "n": if (args[0] === 6) this.respond(`\x1b[${this.y + 1};${this.x + 1}R`);
          else if (args[0] === 5) this.respond("\x1b[0n"); break;
        case "c": if (!raw.startsWith(">")) this.respond("\x1b[?1;2c"); break;
        case "h": case "l": if (priv) this.mode(args, final === "h"); break;
        default:
      }
    }
    mode(args, on) {
      for (const m of args) {
        if (m === 25) this.cursorVisible = on;
        else if (m === 1) this.appCursor = on;
        else if (m === 2004) this.bracketedPaste = on;
        else if (m === 1049 || m === 1047 || m === 47) {
          if (on && !this.alt) {
            if (m === 1049) this.saved = { x: this.x, y: this.y, attr: this.attr };
            this.alt = this.grid(this.rows); this.lines = this.alt;
            this.top = 0; this.bottom = this.rows - 1;
          } else if (!on && this.alt) {
            this.alt = null; this.lines = this.main;
            this.top = 0; this.bottom = this.rows - 1;
            if (m === 1049) ({ x: this.x, y: this.y, attr: this.attr } = this.saved);
          }
        }
      }
    }
    sgr(args) {
      const a = { ...this.attr };
      for (let i = 0; i < args.length; i++) {
        const v = Number.isFinite(args[i]) ? args[i] : 0;
        if (v === 0) Object.assign(a, PLAIN);
        else if (v === 1) a.bold = true;
        else if (v === 2) a.dim = true;
        else if (v === 3) a.italic = true;
        else if (v === 4) a.underline = true;
        else if (v === 7) a.inverse = true;
        else if (v === 22) { a.bold = false; a.dim = false; }
        else if (v === 23) a.italic = false;
        else if (v === 24) a.underline = false;
        else if (v === 27) a.inverse = false;
        else if (v >= 30 && v <= 37) a.fg = palette(v - 30);
        else if (v >= 90 && v <= 97) a.fg = palette(v - 90 + 8);
        else if (v === 39) a.fg = null;
        else if (v >= 40 && v <= 47) a.bg = palette(v - 40);
        else if (v >= 100 && v <= 107) a.bg = palette(v - 100 + 8);
        else if (v === 49) a.bg = null;
        else if (v === 38 || v === 48) {
          const key = v === 38 ? "fg" : "bg";
          if (args[i + 1] === 5 && Number.isFinite(args[i + 2])) { a[key] = palette(args[i + 2] & 255); i += 2; }
          else if (args[i + 1] === 2) {
            const [r, g, b] = [args[i + 2], args[i + 3], args[i + 4]].map((c) => (Number.isFinite(c) ? c & 255 : 0));
            a[key] = `rgb(${r},${g},${b})`; i += 4;
          }
        }
      }
      this.attr = Object.freeze(a);
    }
    // the visible text, for tests and for copying the screen
    text(withScrollback = false) {
      const rows = withScrollback && this.lines === this.main ? [...this.scrollback, ...this.lines] : this.lines;
      return rows.map((l) => l.map((c) => c.ch).join("").replace(/\s+$/, "")).join("\n").replace(/\n+$/, "");
    }
    // the screen as HTML-free rows of runs: [{text, style}] per line, the cursor marked
    runs(withScrollback = true) {
      const lines = withScrollback && this.lines === this.main ? [...this.scrollback, ...this.lines] : this.lines;
      const offset = lines.length - this.rows;
      return lines.map((line, r) => rowRuns(line, this.cursorVisible && r - offset === this.y ? this.x : -1));
    }
  }

  function rowRuns(line, cursorCol) {
    const out = [];
    for (let c = 0; c < line.length; c++) {
      const cell = line[c];
      if (cell.ch === "") continue;
      const cursor = c === cursorCol, style = styleOf(cell.attr, cursor), last = out[out.length - 1];
      if (last && last.style === style && !cursor && !last.cursor) last.text += cell.ch;
      else out.push({ text: cell.ch, style, cursor });
    }
    return out;
  }

  function styleOf(a, cursor) {
    const cache = cursor ? STYLE_CURSOR : STYLE_NORMAL;
    let css = cache.get(a);
    if (css !== undefined) return css;
    let fg = a.fg, bg = a.bg;
    if (a.inverse !== cursor) { const f = fg; fg = bg || "var(--term-bg)"; bg = f || "var(--term-fg)"; }
    const parts = [];
    if (fg) parts.push(`color:${fg}`);
    if (bg) parts.push(`background:${bg}`);
    if (a.bold) parts.push("font-weight:700");
    if (a.dim) parts.push("opacity:.65");
    if (a.italic) parts.push("font-style:italic");
    if (a.underline) parts.push("text-decoration:underline");
    cache.set(a, css = parts.join(";"));
    return css;
  }

  const ARROWS = { ArrowUp: "A", ArrowDown: "B", ArrowRight: "C", ArrowLeft: "D", Home: "H", End: "F" };
  const CTRL = { " ": "\x00", "@": "\x00", "[": "\x1b", "\\": "\x1c", "]": "\x1d", "/": "\x1f", "_": "\x1f" };
  const KEYS = { Enter: "\r", Backspace: "\x7f", Escape: "\x1b", Delete: "\x1b[3~", PageUp: "\x1b[5~",
    PageDown: "\x1b[6~", Insert: "\x1b[2~", F1: "\x1bOP", F2: "\x1bOQ", F3: "\x1bOR", F4: "\x1bOS", F5: "\x1b[15~",
    F6: "\x1b[17~", F7: "\x1b[18~", F8: "\x1b[19~", F9: "\x1b[20~", F10: "\x1b[21~", F11: "\x1b[23~",
    F12: "\x1b[24~" };

  // Keys as a terminal sends them.
  function keyInput(event, screen) {
    if (event.metaKey || event.isComposing) return "";
    const app = screen && screen.appCursor;
    let value = ARROWS[event.key] ? (app ? "\x1bO" : "\x1b[") + ARROWS[event.key]
      : event.key === "Tab" ? (event.shiftKey ? "\x1b[Z" : "\t")
      : KEYS[event.key] || (event.key.length === 1 || /^\p{L}$/u.test(event.key) ? event.key : "");
    if (event.ctrlKey && !event.altKey) {
      const codeMatch = /^Key([A-Z])$/.exec(event.code || "");
      const k = /^[a-z]$/i.test(event.key) ? event.key : (codeMatch ? codeMatch[1] : event.key);
      if (/^[a-z]$/i.test(k)) value = String.fromCharCode(k.toUpperCase().charCodeAt(0) - 64);
      else if (k in CTRL) value = CTRL[k];
    }
    if (event.altKey && value && !event.ctrlKey) value = "\x1b" + value;
    return value;
  }

  // Draws a Screen into an element: one div per line, spans per run of the same look. Only lines that changed are
  // written again.
  function render(screen, node) {
    const atEnd = node.scrollHeight - node.scrollTop - node.clientHeight < 30;
    const isMain = screen.lines === screen.main, sb = isMain ? screen.scrollback : [];
    const sbLen = sb.length, total = sbLen + screen.lines.length;
    const prev = node._termState;
    if (isMain && prev?.screen === screen && prev.isMain) {
      const shifted = screen.scrolledOut - prev.scrolledOut;
      if (shifted > 0 && shifted < node.childElementCount) {
        for (let k = 0; k < shifted; k++) node.firstElementChild.remove();
      }
    }
    node._termState = { screen, isMain, scrolledOut: screen.scrolledOut };
    while (node.childElementCount > total) node.lastElementChild.remove();
    if (node.childElementCount < total) {
      const frag = document.createDocumentFragment();
      for (let k = node.childElementCount; k < total; k++) frag.append(document.createElement("div"));
      node.append(frag);
    }
    const children = node.children, curRow = screen.cursorVisible ? sbLen + screen.y : -1;
    for (let i = 0; i < total; i++) {
      const line = i < sbLen ? sb[i] : screen.lines[i - sbLen];
      const cursorCol = i === curRow ? screen.x : -1, ver = ROW_VER.get(line) || 0, div = children[i];
      if (div._line === line && div._ver === ver && div._cursor === cursorCol) continue;
      div._line = line; div._ver = ver; div._cursor = cursorCol;
      const runs = rowRuns(line, cursorCol);
      if (!runs.length) div.textContent = " ";
      else if (runs.length === 1 && !runs[0].style && !runs[0].cursor) div.textContent = runs[0].text;
      else div.replaceChildren(...runs.map((run) => {
        if (!run.style && !run.cursor) return document.createTextNode(run.text);
        const span = document.createElement("span");
        span.textContent = run.text;
        if (run.style) span.style.cssText = run.style;
        if (run.cursor) span.className = "cursor";
        return span;
      }));
    }
    if (atEnd) node.scrollTop = node.scrollHeight;
  }

  const api = { Screen, keyInput, render, wide };
  if (typeof module !== "undefined") module.exports = api;
  else globalThis.UmivoTerminal = api;
})();
