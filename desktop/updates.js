// Umivo desktop seamless auto-updater:
//   1. Checks `https://umivo.pro/api/v1/downloads/meta` (zero secrets in client).
//   2. Primary path: `electron-updater` generic feed (`https://umivo.pro/api/v1/downloads/feed`) with
//      silent background download, .blockmap delta updates, SHA-512 verification, and 1-click `quitAndInstall()`.
//   3. Fallback path (unsigned macOS builds or missing feed YAML): in-app background streaming download with
//      progress events + SHA-512 verification + atomic macOS `.app` zip swap / silent Windows NSIS / local installer.
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const yaml = require("js-yaml");
const semver = require("semver");
const { parseCoreManifest, extractTarGzSafe } = require("./core-overlay");

const DEFAULT_ORIGIN = "https://umivo.pro";
const AUTO_CHECK_INITIAL_DELAY_MS = 12_000;
const AUTO_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;
const FETCH_TIMEOUT_MS = 15_000;
const DOWNLOAD_TIMEOUT_MS = 15 * 60 * 1000;
const MAX_NOTES_LENGTH = 600;
const PROGRESS_EMIT_INTERVAL_MS = 200;

const MAC_SWAP_SCRIPT = [
  "set -eu",
  'PID="$1"; ZIP="$2"; APP="$3"',
  'PARENT_DIR="$(dirname "$APP")"; LOG_DIR="$(dirname "$ZIP")"; LOG="$LOG_DIR/last-update.log"',
  'mkdir -p "$LOG_DIR" 2>/dev/null || true',
  'exec >"$LOG" 2>&1',
  'echo "[umivo-updater] $(date -u +%Y-%m-%dT%H:%M:%SZ) start pid=$PID app=$APP zip=$ZIP"',
  'STAGE="$(mktemp -d "${PARENT_DIR}/.umivo-update.XXXXXX" 2>/dev/null || mktemp -d "${TMPDIR:-/tmp}/umivo-update.XXXXXX")"',
  'BACKUP="${APP}.prev.${PID}"',
  'cleanup() { rm -rf "$STAGE" 2>/dev/null || true; }',
  "trap cleanup EXIT",
  'i=0; while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 200 ]; do sleep 0.1; i=$((i + 1)); done',
  'if kill -0 "$PID" 2>/dev/null; then echo "[umivo-updater] parent still running after 20s; aborting"; exit 1; fi',
  'echo "[umivo-updater] parent exited after ${i} ticks; extracting zip..."',
  'ditto -xk "$ZIP" "$STAGE"',
  'NEW_APP="$(find "$STAGE" -maxdepth 2 -name "*.app" -type d | head -n 1)"',
  'if [ -z "$NEW_APP" ] || [ ! -f "$NEW_APP/Contents/Info.plist" ]; then echo "[umivo-updater] invalid app bundle in zip"; exit 1; fi',
  'rm -rf "$BACKUP" 2>/dev/null || true',
  'if [ -d "$APP" ]; then mv "$APP" "$BACKUP"; fi',
  'if ! mv "$NEW_APP" "$APP" 2>/dev/null; then',
  '  echo "[umivo-updater] mv failed, retrying with ditto..."',
  '  if ! ditto "$NEW_APP" "$APP"; then',
  '    echo "[umivo-updater] swap failed, restoring backup"',
  '    rm -rf "$APP" 2>/dev/null || true',
  '    if [ -d "$BACKUP" ]; then mv "$BACKUP" "$APP" 2>/dev/null || true; fi',
  "    exit 1",
  "  fi",
  "fi",
  'xattr -cr "$APP" 2>/dev/null || true',
  'rm -rf "$BACKUP" 2>/dev/null || true',
  'rm -f "$ZIP" 2>/dev/null || true',
  'echo "[umivo-updater] swap succeeded, launching $APP"',
  'open -n "$APP"',
].join("\n");

const LINUX_SWAP_SCRIPT = [
  "set -eu",
  'PID="$1"; NEW_IMG="$2"; TARGET="$3"',
  'TMP="$(dirname "$TARGET")/.umivo-update.$$.tmp"',
  'trap \'rm -f "$TMP" 2>/dev/null || true\' EXIT',
  'i=0; while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 150 ]; do sleep 0.1; i=$((i + 1)); done',
  'if kill -0 "$PID" 2>/dev/null; then exit 1; fi',
  'cp -f "$NEW_IMG" "$TMP" && chmod +x "$TMP" && mv -f "$TMP" "$TARGET" && rm -f "$NEW_IMG"',
  '"$TARGET" >/dev/null 2>&1 &',
].join("\n");

const isLoopbackHttp = (u) => u.protocol === "http:" && (u.hostname === "127.0.0.1" || u.hostname === "localhost");
const normalizeVersion = (raw) => (typeof raw === "string" ? semver.valid(raw.trim().replace(/^v/i, "")) || "" : "");
const feedManifestName = (platform) => (platform === "darwin" ? "latest-mac.yml" : platform === "win32" ? "latest.yml" : "latest-linux.yml");
const buildMacSwapScript = () => MAC_SWAP_SCRIPT;

function normalizeOrigin(raw) {
  const value = typeof raw === "string" ? raw.trim().replace(/\/+$/, "") : "";
  if (!value) return DEFAULT_ORIGIN;
  try {
    const parsed = new URL(value);
    if (parsed.protocol === "https:" || isLoopbackHttp(parsed)) return `${parsed.protocol}//${parsed.host}`;
  } catch { /* fall back to default */ }
  return DEFAULT_ORIGIN;
}

function isTrustedDownloadUrl(candidate, origin) {
  if (typeof candidate !== "string" || !candidate.trim()) return false;
  try {
    const url = new URL(candidate.trim());
    const base = new URL(origin);
    if (url.origin === base.origin && (url.protocol === "https:" || isLoopbackHttp(url))) return true;
    return base.hostname === "umivo.pro" && url.protocol === "https:" && url.hostname.endsWith(".umivo.pro");
  } catch {
    return false;
  }
}

const pickTrustedUrl = (raw, origin, fallback = "") =>
  (typeof raw === "string" && isTrustedDownloadUrl(raw, origin) ? raw.trim() : fallback);

function formatReleaseNotes(raw) {
  if (typeof raw !== "string") return "";
  const cleaned = raw.replace(/\r\n/g, "\n").split("\n")
    .map((line) => line.replace(/^#{1,6}\s+/, "").trimEnd())
    .join("\n").replace(/\n{3,}/g, "\n\n").trim();
  return (!cleaned || cleaned.length <= MAX_NOTES_LENGTH) ? cleaned : `${cleaned.slice(0, MAX_NOTES_LENGTH - 1).trimEnd()}…`;
}

function parseMeta(meta, currentVersion, platform, origin = DEFAULT_ORIGIN) {
  if (!meta || typeof meta !== "object" || meta.available === false) return null;
  const current = normalizeVersion(currentVersion);
  const remote = normalizeVersion(meta.version);
  if (!current || !remote || !semver.gt(remote, current)) return null;

  const safeOrigin = normalizeOrigin(origin);
  const entry = platform === "darwin" ? meta.macos : platform === "win32" ? meta.windows : meta.linux;
  const feedUrl = pickTrustedUrl(meta.feed_url, safeOrigin, `${safeOrigin}/api/v1/downloads/feed`).replace(/\/+$/, "");
  const coreEntry = meta.core && typeof meta.core === "object" ? meta.core : null;
  const coreManifestUrl = pickTrustedUrl(coreEntry?.manifest_url, safeOrigin, `${feedUrl}/latest-core.json`);
  return {
    version: remote,
    url: pickTrustedUrl(entry?.url || meta.release_url, safeOrigin, `${safeOrigin}/`),
    filename: typeof entry?.filename === "string" ? entry.filename.trim() : "",
    zipUrl: pickTrustedUrl(entry?.zip_url, safeOrigin, ""),
    zipFilename: typeof entry?.zip_filename === "string" ? entry.zip_filename.trim() : "",
    feedUrl,
    manifestUrl: pickTrustedUrl(entry?.feed_manifest, safeOrigin, `${feedUrl}/${feedManifestName(platform)}`),
    coreManifestUrl,
    notes: formatReleaseNotes(meta.notes || meta.changelog || meta.release_notes || ""),
  };
}

function parseFeedManifest(rawText) {
  if (typeof rawText !== "string" || !rawText.trim()) return null;
  try {
    const data = yaml.load(rawText);
    if (!data || typeof data !== "object") return null;
    const version = normalizeVersion(String(data.version || ""));
    if (!version) return null;
    const files = Array.isArray(data.files)
      ? data.files
          .filter((f) => f && typeof f === "object" && typeof f.url === "string")
          .map((f) => ({
            url: f.url.trim(),
            sha512: typeof f.sha512 === "string" ? f.sha512.trim() : "",
            size: Number.isFinite(Number(f.size)) ? Number(f.size) : 0,
          }))
      : [];
    if (!files.length && typeof data.path === "string" && data.path.trim()) {
      files.push({ url: data.path.trim(), sha512: typeof data.sha512 === "string" ? data.sha512.trim() : "", size: 0 });
    }
    return {
      version, files,
      path: typeof data.path === "string" ? data.path.trim() : (files[0]?.url || ""),
      sha512: typeof data.sha512 === "string" ? data.sha512.trim() : (files[0]?.sha512 || ""),
    };
  } catch {
    return null;
  }
}

function resolveMacAppBundlePath(execPath = process.execPath) {
  const idx = typeof execPath === "string" ? execPath.indexOf(".app/") : -1;
  return idx === -1 ? "" : execPath.slice(0, idx + 4);
}

function isWritableDirectory(dirPath) {
  try { fs.accessSync(dirPath, fs.constants.W_OK); return true; } catch { return false; }
}

function isSwappableMacBundle(appBundle) {
  if (!appBundle || typeof appBundle !== "string") return false;
  if (appBundle.includes("/AppTranslocation/") || appBundle.startsWith("/Volumes/")) return false;
  return isWritableDirectory(path.dirname(appBundle)) && (!fs.existsSync(appBundle) || isWritableDirectory(appBundle));
}

function canUseNativeUpdater({
  platform = process.platform, isPackaged = false, macSigned = false,
  appImagePath = process.env.APPIMAGE || "", autoUpdater = null,
} = {}) {
  if (!isPackaged || !autoUpdater) return false;
  return platform === "win32" || (platform === "darwin" ? Boolean(macSigned) : platform === "linux" && Boolean(appImagePath));
}

function sanitizeFilename(raw, fallback = "umivo-update.bin") {
  const base = path.basename(String(raw || "").trim());
  return (!base || base === "." || base === ".." || !/^[A-Za-z0-9._-]{3,160}$/.test(base)) ? fallback : base;
}

function verifyFileHash(filePath, expectedSha512) {
  if (!expectedSha512) return Promise.resolve(true);
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha512");
    const stream = fs.createReadStream(filePath);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("error", reject);
    stream.on("end", () => resolve(hash.digest("base64") === expectedSha512));
  });
}

function pruneOldInstallers(dir, keepName) {
  try {
    for (const name of fs.readdirSync(dir)) {
      if (name !== keepName && name.startsWith("Umivo-")) {
        try { fs.unlinkSync(path.join(dir, name)); } catch { /* ignore */ }
      }
    }
  } catch { /* ignore */ }
}

function writeChunkWithDrain(out, buf, getErr) {
  if (getErr()) return Promise.reject(getErr());
  if (out.write(buf)) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const off = () => { out.off("drain", onDrain); out.off("error", onErr); out.off("close", onClose); };
    const onDrain = () => { off(); resolve(); };
    const onErr = (e) => { off(); reject(e); };
    const onClose = () => { off(); reject(getErr() || new Error("Поток записи обновления закрыт")); };
    out.once("drain", onDrain); out.once("error", onErr); out.once("close", onClose);
  });
}

function createUmivoUpdater({
  currentVersion, platform = process.platform, origin = DEFAULT_ORIGIN,
  isPackaged = false, macSigned = false, runtimeCompat = "", execPath = process.execPath,
  appImagePath = process.env.APPIMAGE || "", downloadDir = path.join(os.tmpdir(), "umivo-updates"),
  coreDir = path.join(downloadDir, "core"),
  autoUpdater = null, fetchFn = fetch, showDialog = null,
  openExternal = async () => {}, openPath = async () => "", quitApp = () => {},
  beforeInstall = async () => {}, verifyCoreOverlay = null, applyCoreOverlay = null, spawnFn = spawn,
  getSkippedVersion = () => "", setSkippedVersion = () => {}, onStateChange = () => {},
} = {}) {
  const safeOrigin = normalizeOrigin(origin);
  const localCompat = typeof runtimeCompat === "string" ? runtimeCompat.trim().toLowerCase() : "";
  let current = normalizeVersion(currentVersion);
  const userAgent = () => `Umivo-desktop/${current || "0.0.0"}`;
  let state = {
    phase: "idle", currentVersion: current || String(currentVersion || ""), version: "", notes: "",
    percent: 0, transferred: 0, total: 0, bytesPerSecond: 0, strategy: "none", url: "",
    downloadedFile: "", error: "", dismissed: false, canAutoInstall: false,
  };

  let activeDownload = null, activeCheck = null, nativeConfigured = false, lastProgressEmit = 0;

  function emit(patch = {}) {
    state = { ...state, ...patch };
    try { onStateChange({ ...state }); } catch { /* never fail updater on UI listener error */ }
    return { ...state };
  }

  const getState = () => ({ ...state });
  const updateFields = (update, extra) => ({
    version: update.version, notes: update.notes, url: update.url, dismissed: false, error: "", ...extra,
  });

  const requestUrl = (url, { accept, timeoutMs = FETCH_TIMEOUT_MS, redirect } = {}) => fetchFn(url, {
    headers: { ...(accept ? { Accept: accept } : {}), "User-Agent": userAgent() },
    cache: "no-store",
    ...(redirect ? { redirect } : {}),
    signal: AbortSignal.timeout(timeoutMs),
  });

  async function fetchMeta() {
    const res = await requestUrl(`${safeOrigin}/api/v1/downloads/meta`, { accept: "application/json" });
    if (!res.ok) { const err = new Error(`HTTP ${res.status}`); err.httpStatus = res.status; throw err; }
    return res.json();
  }

  async function fetchFeedManifest(manifestUrl) {
    if (!manifestUrl) return null;
    try {
      const res = await requestUrl(manifestUrl, { accept: "text/yaml, text/plain, */*" });
      return (res.ok && typeof res.text === "function") ? parseFeedManifest(await res.text()) : null;
    } catch { return null; }
  }

  async function fetchCoreManifest(manifestUrl) {
    if (!manifestUrl || !isTrustedDownloadUrl(manifestUrl, safeOrigin)) return null;
    try {
      const res = await requestUrl(manifestUrl, { accept: "application/json, text/plain, */*" });
      if (!res.ok) return null;
      const body = typeof res.text === "function" ? await res.text() : JSON.stringify(await res.json());
      return parseCoreManifest(body);
    } catch { return null; }
  }

  async function streamVerifiedDownload(url, destPath, { expectedSha512 = "", expectedSize = 0, strategy = "installer", canAutoInstall = false, res: preRes = null } = {}) {
    const res = preRes || await requestUrl(url, { redirect: "follow", timeoutMs: DOWNLOAD_TIMEOUT_MS });
    if (!res.ok) {
      const err = new Error(`Ошибка загрузки обновления (HTTP ${res.status})`);
      err.httpStatus = res.status;
      throw err;
    }
    const partPath = `${destPath}.part`;
    const headerLen = Number(res.headers?.get?.("content-length") || 0);
    const encoded = Boolean(res.headers?.get?.("content-encoding"));
    const total = !encoded && headerLen > 0 ? headerLen : (expectedSize || 0);
    const hash = expectedSha512 ? crypto.createHash("sha512") : null;
    const startedAt = Date.now();
    let transferred = 0, reader = null, streamErr = null;

    fs.mkdirSync(path.dirname(destPath), { recursive: true });
    const out = fs.createWriteStream(partPath);
    out.on("error", (err) => { streamErr = err; });
    try {
      if (res.body && typeof res.body.getReader === "function") {
        reader = res.body.getReader();
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          const buf = Buffer.from(value);
          if (hash) hash.update(buf);
          await writeChunkWithDrain(out, buf, () => streamErr);
          transferred += buf.length;
          const now = Date.now();
          if (now - lastProgressEmit >= PROGRESS_EMIT_INTERVAL_MS || (total > 0 && transferred >= total)) {
            lastProgressEmit = now;
            emit({
              phase: "downloading",
              percent: total > 0 ? Math.min(99, Math.round((transferred / total) * 100)) : 0,
              transferred, total,
              bytesPerSecond: Math.round(transferred / Math.max(0.1, (now - startedAt) / 1000)),
              strategy, canAutoInstall,
            });
          }
        }
      } else if (typeof res.arrayBuffer === "function") {
        const buf = Buffer.from(await res.arrayBuffer());
        if (hash) hash.update(buf);
        await writeChunkWithDrain(out, buf, () => streamErr);
        transferred = buf.length;
      } else {
        throw new Error("Download stream unavailable");
      }
      if (streamErr) throw streamErr;
      await new Promise((resolve, reject) => {
        out.once("error", reject);
        out.end(() => (streamErr ? reject(streamErr) : resolve()));
      });
      if (transferred <= 0 || (!encoded && headerLen > 0 && transferred !== headerLen)) {
        throw new Error("Загрузка обновления оборвалась неполностью.");
      }
      if (hash && hash.digest("base64") !== expectedSha512) {
        throw new Error("Контрольная сумма SHA-512 обновления не совпала.");
      }
      fs.renameSync(partPath, destPath);
      return { transferred, total: total || transferred };
    } catch (err) {
      try { await reader?.cancel?.(); } catch { /* ignore */ }
      await new Promise((resolve) => {
        if (out.closed || out.destroyed) return resolve();
        out.once("close", resolve);
        out.destroy();
      });
      try { fs.unlinkSync(partPath); } catch { /* ignore */ }
      throw err;
    }
  }

  async function tryDownloadCoreOverlay(update) {
    if (!localCompat || typeof applyCoreOverlay !== "function" || !update.coreManifestUrl) return null;
    const manifest = await fetchCoreManifest(update.coreManifestUrl);
    if (!manifest || manifest.version !== update.version || manifest.runtimeCompat !== localCompat) return null;

    const coreUrl = `${update.feedUrl}/${manifest.filename}`;
    if (!isTrustedDownloadUrl(coreUrl, safeOrigin)) return null;

    const targetDir = path.join(coreDir, manifest.version);
    if (fs.existsSync(path.join(targetDir, "umivo", "__init__.py"))) {
      const ok = typeof verifyCoreOverlay === "function"
        ? await verifyCoreOverlay(targetDir, manifest.version).catch(() => false)
        : true;
      if (ok) {
        return finishDirectDownload(
          update,
          { strategy: "core-overlay", canAutoInstall: true },
          targetDir,
          manifest.size || 0,
          manifest.size || 0,
        );
      }
      try { fs.rmSync(targetDir, { recursive: true, force: true }); } catch { /* ignore */ }
    }

    emit(updateFields(update, {
      phase: "downloading", percent: 0, transferred: 0, total: manifest.size || 0, bytesPerSecond: 0,
      strategy: "core-overlay", downloadedFile: "", canAutoInstall: true,
    }));

    const archivePath = path.join(downloadDir, manifest.filename);
    const stageDir = path.join(coreDir, `.staging-${manifest.version}-${process.pid}-${Date.now()}`);
    try {
      const { transferred, total } = await streamVerifiedDownload(coreUrl, archivePath, {
        expectedSha512: manifest.sha512,
        expectedSize: manifest.size,
        strategy: "core-overlay",
        canAutoInstall: true,
      });
      extractTarGzSafe(archivePath, stageDir);
      if (typeof verifyCoreOverlay === "function") {
        const verified = await verifyCoreOverlay(stageDir, manifest.version);
        if (!verified) throw new Error("Проверка обновления ядра не пройдена.");
      }
      fs.mkdirSync(coreDir, { recursive: true });
      fs.rmSync(targetDir, { recursive: true, force: true });
      fs.renameSync(stageDir, targetDir);
      try { fs.unlinkSync(archivePath); } catch { /* ignore */ }
      return finishDirectDownload(
        update,
        { strategy: "core-overlay", canAutoInstall: true },
        targetDir,
        transferred,
        total,
      );
    } catch {
      try { fs.unlinkSync(archivePath); } catch { /* ignore */ }
      try { fs.rmSync(stageDir, { recursive: true, force: true }); } catch { /* ignore */ }
      return null;
    }
  }

  function ensureNativeWired() {
    if (!autoUpdater || nativeConfigured) return;
    nativeConfigured = true;
    autoUpdater.autoDownload = false;
    // Never install silently on ordinary quit — install() must run beforeInstall() first.
    autoUpdater.autoInstallOnAppQuit = false;
    autoUpdater.allowDowngrade = false;
    if (typeof autoUpdater.on !== "function") return;
    autoUpdater.on("download-progress", (info) => {
      const now = Date.now();
      const pct = Math.max(0, Math.min(100, Math.round(Number(info?.percent || 0))));
      if (pct < 100 && now - lastProgressEmit < PROGRESS_EMIT_INTERVAL_MS) return;
      lastProgressEmit = now;
      emit({
        phase: "downloading", percent: pct, transferred: Number(info?.transferred || 0),
        total: Number(info?.total || 0), bytesPerSecond: Number(info?.bytesPerSecond || 0),
        strategy: "native", canAutoInstall: true,
      });
    });
    autoUpdater.on("error", () => {});
  }

  async function downloadViaNative(update) {
    ensureNativeWired();
    autoUpdater.setFeedURL?.({ provider: "generic", url: update.feedUrl });
    emit(updateFields(update, {
      phase: "downloading", percent: 0, transferred: 0, total: 0, bytesPerSecond: 0,
      strategy: "native", canAutoInstall: true,
    }));
    const checkRes = await autoUpdater.checkForUpdates();
    const remoteVer = normalizeVersion(String(checkRes?.updateInfo?.version || ""));
    if (!remoteVer || !semver.gt(remoteVer, current)) throw new Error("Native feed did not advertise newer version");
    await autoUpdater.downloadUpdate(checkRes.cancellationToken);
    emit(updateFields(update, {
      phase: "downloaded", version: remoteVer, percent: 100, strategy: "native", canAutoInstall: true,
    }));
    return { status: "downloaded", version: remoteVer, strategy: "native", dialogShown: false };
  }

  function pickDirectDownloadTarget(update, manifest, skipMacZip = false) {
    const matched = manifest && manifest.version === update.version ? manifest : null;
    if (!skipMacZip && platform === "darwin" && isSwappableMacBundle(resolveMacAppBundlePath(execPath))) {
      const zip = matched?.files?.find((f) => f.url.endsWith(".zip"));
      const zipName = sanitizeFilename(zip?.url || update.zipFilename, `Umivo-${update.version}-arm64.zip`);
      const zipUrl = zip ? `${update.feedUrl}/${zipName}` : (update.zipUrl || "");
      if (zipUrl && isTrustedDownloadUrl(zipUrl, safeOrigin)) {
        return { url: zipUrl, filename: zipName, sha512: zip?.sha512 || "", size: zip?.size || 0, strategy: "mac-zip", canAutoInstall: true };
      }
    }
    const ext = platform === "darwin" ? ".dmg" : platform === "win32" ? ".exe" : ".AppImage";
    const entry = matched?.files?.find((f) => f.url.endsWith(ext))
      || (matched?.path?.endsWith(ext) ? { url: matched.path, sha512: matched.sha512, size: 0 } : null);
    const fallbackName = platform === "darwin" ? `Umivo-${update.version}-arm64.dmg`
      : platform === "win32" ? `Umivo-Setup-${update.version}.exe` : `Umivo-${update.version}-x86_64.AppImage`;
    const canAutoInstall = platform === "win32"
      || (platform === "linux" && Boolean(appImagePath) && isWritableDirectory(path.dirname(appImagePath)));
    return {
      url: update.url, filename: sanitizeFilename(update.filename || entry?.url, fallbackName),
      sha512: entry?.sha512 || "", size: entry?.size || 0, strategy: "installer", canAutoInstall,
    };
  }

  function finishDirectDownload(update, target, filePath, transferred, total) {
    emit(updateFields(update, {
      phase: "downloaded", percent: 100, transferred, total: total || transferred, bytesPerSecond: 0,
      strategy: target.strategy, downloadedFile: filePath, canAutoInstall: target.canAutoInstall,
    }));
    return {
      status: "downloaded", version: update.version, strategy: target.strategy, file: filePath,
      message: `Обновление Umivo ${update.version} загружено и готово к установке.`, dialogShown: false,
    };
  }

  async function tryCachedDownload(target, update) {
    const finalPath = path.join(downloadDir, target.filename);
    if (!fs.existsSync(finalPath)) return null;
    try {
      const st = fs.statSync(finalPath);
      if (st.size > 0 && (!target.size || st.size === target.size) && await verifyFileHash(finalPath, target.sha512)) {
        return finishDirectDownload(update, target, finalPath, st.size, st.size);
      }
      fs.unlinkSync(finalPath);
    } catch { /* re-download cleanly */ }
    return null;
  }

  async function downloadDirectToDisk(update) {
    const manifest = await fetchFeedManifest(update.manifestUrl);
    let activeTarget = pickDirectDownloadTarget(update, manifest);
    if (!isTrustedDownloadUrl(activeTarget.url, safeOrigin)) throw new Error("Untrusted download URL");

    fs.mkdirSync(downloadDir, { recursive: true });
    const cached = await tryCachedDownload(activeTarget, update);
    if (cached) return cached;

    emit(updateFields(update, {
      phase: "downloading", percent: 0, transferred: 0, total: activeTarget.size || 0, bytesPerSecond: 0,
      strategy: activeTarget.strategy, downloadedFile: "", canAutoInstall: activeTarget.canAutoInstall,
    }));

    const fetchDownload = (url) => requestUrl(url, { redirect: "follow", timeoutMs: DOWNLOAD_TIMEOUT_MS });
    let res = await fetchDownload(activeTarget.url);
    if (!res.ok && activeTarget.strategy === "mac-zip" && update.url && update.url !== activeTarget.url) {
      activeTarget = pickDirectDownloadTarget(update, manifest, true);
      if (!isTrustedDownloadUrl(activeTarget.url, safeOrigin)) throw new Error("Untrusted download URL");
      const cachedFallback = await tryCachedDownload(activeTarget, update);
      if (cachedFallback) return cachedFallback;
      res = await fetchDownload(activeTarget.url);
    }
    if (!res.ok) throw new Error(`Ошибка загрузки обновления (HTTP ${res.status})`);

    const activeFinalPath = path.join(downloadDir, activeTarget.filename);
    const { transferred, total } = await streamVerifiedDownload(activeTarget.url, activeFinalPath, {
      res,
      expectedSha512: activeTarget.sha512,
      expectedSize: activeTarget.size,
      strategy: activeTarget.strategy,
      canAutoInstall: activeTarget.canAutoInstall,
    });
    pruneOldInstallers(downloadDir, activeTarget.filename);
    return finishDirectDownload(update, activeTarget, activeFinalPath, transferred, total);
  }

  function startDownload(update) {
    if (activeDownload) return activeDownload;
    activeDownload = (async () => {
      if (localCompat && typeof applyCoreOverlay === "function") {
        try {
          const coreRes = await tryDownloadCoreOverlay(update);
          if (coreRes) return coreRes;
        } catch { /* fall back cleanly to full installer */ }
      }
      if (canUseNativeUpdater({ platform, isPackaged, macSigned, appImagePath, autoUpdater })) {
        try { return await downloadViaNative(update); } catch { /* fall back to direct downloader */ }
      }
      return downloadDirectToDisk(update);
    })().finally(() => { activeDownload = null; });
    return activeDownload;
  }

  function alreadyDownloadedResponse(unDismiss) {
    if (unDismiss) emit({ dismissed: false });
    return {
      status: "downloaded", version: state.version, strategy: state.strategy,
      message: `Обновление Umivo ${state.version} уже загружено. Нажмите «Перезапустить и обновить».`, dialogShown: false,
    };
  }

  function check(opts = {}) {
    if (state.phase === "downloading" && activeDownload) {
      if (opts.interactive) emit({ dismissed: false });
      return Promise.resolve({
        status: "downloading", version: state.version, percent: state.percent,
        message: `Загрузка обновления Umivo ${state.version} (${state.percent}%)…`, dialogShown: false,
      });
    }
    if (activeCheck) return activeCheck;
    activeCheck = _check(opts).finally(() => { activeCheck = null; });
    return activeCheck;
  }

  async function _check({ interactive = false, autoDownload = true } = {}) {
    if (!current) {
      return interactive
        ? { status: "error", message: "Не удалось определить текущую версию Umivo.", dialogShown: false }
        : { status: "skipped", dialogShown: false };
    }
    const alreadyReady = state.phase === "downloaded" && state.version && semver.gt(state.version, current);
    if (interactive && !alreadyReady) emit({ phase: "checking", error: "" });

    let meta;
    try {
      meta = await fetchMeta();
    } catch (error) {
      if (alreadyReady) return alreadyDownloadedResponse(interactive);
      const message = error?.httpStatus
        ? `Не удалось проверить обновления (HTTP ${error.httpStatus}).`
        : "Не удалось проверить обновления. Проверьте подключение к сети.";
      if (interactive) emit({ phase: "error", error: message });
      return interactive ? { status: "error", message, dialogShown: false } : { status: "error", dialogShown: false };
    }

    const update = parseMeta(meta, current, platform, safeOrigin);
    if (!update) {
      if (interactive) emit({ phase: "up-to-date", error: "", version: "" });
      return interactive
        ? { status: "up-to-date", message: `Установлена последняя версия Umivo (${current}).`, dialogShown: false }
        : { status: "up-to-date", dialogShown: false };
    }
    if (alreadyReady && !semver.gt(update.version, state.version)) return alreadyDownloadedResponse(true);

    const skipped = normalizeVersion(getSkippedVersion?.() || "");
    if (!interactive && skipped === update.version) return { status: "skipped", version: update.version, dialogShown: false };
    if (interactive && skipped === update.version) setSkippedVersion(null);

    emit(updateFields(update, { phase: "available" }));
    if (!autoDownload) {
      return {
        status: "available", version: update.version, notes: update.notes, url: update.url,
        message: `Доступна новая версия Umivo ${update.version}.`, dialogShown: false,
      };
    }

    try {
      const downloaded = await startDownload(update);
      return { ...downloaded, message: `Обновление Umivo ${update.version} загружено. Нажмите «Перезапустить и обновить».` };
    } catch (err) {
      const errMsg = String(err?.message || "Не удалось загрузить обновление в фоне.");
      emit(updateFields(update, { phase: "error", strategy: "retry", canAutoInstall: false, error: errMsg }));
      if (interactive && typeof showDialog === "function") {
        const answer = await showDialog({
          type: "warning", title: "Обновление Umivo",
          message: `Доступна версия Umivo ${update.version}, но фоновая загрузка не удалась`,
          detail: `${errMsg}\n\nМожно скачать установщик вручную в браузере.`,
          buttons: ["Скачать в браузере", "Позже"], defaultId: 0, cancelId: 1,
        });
        if (answer?.response === 0) {
          await openExternal(update.url);
          return { status: "download-opened", version: update.version, url: update.url, message: `Открыта загрузка Umivo ${update.version}.`, dialogShown: true };
        }
        return { status: "postponed", version: update.version, message: "Обновление отложено.", dialogShown: true };
      }
      return { status: "error", version: update.version, message: errMsg, dialogShown: false };
    }
  }

  function spawnAndQuit(cmd, args, opts, action) {
    const child = spawnFn(cmd, args, { detached: true, stdio: "ignore", ...opts });
    child?.on?.("error", () => {});
    child?.unref?.();
    quitApp();
    return { ok: true, action };
  }

  async function install() {
    if (state.phase === "installing") return { ok: true, action: "installing" };
    if (state.phase !== "downloaded") return { ok: false, error: "Обновление ещё не загружено." };

    const isCoreOverlay = state.strategy === "core-overlay" && typeof applyCoreOverlay === "function";
    const isNative = !isCoreOverlay && state.strategy === "native" && typeof autoUpdater?.quitAndInstall === "function";
    const file = state.downloadedFile;

    // Validate target artifacts BEFORE shutting down the local Python backend.
    if (isCoreOverlay) {
      if (!file || !fs.existsSync(path.join(file, "umivo", "__init__.py"))) {
        const error = "Файлы обновления ядра не найдены на диске.";
        emit({ phase: "error", error });
        return { ok: false, error };
      }
    } else if (!isNative && (!file || !fs.existsSync(file))) {
      const error = "Файл обновления не найден на диске.";
      emit({ phase: "error", error });
      return { ok: false, error };
    }

    const macAppBundle = (!isCoreOverlay && !isNative && state.strategy === "mac-zip" && platform === "darwin")
      ? resolveMacAppBundlePath(execPath) : "";
    const willMacSwap = Boolean(macAppBundle && isSwappableMacBundle(macAppBundle));
    const willWinSilent = !isCoreOverlay && !isNative && platform === "win32" && file.toLowerCase().endsWith(".exe");
    const willLinuxSwap = !isCoreOverlay && !isNative && platform === "linux" && Boolean(appImagePath)
      && isWritableDirectory(path.dirname(appImagePath));
    const willShutdownService = isCoreOverlay || isNative || willMacSwap || willWinSilent || willLinuxSwap;

    emit({ phase: "installing", error: "" });
    if (willShutdownService) {
      try { await beforeInstall(); } catch { /* proceed even if graceful service stop timed out */ }
    }

    try {
      if (isCoreOverlay) {
        const targetVersion = state.version;
        const applied = await applyCoreOverlay({ version: targetVersion, runtimeCompat: localCompat, dir: file });
        if (applied && applied.ok === false) {
          const error = applied.error || "Не удалось применить обновление ядра.";
          emit({ phase: "error", error });
          return { ok: false, error };
        }
        current = normalizeVersion(targetVersion) || current;
        emit({
          phase: "idle",
          currentVersion: current,
          version: "",
          notes: "",
          percent: 0,
          transferred: 0,
          total: 0,
          bytesPerSecond: 0,
          strategy: "none",
          url: "",
          downloadedFile: "",
          error: "",
          dismissed: false,
          canAutoInstall: false,
        });
        return { ok: true, action: "core-overlay-applied", version: current, stale: Boolean(applied?.stale) };
      }

      if (isNative) {
        autoUpdater.quitAndInstall(false, true);
        return { ok: true, action: "quit-and-install" };
      }

      if (willMacSwap) {
        return spawnAndQuit("/bin/sh", ["-c", MAC_SWAP_SCRIPT, "umivo-updater", String(process.pid), file, macAppBundle], {}, "mac-zip-swap");
      }
      if (willWinSilent) {
        return spawnAndQuit(file, ["/S", "--updated", "--force-run"], { windowsHide: true }, "win-nsis-silent");
      }
      if (willLinuxSwap) {
        fs.chmodSync(file, 0o755);
        return spawnAndQuit("/bin/sh", ["-c", LINUX_SWAP_SCRIPT, "umivo-updater", String(process.pid), file, appImagePath], {}, "linux-appimage-swap");
      }

      const openErr = await openPath(file);
      emit({ phase: "downloaded" });
      if (openErr) {
        await openExternal(state.url || `${safeOrigin}/`);
        return { ok: true, action: "opened-external" };
      }
      return { ok: true, action: "opened-installer", file };
    } catch (err) {
      const error = String(err?.message || "Не удалось запустить установку обновления.");
      emit({ phase: "error", error });
      return { ok: false, error };
    }
  }

  function skip(version = state.version) {
    const clean = normalizeVersion(version || "");
    if (clean) setSkippedVersion(clean);
    emit({ dismissed: true });
    return { ok: true, skipped: clean };
  }

  function dismiss() {
    emit({ dismissed: true });
    return { ok: true };
  }

  async function openDownloadPage() {
    const target = pickTrustedUrl(state.url, safeOrigin, `${safeOrigin}/`);
    await openExternal(target);
    return { ok: true, url: target };
  }

  function setCurrentVersion(ver) {
    const clean = normalizeVersion(ver || "");
    if (clean && clean !== current) {
      current = clean;
      emit({ currentVersion: current });
    }
  }

  return { check, install, skip, dismiss, openDownloadPage, getState, setCurrentVersion };
}

function startBackgroundChecks(checkFn, {
  initialDelayMs = AUTO_CHECK_INITIAL_DELAY_MS,
  intervalMs = AUTO_CHECK_INTERVAL_MS,
  isReady = () => true,
} = {}) {
  let intervalId = null, stopped = false;
  const runSilent = () => { if (!stopped && isReady()) Promise.resolve(checkFn({ interactive: false })).catch(() => {}); };
  const initialId = setTimeout(() => {
    if (stopped) return;
    runSilent();
    intervalId = setInterval(runSilent, intervalMs);
    intervalId.unref?.();
  }, initialDelayMs);
  initialId.unref?.();
  return function stop() {
    stopped = true;
    clearTimeout(initialId);
    if (intervalId) clearInterval(intervalId);
  };
}

module.exports = {
  DEFAULT_ORIGIN, AUTO_CHECK_INITIAL_DELAY_MS, AUTO_CHECK_INTERVAL_MS,
  normalizeOrigin, isTrustedDownloadUrl, formatReleaseNotes, normalizeVersion,
  feedManifestName, parseMeta, parseFeedManifest, resolveMacAppBundlePath,
  isSwappableMacBundle, canUseNativeUpdater, buildMacSwapScript,
  createUmivoUpdater, startBackgroundChecks,
};
