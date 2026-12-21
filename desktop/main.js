// Umivo's desktop app: a window around `umivo web`.
// The shell starts `umivo web --background` and shows its page; the server outlives the app until idle.
const { app, BrowserWindow, Menu, dialog, ipcMain, shell, nativeImage, nativeTheme, screen, systemPreferences } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const pkg = require("./package.json");
const recovery = require("./recovery");
const { createNotices } = require("./notice");
const {
  readLocalUpdateMeta, readActiveCoreOverlay, activateCoreOverlay, clearActiveCoreOverlay, pruneStaleCoreOverlays,
} = require("./core-overlay");
const {
  createUmivoUpdater, startBackgroundChecks, AUTO_CHECK_INITIAL_DELAY_MS, AUTO_CHECK_INTERVAL_MS,
} = require("./updates");

let electronAutoUpdater = null;
try { ({ autoUpdater: electronAutoUpdater } = require("electron-updater")); } catch { electronAutoUpdater = null; }

const ICON = path.join(__dirname, "build", process.platform === "win32" ? "icon.ico" : "icon.png");
const DOCK_ICON = path.join(__dirname, "build", "icon-mac.png");
const DEVELOPMENT = !app.isPackaged || Boolean(pkg.umivoDevelopment);
const SMOKE = process.env.UMIVO_DESKTOP_SMOKE === "1";
const INSTALL = "https://umivo.pro";
const CLI_MISSING_ERR = "Встроенный CLI не найден. Переустановите Umivo или выберите существующий CLI для разработки.";

if (process.platform === "win32" && typeof app.setAppUserModelId === "function") {
  app.setAppUserModelId("pro.umivo.desktop");
}

let win = null, unseenTurns = 0, serviceBin = null, restarting = null, serviceStale = false;
let address = null, allowedOrigin = null, stopUpdateChecks = null, keepServerTimer = null;
let lastMenuUpdateKey = "idle", stateCache = null, stateCachePath = "";
let activeCoreOverlay = null;
const bundledVersion = app.getVersion?.() || pkg.version || "0.0.0";
const localUpdateMeta = readLocalUpdateMeta(process.resourcesPath || __dirname, pkg);
const coreUpdatesDir = () => path.join(app.getPath("userData"), "core-updates");
const effectiveVersion = () => activeCoreOverlay?.version || bundledVersion;

function serviceEnv(overlayDir = activeCoreOverlay?.dir || "") {
  const env = { ...process.env };
  if (overlayDir) env.UMIVO_CORE_OVERLAY = overlayDir;
  else delete env.UMIVO_CORE_OVERLAY;
  // Let browser_tool reuse Electron's built-in Node.js (ELECTRON_RUN_AS_NODE=1 only for the Playwright driver subprocess).
  if (process.execPath) env.UMIVO_ELECTRON_NODE_PATH = process.execPath;
  return env;
}

function initActiveCoreOverlay() {
  if (!app.isPackaged || !localUpdateMeta.runtimeCompat) {
    activeCoreOverlay = null;
    return null;
  }
  const dir = coreUpdatesDir();
  activeCoreOverlay = readActiveCoreOverlay(dir, { bundledVersion, runtimeCompat: localUpdateMeta.runtimeCompat });
  if (!activeCoreOverlay) {
    pruneStaleCoreOverlays(dir);
  } else if (process.platform === "darwin" && typeof app.setAboutPanelOptions === "function") {
    try { app.setAboutPanelOptions({ applicationVersion: activeCoreOverlay.version }); } catch { /* ignore */ }
  }
  return activeCoreOverlay;
}

function verifyCoreOverlayCandidate(stagedDir, expectedVersion) {
  const bin = serviceBin || findUmivo();
  if (!bin) return Promise.resolve(false);
  return new Promise((resolve) => {
    let out = "", settled = false;
    const finish = (ok) => { if (!settled) { settled = true; clearTimeout(timer); resolve(ok); } };
    const isWinBatch = process.platform === "win32" && /\.(cmd|bat)$/i.test(bin);
    const child = isWinBatch
      ? spawn(process.env.ComSpec || "cmd.exe", ["/d", "/s", "/c", `""${bin}" --version"`],
          { cwd: os.tmpdir(), env: serviceEnv(stagedDir), stdio: ["ignore", "pipe", "ignore"], windowsHide: true, windowsVerbatimArguments: true })
      : spawn(bin, ["--version"], { cwd: os.tmpdir(), env: serviceEnv(stagedDir), stdio: ["ignore", "pipe", "ignore"], windowsHide: true });
    const timer = setTimeout(() => { try { child.kill(); } catch { /* ignore */ } finish(false); }, 10_000);
    child.on("error", () => finish(false));
    child.stdout?.on("data", (chunk) => { if (out.length < 4096) out += chunk; });
    child.on("close", (code) => {
      const esc = String(expectedVersion || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      finish(code === 0 && Boolean(esc) && new RegExp(`\\b${esc}\\b`).test(out));
    });
  });
}

const liveWin = () => (win && !win.isDestroyed() ? win : null);
const winDialog = (fn, opts) => (liveWin() ? fn(win, opts) : fn(opts));
const canAccess = (file, mode = fs.constants.X_OK) => {
  if (!file) return false;
  try { fs.accessSync(file, mode); return true; } catch { return false; }
};
function openSafeExternal(target) {
  try {
    const u = new URL(String(target || ""));
    if (u.protocol === "http:" || u.protocol === "https:") shell.openExternal(u.href).catch(() => {});
  } catch { /* ignore malformed URLs */ }
}

function isMacBundleSigned() {
  return process.platform === "darwin" && Boolean(localUpdateMeta.macSigned);
}

// An app started from Finder/launcher lacks the shell's PATH, so standard install locations are checked too.
function findUmivo() {
  const isWin = process.platform === "win32";
  const exe = isWin ? "umivo.exe" : "umivo";
  if (process.env.UMIVO_BIN) return process.env.UMIVO_BIN;
  const resDir = process.resourcesPath || __dirname;
  const direct = [
    ...(!app.isPackaged ? [[path.join(__dirname, "..", ".venv", isWin ? "Scripts" : "bin", exe), fs.constants.X_OK]] : []),
    [path.join(resDir, "umivo", exe), fs.constants.X_OK],
    ...(isWin ? [[path.join(resDir, "umivo", "umivo.cmd"), fs.constants.R_OK]] : []),
    [readState().cli, fs.constants.X_OK],
  ];
  for (const [candidate, mode] of direct) if (canAccess(candidate, mode)) return candidate;
  const dirs = [...(process.env.PATH || "").split(path.delimiter), path.join(os.homedir(), ".local", "bin"),
    ...(isWin ? [] : ["/opt/homebrew/bin", "/usr/local/bin"])];
  const names = isWin ? ["umivo.exe", "umivo.cmd", "umivo"] : ["umivo"];
  for (const dir of dirs) {
    if (!dir) continue;
    for (const name of names) {
      const candidate = path.join(dir, name);
      if (canAccess(candidate)) return candidate;
    }
  }
  return null;
}

const statePath = () => path.join(app.getPath("userData"), "state.json");
const recoveryPath = () => path.join(app.getPath("userData"), "draft-recovery.json");

function readState() {
  const file = statePath();
  if (stateCache && stateCachePath === file) return stateCache;
  try {
    const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
    stateCache = parsed && typeof parsed === "object" ? parsed : {};
  } catch { stateCache = {}; }
  stateCachePath = file;
  return stateCache;
}

function remember(changes) {
  const file = statePath();
  stateCache = { ...readState(), ...changes };
  stateCachePath = file;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(stateCache) + "\n");
  } catch { /* not worth stopping for */ }
}

const isFolder = (folder) => {
  try { return typeof folder === "string" && fs.statSync(folder).isDirectory(); } catch { return false; }
};
const selectedFolder = () => { const { folder } = readState(); return isFolder(folder) ? folder : null; };
const lastFolder = () => selectedFolder() || os.homedir();
const rememberFolder = (folder) => { if (folder === null || isFolder(folder)) remember({ folder }); };

// Resolves to the page's address and whether a busy older build is still serving it.
function startServer(bin, overlayDir = activeCoreOverlay?.dir || "") {
  return new Promise((resolve, reject) => {
    let out = "", err = "", settled = false;
    const done = (fn, value) => { if (!settled) { settled = true; clearTimeout(timer); fn(value); } };
    const isWinBatch = process.platform === "win32" && /\.(cmd|bat)$/i.test(bin);
    const env = serviceEnv(overlayDir);
    const run = isWinBatch
      ? spawn(process.env.ComSpec || "cmd.exe", ["/d", "/s", "/c", `""${bin}" web --background"`],
          { cwd: lastFolder(), env, stdio: ["ignore", "pipe", "pipe"], windowsHide: true, windowsVerbatimArguments: true })
      : spawn(bin, ["web", "--background"], { cwd: lastFolder(), env, stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
    const timer = setTimeout(() => { run.kill(); done(reject, new Error("Local service startup timed out (45 seconds).")); }, 45000);
    run.on("error", (error) => done(reject, error));
    run.stdout.on("data", (chunk) => { if (out.length < 65536) out += chunk; });
    run.stderr.on("data", (chunk) => { err = (err + chunk).slice(-4000); });
    run.on("close", (code) => {
      try {
        const server = JSON.parse(out.split("\n")[0]);
        const url = new URL(server.url);
        if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || !url.searchParams.get("token")) {
          throw new Error("The CLI returned an invalid local service address.");
        }
        done(resolve, { url: url.href, stale: server.stale === true });
      } catch {
        done(reject, new Error(err.trim() || `umivo web --background exited with status ${code}`));
      }
    });
  });
}

function serviceFetch(route, { body, url = address, timeoutMs = 10_000 } = {}) {
  const base = new URL(url);
  return fetch(base.origin + route, {
    method: body === undefined ? "GET" : "POST",
    headers: { Authorization: `Bearer ${base.searchParams.get("token")}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(timeoutMs),
  });
}
const pingService = (url = address) => serviceFetch("/api/ping", { url, timeoutMs: 5000 }).catch(() => null);
const serviceAnswers = async (url = address) => Boolean((await pingService(url))?.ok);
async function callService(route, body, url = address, timeoutMs = 10_000) {
  const result = await serviceFetch(route, { body, url, timeoutMs });
  const data = await result.json().catch(() => ({}));
  if (!result.ok) { const err = new Error(data.error || "The local service refused this operation."); err.httpStatus = result.status; throw err; }
  return data;
}
async function waitForServiceExit(url, maxMs = 2500) {
  const deadline = Date.now() + maxMs;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 150));
    if (!(await serviceAnswers(url))) return true;
  }
  return false;
}
const stopKeepServer = () => { if (keepServerTimer) { clearInterval(keepServerTimer); keepServerTimer = null; } };

function keepServer() {
  stopKeepServer();
  let misses = 0, dead = 0, checking = false;
  keepServerTimer = setInterval(async () => {
    if (!address || !liveWin() || restarting || checking) return;
    checking = true;
    try {
      let replace = false;
      const reply = await pingService(address);
      if (reply?.ok) {
        misses = 0; dead = 0;
        if (serviceStale) { try { replace = (await reply.json()).busy === false; } catch { misses += 1; } }
      } else misses += 1;
      if (replace || misses >= 2) {
        misses = 0;
        try { await restartService(false); dead = 0; }
        catch (error) { try { dead = await recoverFailedReplacement(error, dead); } catch { /* retry next minute */ } }
      }
    } finally { checking = false; }
  }, 60_000);
  keepServerTimer.unref?.();
}

function showServiceUpdate() {
  if (!win || win.isDestroyed?.() || !serviceStale) return;
  win.webContents.executeJavaScript("notice(document.documentElement.lang === 'zh-CN' ? " +
    "'应用已更新，本地服务将在当前任务结束且集成终端关闭后自动切换到新版。' : " +
    "document.documentElement.lang === 'ru-RU' ? " +
    "'Приложение обновлено. Локальный сервис переключится на новую версию после завершения текущих задач и закрытия встроенных терминалов.' : " +
    "'The app was updated. The local service will switch to the new version when running tasks finish and integrated terminals are closed.');")
    .catch(() => {});
}

const tell = (name, value) => { liveWin()?.webContents.send("command", name, value); };
function bringToFront() {
  const w = liveWin();
  if (!w) return;
  if (w.isMinimized()) w.restore();
  w.show(); w.focus();
}
async function pickFolder() {
  const picked = await winDialog(dialog.showOpenDialog, { properties: ["openDirectory", "createDirectory"] });
  if (picked.canceled || !picked.filePaths.length) return null;
  rememberFolder(picked.filePaths[0]);
  return picked.filePaths[0];
}

function buildMenu() {
  const mac = process.platform === "darwin";
  const shortcuts = readState().shortcuts || {};
  const acc = (name, fallback) => (typeof shortcuts[name] === "string" && shortcuts[name] ? shortcuts[name] : fallback).replace("Mod", "CmdOrCtrl");
  const settings = { label: "Настройки…", accelerator: acc("settings", "Mod+,"), click: () => tell("settings") };
  const upd = typeof umivoUpdater?.getState === "function" ? umivoUpdater.getState() : { phase: "idle" };
  const updateMenuItem = upd.phase === "downloaded" && upd.version
    ? { label: `Перезапустить и обновить до ${upd.version}…`, click: () => void umivoUpdater.install() }
    : {
        label: upd.phase === "downloading" && upd.version
          ? `Загрузка обновления ${upd.version} (${upd.percent || 0}%)…` : "Проверить обновления…",
        enabled: upd.phase !== "downloading",
        click: async () => {
          const result = await checkUpdates({ interactive: true });
          if (result && !result.dialogShown && result.message && result.status !== "downloaded") {
            winDialog(dialog.showMessageBox, { type: "info", title: "Обновление Umivo", message: result.message });
          }
        },
      };
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    ...(mac ? [{ role: "appMenu", submenu: [
      { role: "about", label: "О приложении Umivo" }, updateMenuItem, { type: "separator" }, settings,
      { type: "separator" }, { role: "hide" }, { role: "hideOthers" }, { role: "unhide" },
      { type: "separator" }, { role: "quit", label: "Выйти из Umivo" },
    ] }] : []),
    { label: "Файл", submenu: [
      { label: "Новый диалог", accelerator: acc("new", "Mod+N"), click: () => tell("new") },
      { label: "Открыть папку…", accelerator: "CmdOrCtrl+O",
        click: async () => { const folder = await pickFolder(); if (folder) tell("folder", folder); } },
      { label: "Быстрый переход…", accelerator: acc("switcher", "Mod+K"), click: () => tell("find") },
      ...(mac ? [] : [{ type: "separator" }, settings, { type: "separator" }, { role: "quit", label: "Выход" }]),
    ] },
    { label: "Правка", submenu: [
      { role: "undo" }, { role: "redo" }, { type: "separator" }, { role: "cut" }, { role: "copy" },
      { role: "paste" }, { role: "selectAll" }, { type: "separator" },
      { label: "Найти…", accelerator: "CmdOrCtrl+F", click: () => tell("findtext") },
      { label: "Найти далее", accelerator: "CmdOrCtrl+G", click: () => tell("findnext") },
      { label: "Найти ранее", accelerator: "CmdOrCtrl+Shift+G", click: () => tell("findprev") },
    ] },
    { label: "Вид", submenu: [
      ...[["files", "Файлы", "Alt+1"], ["git", "Git", "Alt+2"], ["jobs", "Задачи", "Alt+3"],
        ["terminal", "Терминал", "Mod+J"], ["tasks", "Активность", "Alt+4"], ["health", "Состояние сервиса", "Alt+5"]]
        .map(([key, label, fallback]) => ({ label, accelerator: acc(key, fallback), click: () => tell("workbench", key) })),
      { type: "separator" },
      { label: "Показать / скрыть панель", accelerator: acc("sidebar", "Mod+B"), click: () => tell("sidebar") },
      { type: "separator" }, { role: "reload" }, { role: "toggleDevTools" }, { type: "separator" },
      { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, { type: "separator" }, { role: "togglefullscreen" },
    ] },
    { role: "windowMenu", label: "Окно" },
    { label: "Справка", submenu: [
      { label: "Диагностика и восстановление", click: () => tell("workbench", "health") },
      updateMenuItem,
    ] },
  ]));
}

function initialBackgroundColor() {
  try {
    const home = process.env.UMIVO_HOME || path.join(os.homedir(), ".umivo");
    const cfg = JSON.parse(fs.readFileSync(path.join(home, "config.json"), "utf8"));
    if (cfg?.web_theme === "light") return "#ffffff";
    if (cfg?.web_theme === "system") return nativeTheme?.shouldUseDarkColors ? "#0f0f11" : "#ffffff";
  } catch { /* default dark theme */ }
  return "#0f0f11";
}

function safeWindowBounds(bounds) {
  const width = Math.max(420, Number(bounds?.width) || 1280);
  const height = Math.max(480, Number(bounds?.height) || 860);
  if (!Number.isFinite(bounds?.x) || !Number.isFinite(bounds?.y)) return { width, height };
  const rect = { x: Math.round(bounds.x), y: Math.round(bounds.y), width, height };
  const wa = screen?.getDisplayMatching?.(rect)?.workArea;
  const visible = wa && rect.x < wa.x + wa.width - 80 && rect.x + rect.width > wa.x + 80
    && rect.y < wa.y + wa.height - 60 && rect.y + rect.height > wa.y;
  return visible ? rect : { width, height };
}

function createWindow(url) {
  allowedOrigin = new URL(url).origin;
  win = new BrowserWindow({
    ...safeWindowBounds(readState().bounds), minWidth: 420, minHeight: 480,
    show: false, title: "Umivo", icon: ICON, backgroundColor: initialBackgroundColor(),
    ...(process.platform === "darwin" ? { titleBarStyle: "hiddenInset" } : {}),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  if (!app.isPackaged) {
    require("./development").install(win.webContents.session,
      path.join(__dirname, "..", "src", "umivo", "web"), () => allowedOrigin);
  }
  const isOwnOrigin = (rawUrl) => {
    try { return Boolean(rawUrl && allowedOrigin && new URL(rawUrl).origin === allowedOrigin); }
    catch { return false; }
  };
  win.webContents.session.setPermissionRequestHandler((wc, permission, callback, details) => {
    const reqUrl = details?.requestingUrl || details?.securityOrigin || wc?.getURL?.() || "";
    if (!isOwnOrigin(reqUrl)) return callback(false);
    if (permission === "media") {
      if (Array.isArray(details?.mediaTypes) && details.mediaTypes.includes("video")) return callback(false);
      if (process.platform === "darwin" && typeof systemPreferences?.askForMediaAccess === "function") {
        if (systemPreferences.getMediaAccessStatus("microphone") === "granted") return callback(true);
        return void systemPreferences.askForMediaAccess("microphone").then((ok) => callback(Boolean(ok)), () => callback(false));
      }
      return callback(true);
    }
    return callback(permission === "notifications" || permission === "clipboard-read" || permission === "clipboard-sanitized-write");
  });
  win.on("close", () => { const w = liveWin(); if (w && !SMOKE && !w.isFullScreen()) remember({ bounds: w.getNormalBounds() }); });
  win.on("focus", () => {
    notices.clear(); unseenTurns = 0;
    if (app.dock) app.dock.setBadge("");
    liveWin()?.flashFrame(false);
  });
  win.webContents.setWindowOpenHandler(({ url: target }) => { openSafeExternal(target); return { action: "deny" }; });
  const guardExternalNav = (event, target) => { if (!isOwnOrigin(target)) { event.preventDefault(); openSafeExternal(target); } };
  win.webContents.on("will-navigate", guardExternalNav);
  win.webContents.on("will-redirect", guardExternalNav);
  if (SMOKE) {
    win.webContents.once("did-finish-load", async () => {
      await win.webContents.executeJavaScript("new Promise(resolve => {const started = Date.now(); " +
        "const check = () => typeof view !== 'undefined' && view.overview || Date.now() - started > 10000 " +
        "? resolve() : setTimeout(check, 100); check();})");
      const report = await win.webContents.executeJavaScript(
        "({title: document.title, page: Boolean(document.getElementById('app')), " +
        "bridge: typeof window.umivoDesktop?.pickFolder, about: document.getElementById('about')?.textContent, " +
        "headerButtons: document.querySelectorAll('.head-tools > button').length, " +
        "workspaceOverview: Boolean(document.querySelector('.workspace-menu.icon')), " +
        "ready: typeof view !== 'undefined' && Boolean(view.overview), signedIn: !location.search.includes('token=')})");
      if (process.env.UMIVO_DESKTOP_SHOT) fs.writeFileSync(process.env.UMIVO_DESKTOP_SHOT, (await win.webContents.capturePage()).toPNG());
      console.log(JSON.stringify(report));
      app.exit(report.page && report.ready && report.bridge === "function" ? 0 : 1);
    });
  } else {
    let shown = false;
    const reveal = () => { const w = liveWin(); if (!shown && w) { shown = true; w.show(); } };
    win.once("ready-to-show", reveal);
    win.webContents.once("did-finish-load", reveal);
    win.webContents.once("did-fail-load", reveal);
  }
  win.webContents.on("did-finish-load", () => { showServiceUpdate(); liveWin()?.webContents.send("update-state", umivoUpdater.getState()); });
  win.loadURL(url).catch(() => {});
  win.webContents.on("did-navigate-in-page", (_event, target, isMainFrame) => {
    if (!isMainFrame) return;
    try { const navUrl = new URL(target); if (navUrl.origin === allowedOrigin) remember({ session: navUrl.hash }); }
    catch { /* ignore non-URL targets like about:blank */ }
  });
  win.on("closed", () => { win = null; notices.close(); });
}

function trusted(event) {
  const source = event?.senderFrame?.url || "";
  try { return event.sender === liveWin()?.webContents && new URL(source).origin === allowedOrigin; } catch { return false; }
}
const assertTrusted = (event) => { if (!trusted(event)) throw new Error("Untrusted window"); };
const handleTrusted = (channel, fn) => ipcMain.handle(channel, async (event, ...args) => { assertTrusted(event); return fn(event, ...args); });

// Keep folder IPC lines verbatim for desktop_no_project.js extraction.
ipcMain.handle("pick-folder", (event) => { assertTrusted(event); return pickFolder(); });
ipcMain.handle("last-folder", (event) => { assertTrusted(event); return selectedFolder(); });
ipcMain.on("folder", (event, folder) => { if (trusted(event)) rememberFolder(folder); });
ipcMain.on("focus", (event) => { if (trusted(event)) bringToFront(); });

const notices = createNotices({ BrowserWindow, screen, platform: process.platform, onOpen(id) {
  bringToFront();
  if (liveWin() && id) tell("session", id);
} });
ipcMain.on("notify", (event, title, body, id, look) => {
  const w = liveWin();
  if (!trusted(event) || !w || w.isFocused()) return;
  look = look && typeof look === "object" ? look : {};
  void notices.show({ title: String(title || "Umivo").slice(0, 200), body: String(body || "").slice(0, 500),
    id: String(id || ""), ok: Boolean(look.ok), dark: Boolean(look.dark), lang: String(look.lang || "ru").slice(0, 16) });
});
ipcMain.on("notice-resize", (event, height) => notices.resized(event.sender, height));
ipcMain.on("notice-open", (event, id) => notices.clicked(event.sender, id));
ipcMain.on("notice-pointer", (event, over) => notices.pointer(event.sender, over));
ipcMain.on("attention", (event) => {
  const w = liveWin();
  if (!trusted(event) || !w || w.isFocused()) return;
  unseenTurns += 1;
  if (app.dock) app.dock.setBadge(String(unseenTurns)); else w.flashFrame(true);
});

if (SMOKE) app.setPath("userData", fs.mkdtempSync(path.join(os.tmpdir(), "umivo-smoke-")));
initActiveCoreOverlay();
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", bringToFront);
  app.on("before-quit", () => { stopKeepServer(); if (stopUpdateChecks) { stopUpdateChecks(); stopUpdateChecks = null; } });
  app.on("window-all-closed", () => { stopKeepServer(); app.quit(); });
  app.whenReady().then(async () => {
    if (app.dock && !app.isPackaged) app.dock.setIcon(DOCK_ICON);
    buildMenu();
    await launchWithRecovery();
    if (!SMOKE && (!DEVELOPMENT || process.env.UMIVO_FORCE_UPDATE_CHECK === "1")) {
      stopUpdateChecks = startBackgroundChecks(checkUpdates, {
        initialDelayMs: AUTO_CHECK_INITIAL_DELAY_MS, intervalMs: AUTO_CHECK_INTERVAL_MS, isReady: () => Boolean(liveWin()),
      });
    }
  }).catch((err) => { console.error(err); app.quit(); });
}

async function replayRecovery() {
  const changes = recovery.read(recoveryPath());
  if (Object.keys(changes).length) {
    await callService("/api/workbench/state", { changes });
    recovery.ack(recoveryPath(), changes);
  }
}

async function restartService(stop = true, bin = serviceBin) {
  if (restarting) return restarting;
  restarting = (async () => {
    const w = liveWin();
    let hash = readState().session || "";
    if (w) {
      try { hash = new URL(w.webContents.getURL()).hash || hash; } catch { /* keep saved session hash */ }
      await w.webContents.executeJavaScript(
        "try { keepDraft?.(); saveDrafts?.(); document.body.inert = true; notice?.('Reconnecting to the local service…'); window.umivoStorage?.flush?.(); } catch {}")
        .catch(() => {});
    }
    if (stop && address) {
      try { await callService("/api/shutdown", {}, address, 3000); await waitForServiceExit(address, 2500); }
      catch (err) { if (err?.httpStatus) throw err; }
    }
    const server = await startServer(bin);
    serviceStale = server.stale;
    if (server.stale && server.url === address) { showServiceUpdate(); return; }
    address = server.url;
    allowedOrigin = new URL(address).origin;
    await replayRecovery();
    const active = liveWin();
    if (active) await active.loadURL(address + hash);
  })();
  try { await restarting; } finally {
    restarting = null;
    liveWin()?.webContents.executeJavaScript("document.body.inert = false").catch(() => {});
  }
}

async function failedStartChoices(error) {
  const answer = await dialog.showMessageBox({
    type: "error", title: "Восстановление Umivo", message: "Не удалось запустить локальный сервис",
    detail: error + "\n\nДиалоги и учётные данные не были удалены.",
    buttons: ["Повторить", "Выбрать CLI…", "Открыть папку данных", "Справка по установке", "Выход"],
    defaultId: 0, cancelId: 4,
  });
  if (answer.response === 4) { app.quit(); return true; }
  if (answer.response === 1) {
    const chosen = await dialog.showOpenDialog({ title: "Выберите исполняемый файл Umivo CLI", properties: ["openFile"] });
    if (!chosen.canceled && chosen.filePaths[0]) remember({ cli: chosen.filePaths[0] });
  } else if (answer.response === 2) {
    await shell.openPath(process.env.UMIVO_HOME || path.join(os.homedir(), ".umivo"));
  } else if (answer.response === 3) {
    await dialog.showMessageBox({
      type: "info", title: "Установка Umivo", message: "Переустановка Umivo",
      detail: "Готовые установщики уже включают встроенный сервис. Скачайте актуальную версию на:\n\n" + INSTALL,
    });
  }
  return false;
}

async function recoverFailedReplacement(failure, dead) {
  if (await serviceAnswers()) {
    const w = liveWin();
    if (w) { await w.webContents.executeJavaScript("notice('')").catch(() => {}); showServiceUpdate(); }
    return 0;
  }
  if (++dead === 1) return dead;
  let error = failure.message;
  while (true) {
    if (await failedStartChoices(error)) return dead;
    serviceBin = findUmivo();
    if (!serviceBin) { error = CLI_MISSING_ERR; continue; }
    try { await restartService(false, serviceBin); return 0; } catch (next) { error = next.message; }
  }
}

async function launchWithRecovery() {
  let error = "";
  while (true) {
    serviceBin = findUmivo();
    if (serviceBin) {
      try {
        const server = await startServer(serviceBin);
        address = server.url;
        serviceStale = server.stale;
        await replayRecovery();
        createWindow(address + (readState().session || ""));
        keepServer();
        return;
      } catch (failure) {
        if (activeCoreOverlay) {
          // Self-healing boot fallback: disable broken core overlay and immediately retry bundled CLI.
          clearActiveCoreOverlay(coreUpdatesDir());
          activeCoreOverlay = null;
          const fallbackVer = effectiveVersion();
          umivoUpdater.setCurrentVersion(fallbackVer);
          if (process.platform === "darwin" && typeof app.setAboutPanelOptions === "function") {
            try { app.setAboutPanelOptions({ applicationVersion: fallbackVer }); } catch { /* ignore */ }
          }
          continue;
        }
        error = failure.message;
      }
    } else error = CLI_MISSING_ERR;
    if (await failedStartChoices(error)) return;
  }
}

handleTrusted("file-thumbnail", async (_event, file) => {
  if (!["darwin", "win32"].includes(process.platform) || typeof file !== "string" || file.includes("\0")
    || !path.isAbsolute(file) || /^(?:\\\\|\/\/)/.test(file)
    || !/\.(pdf|xlsx?|ods|docx?|odt|pptx?|odp|pages|numbers|key)$/i.test(file)) return "";
  try {
    const stat = await fs.promises.stat(file);
    if (!stat.isFile() || stat.size > 64_000_000) return "";
    const image = await nativeImage.createThumbnailFromPath(file, { width: 320, height: 180 });
    return image.isEmpty() ? "" : image.toDataURL();
  } catch { return ""; }
});
handleTrusted("save-as", async (_event, name) => {
  const result = await winDialog(dialog.showSaveDialog, { defaultPath: path.basename(String(name || "artifact")) });
  return result.canceled ? null : result.filePath;
});
handleTrusted("restart-service", async () => { await restartService(true); return { ok: true }; });
handleTrusted("save-ui-state", (_event, changes) => { recovery.save(recoveryPath(), changes); });
handleTrusted("ack-ui-state", (_event, changes) => { recovery.ack(recoveryPath(), changes); });

const umivoUpdater = createUmivoUpdater({
  currentVersion: effectiveVersion(),
  platform: process.platform,
  origin: process.env.UMIVO_API_ORIGIN || INSTALL,
  isPackaged: app.isPackaged,
  macSigned: isMacBundleSigned(),
  runtimeCompat: app.isPackaged ? localUpdateMeta.runtimeCompat : "",
  execPath: process.execPath,
  appImagePath: process.env.APPIMAGE || "",
  downloadDir: path.join(app.getPath("userData"), "updates"),
  coreDir: coreUpdatesDir(),
  autoUpdater: electronAutoUpdater,
  showDialog: (opts) => winDialog(dialog.showMessageBox, opts),
  openExternal: (url) => shell.openExternal(url),
  openPath: (file) => shell.openPath(file),
  quitApp: () => app.quit(),
  beforeInstall: async () => {
    const w = liveWin();
    if (w) await w.webContents.executeJavaScript("(async () => { try { keepDraft?.(); saveDrafts?.(); await window.umivoStorage?.flush?.(); } catch {} })()").catch(() => {});
    if (address) { await callService("/api/shutdown", {}, address, 2500).catch(() => {}); await waitForServiceExit(address, 2500); }
  },
  verifyCoreOverlay: verifyCoreOverlayCandidate,
  applyCoreOverlay: async ({ version, runtimeCompat, dir }) => {
    const prevOverlay = activeCoreOverlay;
    const cDir = coreUpdatesDir();
    try {
      activeCoreOverlay = activateCoreOverlay(cDir, { version, runtimeCompat, dir, prune: false });
      await restartService(false);
      if (!serviceStale) pruneStaleCoreOverlays(cDir, dir);
      if (process.platform === "darwin" && typeof app.setAboutPanelOptions === "function") {
        try { app.setAboutPanelOptions({ applicationVersion: version }); } catch { /* ignore */ }
      }
      return { ok: true, stale: serviceStale };
    } catch (err) {
      if (prevOverlay) {
        try { activeCoreOverlay = activateCoreOverlay(cDir, { ...prevOverlay, prune: false }); } catch { activeCoreOverlay = null; clearActiveCoreOverlay(cDir); }
      } else {
        activeCoreOverlay = null;
        clearActiveCoreOverlay(cDir);
      }
      try { await restartService(false); } catch { /* ignore rollback restart error */ }
      return { ok: false, error: String(err?.message || "Не удалось перезапустить сервис с обновлением ядра.") };
    }
  },
  getSkippedVersion: () => readState().skippedUpdateVersion || "",
  setSkippedVersion: (version) => remember({ skippedUpdateVersion: version || null }),
  onStateChange: (nextState) => {
    liveWin()?.webContents.send("update-state", nextState);
    const menuKey = nextState.phase === "downloading"
      ? `downloading:${Math.floor((nextState.percent || 0) / 5) * 5}` : `${nextState.phase}:${nextState.version || ""}`;
    if (app.isReady?.() && menuKey !== lastMenuUpdateKey) { lastMenuUpdateKey = menuKey; buildMenu(); }
  },
});

async function checkUpdates({ interactive = true } = {}) {
  if (DEVELOPMENT && process.env.UMIVO_FORCE_UPDATE_CHECK !== "1") {
    return interactive
      ? { status: "dev", message: "Обновления доступны только в установленных релизах Umivo.", dialogShown: false }
      : { status: "dev", dialogShown: false };
  }
  return umivoUpdater.check({ interactive });
}

handleTrusted("update-state", () => umivoUpdater.getState());
handleTrusted("check-updates", () => checkUpdates({ interactive: true }));
handleTrusted("install-update", () => umivoUpdater.install());
handleTrusted("skip-update", (_event, version) => umivoUpdater.skip(version));
handleTrusted("dismiss-update", () => umivoUpdater.dismiss());
handleTrusted("open-update-download", () => umivoUpdater.openDownloadPage());

const ALLOWED_SHORTCUTS = new Set(["new", "switcher", "settings", "sidebar", "files", "git", "jobs", "terminal", "tasks", "health", "panel"]);
const RESERVED_SHORTCUTS = new Set(["Mod+Q", "Mod+W", "Mod+R", "Mod+L", "Mod+T", "Mod+C", "Mod+V", "Mod+X", "Mod+Z", "Mod+A"]);
ipcMain.handle("set-shortcuts", (event, keys) => {
  if (!trusted(event) || !keys || typeof keys !== "object") throw new Error("Untrusted shortcut request");
  const filtered = {};
  for (const [key, value] of Object.entries(keys)) {
    if (!ALLOWED_SHORTCUTS.has(key)) continue;
    if (typeof value !== "string" || !/^(?:Mod\+)?(?:Alt\+)?(?:Shift\+)?[A-Z0-9,./;`=-]$/.test(value)
      || !value.includes("+") || RESERVED_SHORTCUTS.has(value)) throw new Error("Invalid or conflicting shortcut");
    filtered[key] = value;
  }
  const values = Object.values(filtered);
  if (new Set(values).size !== values.length) throw new Error("Invalid or conflicting shortcut");
  remember({ shortcuts: filtered });
  buildMenu();
});
