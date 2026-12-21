#!/usr/bin/env node
// Build platform-independent `Umivo-Core-<ver>.tar.gz` (~1 MB) + `latest-core.json` into `umivo/desktop/dist/`.
// Pure Node (deterministic USTAR tar + gzip) so macOS, Windows, and Linux produce identical archives without AppleDouble xattrs.
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");
const { computeRuntimeCompat } = require("./runtime-compat");
const { extractTarGzSafe, parseCoreManifest } = require("../core-overlay");

const umivoRoot = path.resolve(__dirname, "..", "..");
const desktopDir = path.join(umivoRoot, "desktop");
const srcPkgDir = path.join(umivoRoot, "src", "umivo");

function writeOctal(buf, offset, length, value) {
  const s = value.toString(8).padStart(length - 1, "0");
  if (s.length > length - 1) throw new Error(`Octal overflow for tar header field (${value})`);
  buf.write(s, offset, "ascii");
  buf[offset + length - 1] = 0;
}

function makeTarHeader(relPosixPath, size, mode, typeFlag = "0") {
  const hdr = Buffer.alloc(512, 0);
  let name = relPosixPath;
  let prefix = "";
  if (Buffer.byteLength(name, "utf8") > 100) {
    const idx = name.lastIndexOf("/");
    if (idx <= 0 || idx > 155 || Buffer.byteLength(name.slice(idx + 1), "utf8") > 100) {
      throw new Error(`Tar path too long for USTAR: ${relPosixPath}`);
    }
    prefix = name.slice(0, idx);
    name = name.slice(idx + 1);
  }
  hdr.write(name, 0, 100, "utf8");
  writeOctal(hdr, 100, 8, mode);
  writeOctal(hdr, 108, 8, 0); // uid
  writeOctal(hdr, 116, 8, 0); // gid
  writeOctal(hdr, 124, 12, size);
  writeOctal(hdr, 136, 12, 0); // deterministic mtime=0
  hdr.fill(0x20, 148, 156); // checksum placeholder spaces
  hdr[156] = typeFlag.charCodeAt(0);
  hdr.write("ustar\0", 257, 6, "ascii");
  hdr.write("00", 263, 2, "ascii");
  if (prefix) hdr.write(prefix, 345, 155, "utf8");

  let sum = 0;
  for (let i = 0; i < 512; i += 1) sum += hdr[i];
  const chk = sum.toString(8).padStart(6, "0");
  hdr.write(chk, 148, 6, "ascii");
  hdr[154] = 0;
  hdr[155] = 0x20;
  return hdr;
}

function collectSourceFiles(dir, relBase = "umivo", out = []) {
  const entries = fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name));
  for (const entry of entries) {
    const name = entry.name;
    if (name === "__pycache__" || name === ".DS_Store" || name.endsWith(".pyc") || name.endsWith(".pyo")) continue;
    const abs = path.join(dir, name);
    const rel = `${relBase}/${name}`;
    if (entry.isDirectory()) {
      collectSourceFiles(abs, rel, out);
    } else if (entry.isFile()) {
      const st = fs.statSync(abs);
      const isExec = name.endsWith(".sh") || Boolean(st.mode & 0o111);
      out.push({ abs, rel, mode: isExec ? 0o755 : 0o644 });
    }
  }
  return out;
}

function buildCoreBundle(outDir = path.join(desktopDir, "dist")) {
  const pkg = JSON.parse(fs.readFileSync(path.join(desktopDir, "package.json"), "utf8"));
  const version = String(pkg.version || "").trim();
  if (!/^\d+\.\d+\.\d+$/.test(version)) throw new Error(`Invalid package.json version: ${version}`);

  const initPy = fs.readFileSync(path.join(srcPkgDir, "__init__.py"), "utf8");
  const verMatch = initPy.match(/__version__\s*=\s*["']([^"']+)["']/);
  if (!verMatch || verMatch[1] !== version) {
    throw new Error(`Version mismatch: desktop/package.json=${version}, src/umivo/__init__.py=${verMatch?.[1]}`);
  }

  const runtimeCompat = computeRuntimeCompat(umivoRoot);
  const files = collectSourceFiles(srcPkgDir);
  if (!files.length) throw new Error(`No source files found in ${srcPkgDir}`);

  const chunks = [];
  for (const item of files) {
    const data = fs.readFileSync(item.abs);
    chunks.push(makeTarHeader(item.rel, data.length, item.mode, "0"));
    chunks.push(data);
    const pad = (512 - (data.length % 512)) % 512;
    if (pad) chunks.push(Buffer.alloc(pad, 0));
  }
  chunks.push(Buffer.alloc(1024, 0)); // EOF two zero blocks

  const tarBuf = Buffer.concat(chunks);
  const gzBuf = zlib.gzipSync(tarBuf, { level: 9 });
  const sha512 = crypto.createHash("sha512").update(gzBuf).digest("base64");

  fs.mkdirSync(outDir, { recursive: true });
  const filename = `Umivo-Core-${version}.tar.gz`;
  const archivePath = path.join(outDir, filename);
  fs.writeFileSync(archivePath, gzBuf);

  const manifest = {
    version,
    runtimeCompat,
    filename,
    sha512,
    size: gzBuf.length,
    releaseDate: new Date().toISOString(),
  };
  const manifestPath = path.join(outDir, "latest-core.json");
  fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + "\n", "utf8");

  // Round-trip verification with the exact extractor shipped in Electron
  if (!parseCoreManifest(manifest)) throw new Error("Generated latest-core.json failed manifest validation");
  const verifyDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-core-verify-"));
  try {
    extractTarGzSafe(archivePath, verifyDir);
    const extractedInit = fs.readFileSync(path.join(verifyDir, "umivo", "__init__.py"), "utf8");
    if (!extractedInit.includes(version)) throw new Error("Extracted core archive version mismatch");
  } finally {
    fs.rmSync(verifyDir, { recursive: true, force: true });
  }

  console.log(
    `[core-bundle] ✓ Built ${filename} (${(gzBuf.length / 1024).toFixed(1)} KiB, ${files.length} files, runtimeCompat=${runtimeCompat})`,
  );
  return { archivePath, manifestPath, manifest };
}

if (require.main === module) {
  buildCoreBundle();
}

module.exports = { buildCoreBundle };
