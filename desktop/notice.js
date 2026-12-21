// Umivo's own notice card for background replies: never steals focus and clears when returning to the app.
const path = require("node:path");
const WIDTH = 384, HEIGHT = 320, GAP = 6;

function createNotices({ BrowserWindow, screen, platform = process.platform, onOpen = () => {} }) {
  let win = null, ready = null, clearGen = 0;
  const live = () => (win && !win.isDestroyed() ? win : null);

  function place() {
    const w = live();
    if (!w) return;
    const area = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
    w.setBounds({ x: Math.round(area.x + area.width - WIDTH - GAP), y: Math.round(area.y + GAP), width: WIDTH, height: HEIGHT });
  }

  function open() {
    if (live()) return ready;
    win = new BrowserWindow({
      width: WIDTH, height: HEIGHT, show: false, frame: false, transparent: true, backgroundColor: "#00000000",
      hasShadow: false, resizable: false, movable: false, minimizable: false, maximizable: false,
      fullscreenable: false, skipTaskbar: true, focusable: false, alwaysOnTop: true, acceptFirstMouse: true,
      title: "Umivo notice", ...(platform === "darwin" ? { type: "panel" } : {}),
      webPreferences: { preload: path.join(__dirname, "notice-preload.js"), contextIsolation: true,
        nodeIntegration: false, sandbox: true, autoplayPolicy: "no-user-gesture-required", backgroundThrottling: false },
    });
    win.umivoNotice = true;
    win.setAlwaysOnTop?.(true, "floating");
    win.setVisibleOnAllWorkspaces?.(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
    win.setIgnoreMouseEvents?.(true, { forward: true });
    win.webContents.setWindowOpenHandler?.(() => ({ action: "deny" }));
    win.webContents.on?.("will-navigate", (e) => e.preventDefault());
    win.webContents.on?.("will-redirect", (e) => e.preventDefault());
    ready = new Promise((resolve) => {
      let settled = false;
      const done = (ok) => { if (!settled) { settled = true; resolve(ok); } };
      win.webContents.once("did-finish-load", () => done(true));
      win.webContents.once?.("did-fail-load", () => {
        const failed = win;
        win = null; ready = null;
        try { if (failed && !failed.isDestroyed?.()) failed.destroy(); } catch {}
        done(false);
      });
      win.on("closed", () => { win = null; ready = null; done(false); });
    });
    Promise.resolve(win.loadFile(path.join(__dirname, "notice.html"))).catch(() => {});
    return ready;
  }

  return {
    async show(note) {
      const gen = clearGen;
      if (!(await open()) || gen !== clearGen) return;
      live()?.webContents.send("notice", note);
    },
    resized(sender, value) {
      const w = live();
      if (!w || sender !== w.webContents) return;
      if (!Number(value)) return void w.hide();
      if (w.isVisible()) return;
      place(); w.showInactive();
    },
    pointer(sender, over) {
      const w = live();
      if (w && sender === w.webContents) w.setIgnoreMouseEvents?.(!over, { forward: true });
    },
    clicked(sender, id) {
      const w = live();
      if (w && sender === w.webContents) onOpen(String(id || ""));
    },
    clear() { clearGen += 1; live()?.webContents.send("clear"); },
    close() { clearGen += 1; live()?.destroy(); },
    get window() { return win; },
  };
}

module.exports = { createNotices };
