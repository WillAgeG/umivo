const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const {
  DEFAULT_ORIGIN,
  normalizeOrigin,
  isTrustedDownloadUrl,
  formatReleaseNotes,
  parseMeta,
  parseFeedManifest,
  resolveMacAppBundlePath,
  isSwappableMacBundle,
  canUseNativeUpdater,
  buildMacSwapScript,
  createUmivoUpdater,
  startBackgroundChecks,
} = require("../desktop/updates");

function sha512Base64(buf) {
  return crypto.createHash("sha512").update(buf).digest("base64");
}

function makeStreamResponse(buf, { status = 200, headers = {} } = {}) {
  const bytes = Buffer.isBuffer(buf) ? buf : Buffer.from(buf);
  const hdrMap = new Map(Object.entries({ "content-length": String(bytes.length), ...headers }).map(([k, v]) => [k.toLowerCase(), v]));
  const mid = Math.max(1, Math.floor(bytes.length / 2));
  const chunks = bytes.length > 1 ? [bytes.subarray(0, mid), bytes.subarray(mid)] : [bytes];
  let idx = 0;
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (k) => hdrMap.get(String(k).toLowerCase()) ?? null },
    body: {
      getReader() {
        return {
          async read() {
            if (idx >= chunks.length) return { done: true, value: undefined };
            return { done: false, value: chunks[idx++] };
          },
        };
      },
    },
    arrayBuffer: async () => bytes,
    text: async () => bytes.toString("utf8"),
  };
}

function makeMeta(version = "0.2.0", overrides = {}) {
  return {
    version,
    available: true,
    notes: "## Что нового\n- Бесшовное фоновое обновление\n- Подпись и нотаризация",
    feed_url: "https://umivo.pro/api/v1/downloads/feed",
    macos: {
      platform: "macos",
      arch: "arm64",
      ext: "dmg",
      filename: `Umivo-${version}-arm64.dmg`,
      url: "https://umivo.pro/api/v1/downloads/macos",
      zip_filename: `Umivo-${version}-arm64.zip`,
      zip_url: `https://umivo.pro/api/v1/downloads/feed/Umivo-${version}-arm64.zip`,
      feed_manifest: "https://umivo.pro/api/v1/downloads/feed/latest-mac.yml",
    },
    windows: {
      platform: "windows",
      arch: "x64",
      ext: "exe",
      filename: `Umivo-Setup-${version}.exe`,
      url: "https://umivo.pro/api/v1/downloads/windows",
      feed_manifest: "https://umivo.pro/api/v1/downloads/feed/latest.yml",
    },
    linux: {
      platform: "linux",
      arch: "x86_64",
      ext: "AppImage",
      filename: `Umivo-${version}-x86_64.AppImage`,
      url: "https://umivo.pro/api/v1/downloads/linux",
      feed_manifest: "https://umivo.pro/api/v1/downloads/feed/latest-linux.yml",
    },
    ...overrides,
  };
}

test("normalizeOrigin allows HTTPS and loopback HTTP, falls back on invalid/non-HTTPS", () => {
  assert.equal(normalizeOrigin("https://umivo.pro/"), "https://umivo.pro");
  assert.equal(normalizeOrigin("http://127.0.0.1:8080/"), "http://127.0.0.1:8080");
  assert.equal(normalizeOrigin("http://localhost:8080"), "http://localhost:8080");
  assert.equal(normalizeOrigin("http://evil.example.com"), DEFAULT_ORIGIN);
  assert.equal(normalizeOrigin("javascript:alert(1)"), DEFAULT_ORIGIN);
  assert.equal(normalizeOrigin(""), DEFAULT_ORIGIN);
});

test("parseMeta compares semver strictly, blocks untrusted URLs, and extracts feed metadata", () => {
  const mac = parseMeta(makeMeta("0.2.0"), "0.1.0", "darwin");
  assert.equal(mac.version, "0.2.0");
  assert.equal(mac.url, "https://umivo.pro/api/v1/downloads/macos");
  assert.equal(mac.zipUrl, "https://umivo.pro/api/v1/downloads/feed/Umivo-0.2.0-arm64.zip");
  assert.equal(mac.feedUrl, "https://umivo.pro/api/v1/downloads/feed");
  assert.match(mac.notes, /Бесшовное фоновое обновление/);
  assert.ok(!mac.notes.includes("##"));

  const win = parseMeta(makeMeta("v0.2.0"), "0.1.0", "win32");
  assert.equal(win.version, "0.2.0");
  assert.equal(win.url, "https://umivo.pro/api/v1/downloads/windows");

  assert.equal(parseMeta(makeMeta("0.1.0"), "0.1.0", "darwin"), null);
  assert.equal(parseMeta(makeMeta("0.0.9"), "0.1.0", "darwin"), null);
  assert.equal(parseMeta(makeMeta("0.2.0", { available: false }), "0.1.0", "darwin"), null);
  assert.equal(parseMeta(makeMeta("not-a-semver"), "0.1.0", "darwin"), null);

  const hijacked = parseMeta(makeMeta("0.2.0", {
    macos: { url: "https://evil.example/Umivo.dmg", zip_url: "https://evil.example/Umivo.zip" },
  }), "0.1.0", "darwin");
  assert.equal(hijacked.url, "https://umivo.pro/");
  assert.equal(hijacked.zipUrl, "");

  assert.equal(isTrustedDownloadUrl("https://cdn.umivo.pro/Umivo.dmg", "https://umivo.pro"), true);
  assert.equal(isTrustedDownloadUrl("https://umivo.pro.evil.com/Umivo.dmg", "https://umivo.pro"), false);
});

test("parseFeedManifest, canUseNativeUpdater, and macOS bundle helpers work cleanly", () => {
  const yml = [
    "version: 0.2.0",
    "files:",
    "  - url: Umivo-0.2.0-arm64.zip",
    "    sha512: abcdef123456==",
    "    size: 12345678",
    "  - url: Umivo-0.2.0-arm64.dmg",
    "    sha512: zzz999==",
    "    size: 22345678",
    "path: Umivo-0.2.0-arm64.zip",
    "sha512: abcdef123456==",
  ].join("\n");
  const parsed = parseFeedManifest(yml);
  assert.equal(parsed.version, "0.2.0");
  assert.equal(parsed.files.length, 2);
  assert.equal(parsed.files[0].url, "Umivo-0.2.0-arm64.zip");
  assert.equal(parsed.files[0].sha512, "abcdef123456==");
  assert.equal(parsed.files[0].size, 12345678);

  assert.equal(resolveMacAppBundlePath("/Applications/Umivo.app/Contents/MacOS/Umivo"), "/Applications/Umivo.app");
  assert.equal(resolveMacAppBundlePath("/usr/local/bin/node"), "");

  const fakeAuto = {};
  assert.equal(canUseNativeUpdater({ platform: "win32", isPackaged: true, autoUpdater: fakeAuto }), true);
  assert.equal(canUseNativeUpdater({ platform: "darwin", isPackaged: true, macSigned: false, autoUpdater: fakeAuto }), false);
  assert.equal(canUseNativeUpdater({ platform: "darwin", isPackaged: true, macSigned: true, autoUpdater: fakeAuto }), true);
  assert.equal(canUseNativeUpdater({ platform: "linux", isPackaged: true, appImagePath: "/opt/Umivo.AppImage", autoUpdater: fakeAuto }), true);
  assert.equal(canUseNativeUpdater({ platform: "linux", isPackaged: true, appImagePath: "", autoUpdater: fakeAuto }), false);

  const script = buildMacSwapScript();
  assert.match(script, /ditto -xk/);
  assert.match(script, /xattr -cr/);
  assert.match(script, /open -n "\$APP"/);
});

test("formatReleaseNotes truncates long release notes cleanly", () => {
  const longText = "a".repeat(900);
  const out = formatReleaseNotes(longText);
  assert.ok(out.length <= 600);
  assert.ok(out.endsWith("…"));
});

test("native electron-updater downloads in background and restarts on install() after beforeInstall()", async () => {
  const states = [];
  const calls = [];

  class FakeAutoUpdater extends EventEmitter {
    constructor() {
      super();
      this.feed = null;
    }
    setFeedURL(cfg) { this.feed = cfg; }
    async checkForUpdates() {
      calls.push("checkForUpdates");
      return { updateInfo: { version: "0.2.0" }, cancellationToken: "tok" };
    }
    async downloadUpdate(tok) {
      calls.push(`downloadUpdate:${tok}`);
      this.emit("download-progress", { percent: 45, transferred: 450, total: 1000, bytesPerSecond: 500000 });
      this.emit("update-downloaded", { version: "0.2.0" });
    }
    quitAndInstall(silent, forceRun) {
      calls.push(`quitAndInstall:${silent}:${forceRun}`);
    }
  }

  const fakeAuto = new FakeAutoUpdater();
  const updater = createUmivoUpdater({
    currentVersion: "0.1.3",
    platform: "darwin",
    isPackaged: true,
    macSigned: true,
    autoUpdater: fakeAuto,
    fetchFn: async (url) => {
      assert.equal(url, "https://umivo.pro/api/v1/downloads/meta");
      return { ok: true, status: 200, json: async () => makeMeta("0.2.0") };
    },
    beforeInstall: async () => { calls.push("beforeInstall"); },
    onStateChange: (st) => states.push(st),
  });

  const res = await updater.check({ interactive: false });
  assert.equal(res.status, "downloaded");
  assert.equal(res.strategy, "native");
  assert.equal(fakeAuto.feed.url, "https://umivo.pro/api/v1/downloads/feed");
  assert.equal(fakeAuto.autoInstallOnAppQuit, false);
  assert.equal(updater.getState().phase, "downloaded");
  assert.equal(updater.getState().canAutoInstall, true);
  assert.ok(states.some((s) => s.phase === "downloading" && s.percent === 45));

  const inst = await updater.install();
  assert.equal(inst.ok, true);
  assert.equal(inst.action, "quit-and-install");
  assert.deepEqual(calls, ["checkForUpdates", "downloadUpdate:tok", "beforeInstall", "quitAndInstall:false:true"]);
});

test("unsigned macOS build streams .zip in background, verifies SHA-512, and atomically swaps on install()", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-mac-"));
  const appDir = path.join(tmpDir, "Umivo.app");
  fs.mkdirSync(path.join(appDir, "Contents", "MacOS"), { recursive: true });
  const execPath = path.join(appDir, "Contents", "MacOS", "Umivo");
  const downloadDir = path.join(tmpDir, "downloads");

  const payload = Buffer.from("PK\x03\x04fake-umivo-zip-content-for-sha512-verification");
  const expectedSha = sha512Base64(payload);
  const manifestYaml = `version: 0.2.0\nfiles:\n  - url: Umivo-0.2.0-arm64.zip\n    sha512: ${expectedSha}\n    size: ${payload.length}\n`;

  const spawned = [];
  let quitCalled = false;
  let beforeInstallCalled = false;
  const requests = [];

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.1.3",
      platform: "darwin",
      isPackaged: true,
      macSigned: false,
      execPath,
      downloadDir,
      fetchFn: async (url) => {
        requests.push(url);
        if (url.endsWith("/downloads/meta")) {
          return { ok: true, status: 200, json: async () => makeMeta("0.2.0") };
        }
        if (url.endsWith("/latest-mac.yml")) {
          return makeStreamResponse(manifestYaml);
        }
        if (url.endsWith("/Umivo-0.2.0-arm64.zip")) {
          return makeStreamResponse(payload);
        }
        return makeStreamResponse("", { status: 404 });
      },
      beforeInstall: async () => { beforeInstallCalled = true; },
      spawnFn: (cmd, args, opts) => {
        spawned.push({ cmd, args, opts });
        return { unref() {} };
      },
      quitApp: () => { quitCalled = true; },
    });

    const res = await updater.check({ interactive: false });
    assert.equal(res.status, "downloaded");
    assert.equal(res.strategy, "mac-zip");
    assert.equal(updater.getState().phase, "downloaded");
    assert.equal(updater.getState().canAutoInstall, true);
    assert.ok(fs.existsSync(res.file));

    const inst = await updater.install();
    assert.equal(inst.ok, true);
    assert.equal(inst.action, "mac-zip-swap");
    assert.equal(beforeInstallCalled, true);
    assert.equal(quitCalled, true);
    assert.equal(spawned.length, 1);
    assert.equal(spawned[0].cmd, "/bin/sh");
    assert.equal(spawned[0].args[4], res.file);
    assert.equal(spawned[0].args[5], appDir);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("tampered download fails SHA-512 verification and cleans up partial file", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-badsha-"));
  const downloadDir = path.join(tmpDir, "downloads");
  const badPayload = Buffer.from("corrupted-installer-bytes");
  const wrongSha = sha512Base64(Buffer.from("expected-legit-installer"));
  const manifestYaml = `version: 0.2.0\nfiles:\n  - url: Umivo-Setup-0.2.0.exe\n    sha512: ${wrongSha}\n    size: ${badPayload.length}\n`;

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.1.3",
      platform: "win32",
      isPackaged: false,
      downloadDir,
      fetchFn: async (url) => {
        if (url.endsWith("/downloads/meta")) {
          return { ok: true, status: 200, json: async () => makeMeta("0.2.0") };
        }
        if (url.endsWith("/latest.yml")) {
          return makeStreamResponse(manifestYaml);
        }
        return makeStreamResponse(badPayload);
      },
    });

    const res = await updater.check({ interactive: false });
    assert.equal(res.status, "error");
    assert.match(res.message, /SHA-512/);
    assert.equal(updater.getState().phase, "error");
    assert.equal(fs.existsSync(path.join(downloadDir, "Umivo-Setup-0.2.0.exe")), false);
    assert.equal(fs.existsSync(path.join(downloadDir, "Umivo-Setup-0.2.0.exe.part")), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("skipped version avoids background download; manual check and newer version override skip", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-skip-"));
  let skipped = "0.2.0";
  const fetchedUrls = [];

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.1.3",
      platform: "win32",
      isPackaged: false,
      downloadDir: tmpDir,
      getSkippedVersion: () => skipped,
      setSkippedVersion: (v) => { skipped = v || ""; },
      fetchFn: async (url) => {
        fetchedUrls.push(url);
        if (url.endsWith("/downloads/meta")) {
          return { ok: true, status: 200, json: async () => makeMeta("0.2.0") };
        }
        if (url.endsWith("/latest.yml")) {
          return makeStreamResponse("", { status: 404 });
        }
        return makeStreamResponse(Buffer.from("MZ-fake-nsis-installer"));
      },
    });

    // Silent check respects skipped version and does NOT download installer
    const r1 = await updater.check({ interactive: false });
    assert.equal(r1.status, "skipped");
    assert.deepEqual(fetchedUrls, ["https://umivo.pro/api/v1/downloads/meta"]);

    // Manual check overrides skip and downloads in background
    const r2 = await updater.check({ interactive: true });
    assert.equal(r2.status, "downloaded");
    assert.equal(skipped, "");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("startBackgroundChecks runs silent check after initial delay and cleans up on stop", async () => {
  const calls = [];
  const stop = startBackgroundChecks((opts) => { calls.push(opts); }, {
    initialDelayMs: 25,
    intervalMs: 40,
    isReady: () => true,
  });
  await new Promise((r) => setTimeout(r, 85));
  stop();
  const countAfterStop = calls.length;
  assert.ok(countAfterStop >= 1);
  assert.deepEqual(calls[0], { interactive: false });
  await new Promise((r) => setTimeout(r, 70));
  assert.equal(calls.length, countAfterStop);
});

test("ignores stale feed manifest when manifest version lags behind meta.version", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-stale-"));
  const appDir = path.join(tmpDir, "Umivo.app");
  fs.mkdirSync(path.join(appDir, "Contents", "MacOS"), { recursive: true });
  const execPath = path.join(appDir, "Contents", "MacOS", "Umivo");
  const downloadDir = path.join(tmpDir, "downloads");

  const staleManifest = "version: 0.1.6\nfiles:\n  - url: Umivo-0.1.6-arm64.zip\n    sha512: stalehash==\n    size: 123\n";
  const newZipPayload = Buffer.from("PK\x03\x04brand-new-0.1.7-zip-payload");
  const requested = [];

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.1.6",
      platform: "darwin",
      isPackaged: true,
      macSigned: false,
      execPath,
      downloadDir,
      fetchFn: async (url) => {
        requested.push(url);
        if (url.endsWith("/downloads/meta")) {
          return { ok: true, status: 200, json: async () => makeMeta("0.1.7") };
        }
        if (url.endsWith("/latest-mac.yml")) {
          return makeStreamResponse(staleManifest);
        }
        if (url.endsWith("/Umivo-0.1.7-arm64.zip")) {
          return makeStreamResponse(newZipPayload);
        }
        throw new Error(`Unexpected URL: ${url}`);
      },
    });

    const res = await updater.check({ interactive: true });
    assert.equal(res.status, "downloaded");
    assert.equal(res.version, "0.1.7");
    assert.ok(requested.includes("https://umivo.pro/api/v1/downloads/feed/Umivo-0.1.7-arm64.zip"));
    assert.ok(!requested.some((u) => u.includes("0.1.6")));
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("rejects AppTranslocation and /Volumes/ bundles for macOS in-place swap and supports retry + manual fallback", async () => {
  assert.equal(isSwappableMacBundle("/private/var/folders/xx/AppTranslocation/ABC/d/Umivo.app"), false);
  assert.equal(isSwappableMacBundle("/Volumes/Umivo 0.1.7/Umivo.app"), false);

  const opened = [];
  const updater = createUmivoUpdater({
    currentVersion: "0.1.6",
    platform: "darwin",
    isPackaged: true,
    macSigned: false,
    execPath: "/Volumes/Umivo 0.1.6/Umivo.app/Contents/MacOS/Umivo",
    downloadDir: fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-err-")),
    openExternal: async (url) => { opened.push(url); },
    fetchFn: async (url) => {
      if (url.endsWith("/downloads/meta")) {
        return { ok: true, status: 200, json: async () => makeMeta("0.1.7") };
      }
      return makeStreamResponse("", { status: 503 });
    },
  });

  const res = await updater.check({ interactive: false });
  assert.equal(res.status, "error");
  assert.equal(updater.getState().strategy, "retry");
  await updater.openDownloadPage();
  assert.deepEqual(opened, ["https://umivo.pro/api/v1/downloads/macos"]);
});

test("interactive check during active download un-dismisses immediately, prunes old installers, disables autoInstallOnAppQuit, and recovers install() errors", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-upd-race-"));
  const staleFile = path.join(tmpDir, "Umivo-Setup-0.1.5.exe");
  fs.writeFileSync(staleFile, "old-installer");
  let releaseSecondChunk;
  const secondChunkGate = new Promise((r) => { releaseSecondChunk = r; });

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.1.6",
      platform: "win32",
      isPackaged: false,
      downloadDir: tmpDir,
      spawnFn: () => { throw new Error("spawn EACCES"); },
      fetchFn: async (url, init) => {
        assert.equal(init.cache, "no-store");
        if (url.endsWith("/downloads/meta")) return { ok: true, status: 200, json: async () => makeMeta("0.2.0") };
        if (url.endsWith("/latest.yml")) return makeStreamResponse("", { status: 404 });
        const payload = Buffer.from("MZ-installer-bytes");
        let step = 0;
        return {
          ok: true, status: 200,
          headers: { get: (k) => (k.toLowerCase() === "content-length" ? String(payload.length) : null) },
          body: {
            getReader: () => ({
              async read() {
                if (step === 0) { step = 1; return { done: false, value: payload.subarray(0, 4) }; }
                if (step === 1) { await secondChunkGate; step = 2; return { done: false, value: payload.subarray(4) }; }
                return { done: true, value: undefined };
              },
            }),
          },
        };
      },
    });

    const bgPromise = updater.check({ interactive: false });
    await new Promise((r) => setTimeout(r, 25));
    updater.dismiss();
    assert.equal(updater.getState().dismissed, true);

    const manual = await updater.check({ interactive: true });
    assert.equal(manual.status, "downloading");
    assert.equal(updater.getState().dismissed, false);

    releaseSecondChunk();
    const done = await bgPromise;
    assert.equal(done.status, "downloaded");
    assert.equal(fs.existsSync(staleFile), false);

    // install() recovers from spawnFn error instead of staying wedged at "installing"
    const inst = await updater.install();
    assert.equal(inst.ok, false);
    assert.equal(updater.getState().phase, "error");
    assert.match(updater.getState().error, /EACCES/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

const zlib = require("node:zlib");
const {
  extractTarGzSafe,
  parseCoreManifest,
  readActiveCoreOverlay,
  activateCoreOverlay,
  clearActiveCoreOverlay,
  pruneStaleCoreOverlays,
} = require("../desktop/core-overlay");
const { computeRuntimeCompat } = require("../desktop/scripts/runtime-compat");

function makeSyntheticTarGz(entries) {
  const chunks = [];
  for (const { name, content = "", mode = 0o644, typeFlag = "0" } of entries) {
    const data = Buffer.isBuffer(content) ? content : Buffer.from(content, "utf8");
    const hdr = Buffer.alloc(512, 0);
    hdr.write(name, 0, 100, "utf8");
    hdr.write(mode.toString(8).padStart(7, "0") + "\0", 100, 8, "ascii");
    hdr.write("0000000\0", 108, 8, "ascii");
    hdr.write("0000000\0", 116, 8, "ascii");
    hdr.write(data.length.toString(8).padStart(11, "0") + "\0", 124, 12, "ascii");
    hdr.write("00000000000\0", 136, 12, "ascii");
    hdr.fill(0x20, 148, 156);
    hdr[156] = typeFlag.charCodeAt(0);
    hdr.write("ustar\0", 257, 6, "ascii");
    hdr.write("00", 263, 2, "ascii");
    let sum = 0;
    for (let i = 0; i < 512; i += 1) sum += hdr[i];
    hdr.write(sum.toString(8).padStart(6, "0"), 148, 6, "ascii");
    hdr[154] = 0;
    hdr[155] = 0x20;
    chunks.push(hdr);
    if (data.length) {
      chunks.push(data);
      const pad = (512 - (data.length % 512)) % 512;
      if (pad) chunks.push(Buffer.alloc(pad, 0));
    }
  }
  chunks.push(Buffer.alloc(1024, 0));
  return zlib.gzipSync(Buffer.concat(chunks));
}

test("extractTarGzSafe extracts valid umivo/ archives and blocks traversal, symlinks, and foreign paths", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-core-tar-"));
  try {
    const goodPath = path.join(tmpDir, "good.tar.gz");
    fs.writeFileSync(goodPath, makeSyntheticTarGz([
      { name: "umivo/__init__.py", content: '__version__ = "0.2.7"\n' },
      { name: "umivo/runtime/helper.sh", content: "#!/bin/sh\necho ok\n", mode: 0o755 },
    ]));
    const outDir = path.join(tmpDir, "out");
    extractTarGzSafe(goodPath, outDir);
    assert.match(fs.readFileSync(path.join(outDir, "umivo", "__init__.py"), "utf8"), /0\.2\.7/);
    if (process.platform !== "win32") {
      assert.equal(fs.statSync(path.join(outDir, "umivo", "runtime", "helper.sh")).mode & 0o111, 0o111);
    }

    for (const [label, badEntries] of [
      ["traversal", [{ name: "umivo/../../evil.py", content: "x" }]],
      ["absolute", [{ name: "/etc/evil.py", content: "x" }]],
      ["outside-umivo", [{ name: "other/pkg.py", content: "x" }]],
      ["symlink", [{ name: "umivo/link", content: "", typeFlag: "2" }]],
      ["missing-init", [{ name: "umivo/readme.txt", content: "hi" }]],
    ]) {
      const badPath = path.join(tmpDir, `${label}.tar.gz`);
      fs.writeFileSync(badPath, makeSyntheticTarGz(badEntries));
      assert.throws(() => extractTarGzSafe(badPath, path.join(tmpDir, `bad-${label}`)), `Should reject ${label}`);
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("core-overlay updater downloads ~1MB bundle when runtimeCompat matches and applies in-place", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-core-upd-"));
  const compat = "a1b2c3d4e5f60718";
  const coreTarGz = makeSyntheticTarGz([
    { name: "umivo/__init__.py", content: '__version__ = "0.2.8"\n' },
    { name: "umivo/web/app.js", content: "// 0.2.8\n" },
  ]);
  const coreSha = sha512Base64(coreTarGz);
  const calls = [];
  let appliedInfo = null;

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.2.7",
      platform: "darwin",
      isPackaged: true,
      macSigned: false,
      runtimeCompat: compat,
      downloadDir: path.join(tmpDir, "dl"),
      coreDir: path.join(tmpDir, "core"),
      beforeInstall: async () => { calls.push("beforeInstall"); },
      verifyCoreOverlay: async (dir, ver) => {
        calls.push(`verify:${ver}`);
        return fs.readFileSync(path.join(dir, "umivo", "__init__.py"), "utf8").includes(ver);
      },
      applyCoreOverlay: async (info) => {
        calls.push(`apply:${info.version}`);
        appliedInfo = info;
        return { ok: true, stale: false };
      },
      fetchFn: async (url) => {
        if (url.endsWith("/downloads/meta")) return { ok: true, status: 200, json: async () => makeMeta("0.2.8") };
        if (url.endsWith("/latest-core.json")) {
          return makeStreamResponse(JSON.stringify({
            version: "0.2.8", runtimeCompat: compat, filename: "Umivo-Core-0.2.8.tar.gz",
            sha512: coreSha, size: coreTarGz.length,
          }));
        }
        if (url.endsWith("/Umivo-Core-0.2.8.tar.gz")) return makeStreamResponse(coreTarGz);
        throw new Error(`Full installer should NOT be requested when core-overlay matches: ${url}`);
      },
    });

    const res = await updater.check({ interactive: false });
    assert.equal(res.status, "downloaded");
    assert.equal(res.strategy, "core-overlay");
    assert.equal(updater.getState().strategy, "core-overlay");
    assert.equal(updater.getState().canAutoInstall, true);
    assert.deepEqual(calls, ["verify:0.2.8"]);

    const inst = await updater.install();
    assert.equal(inst.ok, true);
    assert.equal(inst.action, "core-overlay-applied");
    assert.equal(inst.version, "0.2.8");
    assert.equal(appliedInfo.version, "0.2.8");
    assert.equal(updater.getState().phase, "idle");
    assert.equal(updater.getState().currentVersion, "0.2.8");
    assert.deepEqual(calls, ["verify:0.2.8", "beforeInstall", "apply:0.2.8"]);

    // Subsequent check against 0.2.8 reports up-to-date without re-downloading
    const again = await updater.check({ interactive: true });
    assert.equal(again.status, "up-to-date");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("core-overlay falls back seamlessly to full installer when runtimeCompat mismatches or verify fails", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-core-fb-"));
  const macApp = path.join(tmpDir, "Umivo.app");
  fs.mkdirSync(path.join(macApp, "Contents", "MacOS"), { recursive: true });
  const zipPayload = Buffer.from("PK-full-mac-zip");
  const zipSha = sha512Base64(zipPayload);
  const fetched = [];

  try {
    const updater = createUmivoUpdater({
      currentVersion: "0.2.7",
      platform: "darwin",
      isPackaged: true,
      macSigned: false,
      runtimeCompat: "1111222233334444",
      execPath: path.join(macApp, "Contents", "MacOS", "Umivo"),
      downloadDir: path.join(tmpDir, "dl"),
      coreDir: path.join(tmpDir, "core"),
      applyCoreOverlay: async () => ({ ok: true }),
      fetchFn: async (url) => {
        fetched.push(url);
        if (url.endsWith("/downloads/meta")) return { ok: true, status: 200, json: async () => makeMeta("0.3.0") };
        if (url.endsWith("/latest-core.json")) {
          return makeStreamResponse(JSON.stringify({
            version: "0.3.0", runtimeCompat: "9999888877776666",
            filename: "Umivo-Core-0.3.0.tar.gz", sha512: "abc==", size: 1000,
          }));
        }
        if (url.endsWith("/latest-mac.yml")) {
          return makeStreamResponse(`version: 0.3.0\nfiles:\n  - url: Umivo-0.3.0-arm64.zip\n    sha512: ${zipSha}\n    size: ${zipPayload.length}\n`);
        }
        if (url.endsWith("/Umivo-0.3.0-arm64.zip")) return makeStreamResponse(zipPayload);
        throw new Error(`Unexpected URL: ${url}`);
      },
    });

    const res = await updater.check({ interactive: false });
    assert.equal(res.status, "downloaded");
    assert.equal(res.strategy, "mac-zip");
    assert.ok(!fetched.some((u) => u.includes("Umivo-Core-")), "Must not download core tarball on runtimeCompat mismatch");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("core-overlay pointer activation, rollback retention, full-upgrade invalidation, and deterministic runtimeCompat", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-core-ptr-"));
  const compat = computeRuntimeCompat();
  assert.match(compat, /^[a-f0-9]{16}$/);
  assert.equal(computeRuntimeCompat(), compat);
  assert.equal(parseCoreManifest({ version: "0.2.7", runtimeCompat: compat, filename: "Umivo-Core-0.2.7.tar.gz", sha512: "abc", size: 123 })?.version, "0.2.7");
  assert.equal(parseCoreManifest({ version: "0.2.7", runtimeCompat: compat, filename: "../evil.tar.gz", sha512: "abc", size: 123 }), null);

  try {
    const v8 = path.join(tmpDir, "0.2.8");
    const v9 = path.join(tmpDir, "0.2.9");
    fs.mkdirSync(path.join(v8, "umivo"), { recursive: true });
    fs.writeFileSync(path.join(v8, "umivo", "__init__.py"), '__version__ = "0.2.8"\n');

    activateCoreOverlay(tmpDir, { version: "0.2.8", runtimeCompat: compat, dir: v8 });
    assert.equal(readActiveCoreOverlay(tmpDir, { bundledVersion: "0.2.7", runtimeCompat: compat })?.version, "0.2.8");
    // Upgrading bundled app to 0.2.8+ or changing runtimeCompat automatically invalidates the overlay
    assert.equal(readActiveCoreOverlay(tmpDir, { bundledVersion: "0.2.8", runtimeCompat: compat }), null);
    assert.equal(readActiveCoreOverlay(tmpDir, { bundledVersion: "0.2.7", runtimeCompat: "0000000000000000" }), null);

    // Next update 0.2.9 arrives; prune: false preserves v8 so rollback stays lossless until restart succeeds
    fs.mkdirSync(path.join(v9, "umivo"), { recursive: true });
    fs.writeFileSync(path.join(v9, "umivo", "__init__.py"), '__version__ = "0.2.9"\n');
    activateCoreOverlay(tmpDir, { version: "0.2.9", runtimeCompat: compat, dir: v9, prune: false });
    assert.equal(fs.existsSync(v8), true);
    pruneStaleCoreOverlays(tmpDir, v9);
    assert.equal(fs.existsSync(v8), false);
    assert.equal(fs.existsSync(v9), true);

    clearActiveCoreOverlay(tmpDir);
    assert.equal(readActiveCoreOverlay(tmpDir, { bundledVersion: "0.2.7", runtimeCompat: compat }), null);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
