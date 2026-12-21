// Lightweight hot-core overlay manager for Umivo desktop.
// Allows ~1 MB updates of `src/umivo/**` (Python agent + Web UI) across macOS, Windows, and Linux
// without re-downloading Electron + Python runtime (~145 MB), with strict compatibility & rollback guards.
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");
const semver = require("semver");

const MAX_TAR_BYTES = 48 * 1024 * 1024; // 48 MiB uncompressed safety cap (~5.5 MiB expected)
const MAX_TAR_ENTRIES = 4096;
const COMPAT_RE = /^[a-f0-9]{12,64}$/;
const SAFE_CORE_FILE_RE = /^Umivo-Core-\d+\.\d+\.\d+\.tar\.gz$/;

const normalizeVersion = (raw) => (typeof raw === "string" ? semver.valid(raw.trim().replace(/^v/i, "")) || "" : "");

function readLocalUpdateMeta(resourcesDir, pkg = {}) {
  let parsed = null;
  if (resourcesDir) {
    try {
      const raw = JSON.parse(fs.readFileSync(path.join(resourcesDir, "update-meta.json"), "utf8"));
      if (raw && typeof raw === "object") parsed = raw;
    } catch { /* fall back to package.json */ }
  }
  const compatRaw = typeof parsed?.runtimeCompat === "string" ? parsed.runtimeCompat.trim().toLowerCase() : "";
  return {
    macSigned: typeof parsed?.macSigned === "boolean" ? parsed.macSigned : Boolean(pkg?.umivoMacSigned),
    winSigned: typeof parsed?.winSigned === "boolean" ? parsed.winSigned : false,
    runtimeCompat: COMPAT_RE.test(compatRaw) ? compatRaw : "",
  };
}

function parseCoreManifest(raw) {
  let data = raw;
  if (typeof raw === "string") {
    if (!raw.trim()) return null;
    try { data = JSON.parse(raw); } catch { return null; }
  }
  if (!data || typeof data !== "object") return null;
  const version = normalizeVersion(String(data.version || ""));
  const runtimeCompat = typeof data.runtimeCompat === "string" ? data.runtimeCompat.trim().toLowerCase() : "";
  const filename = typeof data.filename === "string" ? path.basename(data.filename.trim()) : "";
  const sha512 = typeof data.sha512 === "string" ? data.sha512.trim() : "";
  const size = Number.isFinite(Number(data.size)) && Number(data.size) > 0 ? Math.round(Number(data.size)) : 0;
  if (!version || !COMPAT_RE.test(runtimeCompat) || !SAFE_CORE_FILE_RE.test(filename) || !sha512) return null;
  return { version, runtimeCompat, filename, sha512, size };
}

function readTarString(buf, start, len) {
  const slice = buf.subarray(start, start + len);
  const nul = slice.indexOf(0);
  return slice.subarray(0, nul === -1 ? slice.length : nul).toString("utf8");
}

function readTarOctal(buf, start, len) {
  const txt = readTarString(buf, start, len).trim();
  if (!txt) return 0;
  const val = parseInt(txt, 8);
  if (!Number.isFinite(val) || val < 0) throw new Error("Некорректный заголовок архива обновления.");
  return val;
}

function parsePaxPath(payload) {
  let pos = 0;
  while (pos < payload.length) {
    const sp = payload.indexOf(0x20, pos);
    if (sp === -1) break;
    const recLen = parseInt(payload.subarray(pos, sp).toString("ascii"), 10);
    if (!Number.isFinite(recLen) || recLen <= 0 || pos + recLen > payload.length) break;
    const record = payload.subarray(sp + 1, pos + recLen).toString("utf8");
    if (record.startsWith("path=")) return record.slice(5).replace(/\n$/, "");
    pos += recLen;
  }
  return "";
}

function validateCoreTarPath(rawName) {
  if (!rawName || typeof rawName !== "string" || rawName.includes("\0") || rawName.includes("\\")) {
    throw new Error(`Недопустимый путь в архиве обновления: ${rawName}`);
  }
  const clean = rawName.replace(/^\.\//, "").replace(/\/+$/, "");
  if (!clean || clean.startsWith("/")) {
    throw new Error(`Абсолютный путь в архиве обновления: ${rawName}`);
  }
  const parts = clean.split("/");
  if (parts.some((seg) => !seg || seg === "." || seg === "..")) {
    throw new Error(`Небезопасный путь в архиве обновления: ${rawName}`);
  }
  if (parts[0] !== "umivo") {
    throw new Error(`Архив обновления содержит файлы вне umivo/: ${rawName}`);
  }
  return parts;
}

function extractTarGzSafe(tarGzPath, targetDir) {
  const compressed = fs.readFileSync(tarGzPath);
  const tar = zlib.gunzipSync(compressed, { maxOutputLength: MAX_TAR_BYTES });
  const rootAbs = path.resolve(targetDir);
  const rootPrefix = rootAbs.endsWith(path.sep) ? rootAbs : `${rootAbs}${path.sep}`;
  fs.mkdirSync(rootAbs, { recursive: true });

  let offset = 0;
  let entries = 0;
  let pendingPaxPath = "";
  let pendingGnuPath = "";

  while (offset + 512 <= tar.length) {
    const hdr = tar.subarray(offset, offset + 512);
    if (hdr.every((b) => b === 0)) break;
    offset += 512;

    const namePart = readTarString(hdr, 0, 100);
    const mode = readTarOctal(hdr, 100, 8);
    const size = readTarOctal(hdr, 124, 12);
    const typeFlag = String.fromCharCode(hdr[156] || 0x30);
    const prefix = readTarString(hdr, 345, 155);
    const dataEnd = offset + size;
    if (dataEnd > tar.length) throw new Error("Архив обновления повреждён (обрыв данных).");
    const payload = tar.subarray(offset, dataEnd);
    offset += Math.ceil(size / 512) * 512;

    if (typeFlag === "x") {
      pendingPaxPath = parsePaxPath(payload);
      continue;
    }
    if (typeFlag === "g") {
      continue;
    }
    if (typeFlag === "L") {
      pendingGnuPath = payload.toString("utf8").replace(/\0+$/, "");
      continue;
    }

    const rawName = pendingPaxPath || pendingGnuPath || (prefix ? `${prefix}/${namePart}` : namePart);
    pendingPaxPath = "";
    pendingGnuPath = "";

    if (++entries > MAX_TAR_ENTRIES) throw new Error("Слишком много файлов в архиве обновления.");
    const parts = validateCoreTarPath(rawName);
    const dest = path.resolve(rootAbs, ...parts);
    if (dest !== rootAbs && !dest.startsWith(rootPrefix)) {
      throw new Error(`Попытка записи за пределы каталога обновления: ${rawName}`);
    }

    if (typeFlag === "5" || rawName.endsWith("/")) {
      fs.mkdirSync(dest, { recursive: true });
    } else if (typeFlag === "0") {
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, payload);
      if (process.platform !== "win32") {
        fs.chmodSync(dest, (mode & 0o111) ? 0o755 : 0o644);
      }
    } else {
      throw new Error(`Неподдерживаемый тип записи в архиве обновления (${typeFlag}): ${rawName}`);
    }
  }

  const initPy = path.join(rootAbs, "umivo", "__init__.py");
  if (!fs.existsSync(initPy)) {
    throw new Error("Архив обновления не содержит umivo/__init__.py.");
  }
  return rootAbs;
}

function isDirInside(parentDir, candidate) {
  if (!parentDir || !candidate) return false;
  const parentAbs = path.resolve(parentDir);
  const childAbs = path.resolve(candidate);
  const prefix = parentAbs.endsWith(path.sep) ? parentAbs : `${parentAbs}${path.sep}`;
  return childAbs.startsWith(prefix);
}

function activePointerPath(coreDir) {
  return path.join(coreDir, "active.json");
}

function readActiveCoreOverlay(coreDir, { bundledVersion = "", runtimeCompat = "" } = {}) {
  const bundled = normalizeVersion(bundledVersion);
  const compat = typeof runtimeCompat === "string" ? runtimeCompat.trim().toLowerCase() : "";
  if (!coreDir || !bundled || !COMPAT_RE.test(compat)) return null;
  let parsed;
  try {
    parsed = JSON.parse(fs.readFileSync(activePointerPath(coreDir), "utf8"));
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object") return null;
  const version = normalizeVersion(String(parsed.version || ""));
  const storedCompat = typeof parsed.runtimeCompat === "string" ? parsed.runtimeCompat.trim().toLowerCase() : "";
  const dir = typeof parsed.dir === "string" ? path.resolve(parsed.dir) : "";
  if (!version || !semver.gt(version, bundled) || storedCompat !== compat) return null;
  if (!isDirInside(coreDir, dir)) return null;
  if (!fs.existsSync(path.join(dir, "umivo", "__init__.py"))) return null;
  return { version, runtimeCompat: storedCompat, dir };
}

function pruneStaleCoreOverlays(coreDir, keepDir = "") {
  if (!coreDir || !fs.existsSync(coreDir)) return;
  const keepAbs = keepDir ? path.resolve(keepDir) : "";
  try {
    for (const entry of fs.readdirSync(coreDir)) {
      if (entry === "active.json") continue;
      const full = path.resolve(coreDir, entry);
      if (keepAbs && full === keepAbs) continue;
      try { fs.rmSync(full, { recursive: true, force: true }); } catch { /* ignore */ }
    }
  } catch { /* ignore */ }
}

function activateCoreOverlay(coreDir, { version, runtimeCompat, dir, prune = true }) {
  const cleanVer = normalizeVersion(version);
  const compat = typeof runtimeCompat === "string" ? runtimeCompat.trim().toLowerCase() : "";
  const dirAbs = path.resolve(dir);
  if (!cleanVer || !COMPAT_RE.test(compat) || !isDirInside(coreDir, dirAbs)) {
    throw new Error("Некорректные параметры активации обновления ядра.");
  }
  if (!fs.existsSync(path.join(dirAbs, "umivo", "__init__.py"))) {
    throw new Error("Каталог обновления ядра повреждён.");
  }
  fs.mkdirSync(coreDir, { recursive: true });
  const ptr = activePointerPath(coreDir);
  const tmp = `${ptr}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify({
    version: cleanVer,
    runtimeCompat: compat,
    dir: dirAbs,
    activatedAt: new Date().toISOString(),
  }, null, 2) + "\n", "utf8");
  fs.renameSync(tmp, ptr);
  if (prune) pruneStaleCoreOverlays(coreDir, dirAbs);
  return { version: cleanVer, runtimeCompat: compat, dir: dirAbs };
}

function clearActiveCoreOverlay(coreDir) {
  if (!coreDir) return;
  try { fs.unlinkSync(activePointerPath(coreDir)); } catch { /* ignore */ }
}

module.exports = {
  COMPAT_RE,
  SAFE_CORE_FILE_RE,
  readLocalUpdateMeta,
  parseCoreManifest,
  extractTarGzSafe,
  readActiveCoreOverlay,
  activateCoreOverlay,
  clearActiveCoreOverlay,
  pruneStaleCoreOverlays,
};
