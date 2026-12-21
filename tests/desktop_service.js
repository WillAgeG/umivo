"use strict";
// Run the real desktop launcher and heartbeat without Electron, a daemon, or any model API.
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const root = path.join(__dirname, "..", "desktop");
const source = fs.readFileSync(path.join(root, "main.js"), "utf8");
const OLD = "http://127.0.0.1:8123/?token=test-only-old";
const NEW = "http://127.0.0.1:8124/?token=test-only-new";
const settle = () => new Promise((resolve) => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function harness(first) {
  const state = { session: "#session/s1", cli: "/fake/umivo" };
  const h = { outputs: [first], starts: [], bins: [], loads: [], notices: [], events: [], pings: 0,
    health: { busy: true }, recovery: {}, saved: {}, flush: async () => true,
    dialog: { calls: [], respond: 4, pick: null } };
  const renderer = vm.createContext({
    document: { body: { inert: false }, documentElement: { lang: "en" } }, notice: (text) => h.notices.push(text),
    keepDraft() { h.events.push("keep"); },
    saveDrafts() { h.events.push("save"); h.recovery = { "umivo.drafts": { s1: "unsent draft" } }; },
    window: { umivoStorage: { async flush() {
      h.events.push("flush");
      const result = await h.flush();
      h.events.push("flushed");
      return result;
    } } },
  });
  class FakeWindow extends EventEmitter {
    constructor() {
      super();
      h.window = this;
      this.webContents = new EventEmitter();
      this.webContents.session = { setPermissionRequestHandler() {} };
      this.webContents.setWindowOpenHandler = () => {};
      this.webContents.getURL = () => this.url;
      this.webContents.executeJavaScript = async (script) => vm.runInContext(script, renderer);
    }
    async loadURL(url) {
      h.events.push("load");
      h.loads.push(url);
      const page = new URL(url);
      page.search = "";
      this.url = page.href;
      this.webContents.emit("did-finish-load");
    }
    show() {}
    isDestroyed() { return false; }
  }
  const context = vm.createContext({
    __dirname: root, URL, AbortSignal, process: { env: {}, platform: "darwin" },
    setTimeout() { return 1; }, clearTimeout() {},
    setInterval(fn, ms) { assert.equal(ms, 60_000); h.tick = fn; },
    async fetch(url, options) {
      const route = new URL(url).pathname;
      if (route === "/api/ping") {
        h.pings++;
        if (h.pingGate) await h.pingGate.promise;
        if (h.health instanceof Error) throw h.health;
        const reply = { ok: !h.unavailable, json: async () => h.health };
        if (h.pingHook) h.pingHook(h.pings);   // a test can kill the service after the heartbeat saw it idle
        return reply;
      }
      assert.equal(route, "/api/workbench/state", "automatic replacement must use ensure, not force a shutdown");
      h.events.push("replay");
      h.saved = JSON.parse(options.body).changes;
      return { ok: true, json: async () => ({}) };
    },
    require(name) {
      if (name === "./core-overlay") return require("../desktop/core-overlay");
      if (name === "electron") return {
        app: { isPackaged: true, getPath: () => "/unused", requestSingleInstanceLock: () => false, quit() {} },
        BrowserWindow: FakeWindow, ipcMain: { on() {}, handle() {} },
        dialog: { async showMessageBox(...args) { h.dialog.calls.push(args.at(-1));
          return { response: h.dialog.respond }; },
          async showOpenDialog() { return h.dialog.pick ? { canceled: false, filePaths: [h.dialog.pick] }
            : { canceled: true, filePaths: [] }; } },
        shell: { async openPath() {} },
      };
      if (name === "node:fs") return {
        readFileSync(file) {
          assert.equal(file, path.join("/unused", "state.json"));
          return JSON.stringify(state);
        },
        writeFileSync(file, text) {
          assert.equal(file, path.join("/unused", "state.json"));
          Object.assign(state, JSON.parse(text));
        },
        mkdirSync() {},
        constants: { X_OK: 1 },
        accessSync(file) { if (file !== state.cli) throw new Error(`not found: ${file}`); },
      };
      if (name === "node:os") return { homedir: () => "/home" };
      if (name === "node:path") return path;
      if (name === "./package.json") return { umivoDevelopment: true };
      if (name === "./notice") return { createNotices: () => ({ close() {} }) };
      if (name === "./recovery") return {
        read: () => h.recovery, ack: () => { h.recovery = {}; },
      };
      if (name === "./updates") return {
        createUmivoUpdater: () => ({
          getState: () => ({ phase: "idle" }),
          check: async () => ({ status: "up_to_date", dialogShown: false }),
          install: async () => ({ ok: false }),
          skip: () => {},
          dismiss: () => {},
          openDownloadPage: () => {},
        }),
        startBackgroundChecks: () => () => {},
        AUTO_CHECK_INITIAL_DELAY_MS: 12_000,
        AUTO_CHECK_INTERVAL_MS: 6 * 3_600_000,
      };
      if (name === "electron-updater") return { autoUpdater: null };
      if (name === "node:child_process") return { spawn(bin, args, options) {
        assert.equal(bin, state.cli);
        h.bins.push(bin);
        assert.deepEqual(Array.from(args), ["web", "--background"]);
        assert.equal(options.cwd, "/home");
        assert.ok(h.outputs.length, "unexpected attempt to start a service");
        const answer = h.outputs.shift();
        h.starts.push(answer);
        h.events.push("start");
        const child = new EventEmitter();
        child.stdout = new EventEmitter();
        child.stderr = new EventEmitter();
        queueMicrotask(() => {
          if (answer instanceof Error) {
            child.stderr.emit("data", answer.message);
            child.emit("exit", 1);
          } else {
            child.stdout.emit("data", JSON.stringify(answer) + "\n");
            child.emit("exit", 0);
          }
        });
        return child;
      } };
      throw new Error(`Unexpected dependency: ${name}`);
    },
  });
  vm.runInContext(source, context, { timeout: 1000 });
  h.launch = () => context.launchWithRecovery();
  h.restart = () => context.restartService(false);
  h.state = () => vm.runInContext("({address, allowedOrigin, serviceStale, restarting, serviceBin})", context);
  h.inert = () => renderer.document.body.inert;
  h.close = () => h.window.emit("closed");
  return h;
}

async function check() {
  for (const stale of [false, undefined]) {
    const h = harness({ url: NEW, stale });
    await h.launch();
    h.health = { busy: false };
    await h.tick();
    assert.equal(h.starts.length, 1, "a current service is not restarted; older CLIs may omit stale");
    assert.equal(h.state().serviceBin, "/fake/umivo", "a later manual restart uses the launched CLI");
    assert.equal(h.notices.length, 0);
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    assert.match(h.notices.at(-1), /when running tasks finish/);
    assert.match(h.notices.at(-1), /integrated terminals are closed/, "the notice says what holds the switch");
    await h.tick();
    await h.tick();
    h.health = {};
    await h.tick();
    assert.equal(h.starts.length, 1, "busy or unknown status must not trigger a restart");
    assert.equal(h.inert(), false);
    h.health = { busy: false };
    h.outputs.push({ url: NEW, stale: false });
    const flushing = deferred();
    h.flush = () => flushing.promise;
    const switching = h.tick();
    await settle();
    assert.equal(h.inert(), true);
    assert.equal(h.starts.length, 1, "draft flush must finish before the service is replaced");
    const concurrent = h.restart();
    await h.tick();
    assert.equal(h.events.filter((event) => event === "save").length, 1, "restart attempts are serialized");
    flushing.resolve(true);
    await Promise.all([switching, concurrent]);
    assert.equal(h.state().address, NEW);
    assert.equal(h.state().allowedOrigin, "http://127.0.0.1:8124");
    assert.equal(h.state().serviceStale, false);
    assert.equal(h.inert(), false);
    assert.deepEqual(h.loads, [OLD + "#session/s1", NEW + "#session/s1"]);
    assert.deepEqual(h.events, ["start", "load", "keep", "save", "flush", "flushed", "start", "replay", "load"]);
    assert.deepEqual(h.saved, { "umivo.drafts": { s1: "unsent draft" } });
    await h.tick();
    assert.equal(h.starts.length, 2, "successful replacement clears the pending update");
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.outputs.push({ url: OLD, stale: true });
    await h.tick();
    assert.equal(h.state().serviceStale, true);
    assert.equal(h.inert(), false);
    assert.equal(h.loads.length, 1, "a task starting after the heartbeat keeps its page and stream");
    assert.match(h.notices.at(-1), /when running tasks finish/);
    h.health = { busy: true };
    await h.tick();
    assert.equal(h.starts.length, 2);
    h.health = { busy: false };
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "deferred replacement is retried when it becomes idle again");
  }

  {
    // The CLI can fail before ensure() stops the old service: it still answers, so the page goes back to waiting
    // for it to become idle (the update notice returns) and a later heartbeat replaces it.
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.state().serviceStale, true);
    assert.equal(h.state().restarting, null);
    assert.equal(h.inert(), false);
    assert.equal(h.loads.length, 1);
    assert.equal(h.dialog.calls.length, 0, "a surviving service needs no recovery dialog");
    assert.match(h.notices.at(-1), /when running tasks finish/, "the update notice replaces Reconnecting");
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "startup failure does not lose the pending replacement");
  }

  {
    // Usually ensure() stops the old service before the new start fails: nothing answers any more. A first
    // failure shows no dialog, as main did, so a transient failure heals when the heartbeat retries by itself;
    // and once a retry works, the count resets, so a later single failure again shows no dialog.
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.pingHook = () => { h.unavailable = true; };    // dead from the check that follows the heartbeat
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.dialog.calls.length, 0, "a first failed replacement shows no dialog");
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    await h.tick();
    assert.equal(h.state().address, NEW, "the heartbeat retries a failed replacement by itself");
    assert.equal(h.dialog.calls.length, 0, "a replacement that works shows no dialog");
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    await h.tick();
    assert.equal(h.dialog.calls.length, 0, "a working replacement resets the count: one failure shows no dialog");
    assert.equal(h.inert(), false);
  }

  {
    // Only when the next automatic replacement also fails, and the old service still does not answer, does the
    // recovery dialog open: the launch dialog's choices, and Retry replaces the service.
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.pingHook = () => { h.unavailable = true; };
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.dialog.calls.length, 0, "a first failed replacement shows no dialog");
    h.outputs.push(new Error("Startup failed"));
    h.dialog.respond = 0;                            // Retry
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    await h.tick();
    assert.equal(h.dialog.calls.length, 1, "a second failed replacement shows the recovery dialog");
    assert.match(h.dialog.calls[0].detail, /Startup failed/);
    assert.equal(h.dialog.calls[0].buttons.join(","),
      "Повторить,Выбрать CLI…,Открыть папку данных,Справка по установке,Выход");
    assert.equal(h.state().address, NEW, "retrying from the dialog replaces the service");
    assert.equal(h.state().serviceStale, false);
    assert.equal(h.inert(), false);
  }

  {
    // Choose CLI… in the dialog is remembered: the dialog's retry uses the chosen executable, and so does a
    // later automatic replacement (the heartbeat uses the current CLI, not the one captured at launch).
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.pingHook = () => { h.unavailable = true; };
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    h.outputs.push(new Error("Startup failed"));
    h.dialog.respond = 1;                            // Choose CLI…
    h.dialog.pick = "/picked/umivo";
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    await h.tick();
    assert.equal(h.dialog.calls.length, 1);
    assert.equal(h.state().serviceBin, "/picked/umivo", "the dialog's retry uses the chosen CLI");
    assert.equal(h.state().address, NEW);
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    await h.tick();
    assert.equal(h.bins.at(-1), "/picked/umivo", "a later automatic replacement uses the chosen CLI");
  }

  {
    // An answering service clears the failure count too: after one failed restart the service comes back by
    // itself (kept busy, so the heartbeat does not replace it), and a later single failure again shows no dialog.
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.pingHook = () => { h.unavailable = true; };    // dead from the check that follows the heartbeat
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.dialog.calls.length, 0, "a first failed replacement shows no dialog");
    h.unavailable = false;                           // the service answers again by itself
    h.pingHook = null;
    h.health = { busy: true };                       // busy, so the heartbeat does not replace it
    await h.tick();
    h.health = { busy: false };
    h.pingHook = () => { h.unavailable = true; };
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.dialog.calls.length, 0, "an answering service resets the count: one failure shows no dialog");
    assert.equal(h.inert(), false);
  }

  for (const unavailable of [false, true]) {
    const h = harness({ url: OLD, stale: false });
    await h.launch();
    h.health = unavailable ? {} : new Error("Service unavailable");
    h.unavailable = unavailable;
    await h.tick();
    assert.equal(h.starts.length, 1, "one missed heartbeat is tolerated");
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "two missed heartbeats still recover a lost service");
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.pingGate = deferred();
    const checking = h.tick();
    await h.tick();
    assert.equal(h.pings, 1, "slow heartbeats must not overlap");
    h.pingGate.resolve();
    await checking;
    h.close();
    await h.tick();
    assert.equal(h.pings, 1, "closing the window leaves running tasks alone");
  }

  {
    // Windows .cmd/.bat launchers with spaces in the path must be quoted for cmd.exe /d /s /c.
    const calls = [];
    const binPath = "C:\\Users\\Jane Doe\\tools\\umivo.cmd";
    const winCtx = vm.createContext({
      __dirname: root, URL, AbortSignal,
      process: { env: { UMIVO_BIN: binPath, ComSpec: "C:\\Windows\\System32\\cmd.exe" }, platform: "win32" },
      setTimeout() { return 1; }, clearTimeout() {}, setInterval() {},
      require(name) {
        if (name === "./core-overlay") return require("../desktop/core-overlay");
        if (name === "electron") return {
          app: { isPackaged: false, getPath: () => "C:\\unused", requestSingleInstanceLock: () => false, quit() {} },
          BrowserWindow: class extends EventEmitter {}, ipcMain: { on() {}, handle() {} },
        };
        if (name === "node:fs") return { readFileSync: () => "{}" };
        if (name === "node:os") return { homedir: () => "C:\\Users\\Jane Doe" };
        if (name === "node:path") return path;
        if (name === "./package.json") return { umivoDevelopment: true };
        if (name === "./notice") return { createNotices: () => ({}) };
        if (name === "./recovery") return { read: () => ({}), ack() {} };
        if (name === "node:child_process") return {
          spawn(cmd, args, options) {
            calls.push({ cmd, args: Array.from(args), options });
            const child = new EventEmitter();
            child.stdout = new EventEmitter();
            child.stderr = new EventEmitter();
            queueMicrotask(() => {
              child.stdout.emit("data", JSON.stringify({ url: NEW, stale: false }) + "\n");
              child.emit("exit", 0);
            });
            return child;
          },
        };
        throw new Error(`Unexpected dependency: ${name}`);
      },
    });
    vm.runInContext(source, winCtx, { timeout: 1000 });
    const started = await winCtx.startServer(binPath);
    assert.equal(started.url, NEW);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].cmd, "C:\\Windows\\System32\\cmd.exe");
    assert.deepEqual(calls[0].args, ["/d", "/s", "/c", `""${binPath}" web --background"`]);
    assert.equal(calls[0].options.windowsVerbatimArguments, true);
    assert.equal(calls[0].options.shell, undefined);
  }
}
check().then(() => console.log("ok")).catch((error) => { console.error(error); process.exitCode = 1; });
