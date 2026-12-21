// Cross-build a self-contained Windows x64 CLI bundle (no Wine/Rosetta required on macOS!):
// official Python 3.13 embeddable x64 + prebuilt win_amd64 binary wheels + umivo source + umivo.cmd.
const { execFileSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const PYTHON_VERSION = "3.13.3";
const PYTHON_ZIP_NAME = `python-${PYTHON_VERSION}-embed-amd64.zip`;
const PYTHON_ZIP_SHA256 = "59ff76e16e6597de47474fb22be69e7191a89116910d728ab735079b078e52db";
const PYTHON_URL = `https://www.python.org/ftp/python/${PYTHON_VERSION}/${PYTHON_ZIP_NAME}`;

const root = path.resolve(__dirname, "..", "..");
const desktopDir = path.join(root, "desktop");
const cacheDir = path.join(desktopDir, ".cache");
const cacheZip = path.join(cacheDir, PYTHON_ZIP_NAME);
const runtimeDir = path.join(desktopDir, "runtime", "umivo");
const siteDir = path.join(runtimeDir, "site-packages");
const DOS_BUF = Buffer.allocUnsafe(64);
const PE_BUF = Buffer.allocUnsafe(6);

const sha256File = (filePath) => crypto.createHash("sha256").update(fs.readFileSync(filePath)).digest("hex");

function readProjectDeps(pyprojectPath) {
  const m = fs.readFileSync(pyprojectPath, "utf8").match(/^\s*dependencies\s*=\s*\[([\s\S]*?)\]/m);
  const deps = m ? [...m[1].matchAll(/"([^"]+)"|'([^']+)'/g)].map((x) => x[1] || x[2]).filter(Boolean) : [];
  if (!deps.length) throw new Error(`No [project].dependencies found in ${pyprojectPath}`);
  return deps;
}

function readPeMachine(filePath) {
  let fd;
  try {
    fd = fs.openSync(filePath, "r");
    if (fs.readSync(fd, DOS_BUF, 0, 64, 0) < 64 || DOS_BUF[0] !== 0x4d || DOS_BUF[1] !== 0x5a) return null;
    const peOff = DOS_BUF.readUInt32LE(0x3c);
    if (fs.readSync(fd, PE_BUF, 0, 6, peOff) < 6 || PE_BUF.toString("ascii", 0, 4) !== "PE\0\0") return null;
    return PE_BUF.readUInt16LE(4); // 0x8664 = AMD64
  } finally {
    if (fd !== undefined) try { fs.closeSync(fd); } catch { /* ignore */ }
  }
}

function ensureEmbeddableZip() {
  fs.mkdirSync(cacheDir, { recursive: true });
  if (fs.existsSync(cacheZip) && sha256File(cacheZip) === PYTHON_ZIP_SHA256) {
    return void console.log(`[bundle-cli-win] Using verified cached ${cacheZip}`);
  }
  const partZip = `${cacheZip}.part`;
  console.log(`[bundle-cli-win] Downloading ${PYTHON_URL}...`);
  try {
    execFileSync("curl", ["-fsSL", "--retry", "3", "-o", partZip, PYTHON_URL], { stdio: "inherit" });
    const actual = sha256File(partZip);
    if (actual !== PYTHON_ZIP_SHA256) throw new Error(`SHA-256 mismatch for ${PYTHON_ZIP_NAME}: got ${actual}`);
    fs.renameSync(partZip, cacheZip);
  } catch (err) {
    try { fs.unlinkSync(partZip); } catch { /* ignore */ }
    throw err;
  }
}

function main() {
  ensureEmbeddableZip();
  fs.rmSync(runtimeDir, { recursive: true, force: true });
  fs.mkdirSync(runtimeDir, { recursive: true });
  console.log(`[bundle-cli-win] Extracting Windows Embeddable Python ${PYTHON_VERSION} x64...`);
  execFileSync("unzip", ["-q", "-o", cacheZip, "-d", runtimeDir], { stdio: "inherit" });

  const entries = fs.readdirSync(runtimeDir);
  const pthName = entries.find((f) => /^python\d+\._pth$/i.test(f));
  const zipName = entries.find((f) => /^python\d+\.zip$/i.test(f));
  if (!pthName || !zipName) throw new Error("Missing python*._pth or python*.zip in embeddable zip");
  fs.writeFileSync(path.join(runtimeDir, pthName), `${zipName}\r\n.\r\nsite-packages\r\nimport site\r\n`, "utf8");

  const deps = readProjectDeps(path.join(root, "pyproject.toml"));
  fs.mkdirSync(siteDir, { recursive: true });
  console.log(`[bundle-cli-win] Installing Windows x64 wheels (${deps.join(", ")}) via uv pip...`);
  execFileSync("uv", [
    "pip", "install", "--python-platform", "x86_64-pc-windows-msvc", "--python-version", "3.13",
    "--only-binary", ":all:", "--no-compile", "--target", siteDir, ...deps,
  ], { cwd: root, stdio: "inherit" });

  // Strip Playwright's bundled node.exe (~80 MB) and greenlet tests; Desktop uses Electron's built-in Node via UMIVO_ELECTRON_NODE_PATH.
  const winPwNode = path.join(siteDir, "playwright", "driver", "node.exe");
  if (fs.existsSync(winPwNode)) {
    fs.rmSync(winPwNode, { force: true });
    console.log("[bundle-cli-win] Stripped redundant playwright/driver/node.exe");
  }
  const winGreenletTests = path.join(siteDir, "greenlet", "tests");
  if (fs.existsSync(winGreenletTests)) {
    fs.rmSync(winGreenletTests, { recursive: true, force: true });
  }
  const winPwCli = path.join(siteDir, "playwright", "driver", "package", "cli.js");
  if (!fs.existsSync(winPwCli)) {
    throw new Error(`Missing Playwright driver cli.js in ${siteDir} — browser tool would not work on Windows`);
  }
  console.log("[bundle-cli-win] ✓ Verified Playwright driver package bundled (Electron Node mode)");

  fs.cpSync(path.join(root, "src", "umivo"), path.join(siteDir, "umivo"), {
    recursive: true,
    filter: (p) => { const b = path.basename(p); return b !== "__pycache__" && !b.endsWith(".pyc") && b !== ".DS_Store"; },
  });
  fs.copyFileSync(path.join(desktopDir, "bundle_entry.py"), path.join(runtimeDir, "bundle_entry.py"));
  fs.writeFileSync(
    path.join(runtimeDir, "sitecustomize.py"),
    [
      '"""Activate UMIVO_CORE_OVERLAY in child `python.exe -m umivo...` processes on Windows."""',
      "import importlib.machinery",
      "import os",
      "import sys",
      "",
      "def _activate():",
      '    overlay = os.environ.get("UMIVO_CORE_OVERLAY", "").strip()',
      "    if not overlay:",
      "        return",
      "    overlay = os.path.abspath(overlay)",
      '    if not os.path.isfile(os.path.join(overlay, "umivo", "__init__.py")):',
      "        return",
      '    if any(getattr(f, "_umivo_core_overlay", None) == overlay for f in sys.meta_path):',
      "        return",
      "    if overlay not in sys.path:",
      "        sys.path.insert(0, overlay)",
      "    class _UmivoOverlayFinder:",
      "        _umivo_core_overlay = overlay",
      "        @staticmethod",
      "        def find_spec(fullname, path=None, target=None):",
      '            if fullname != "umivo" and not fullname.startswith("umivo."):',
      "                return None",
      "            return importlib.machinery.PathFinder.find_spec(",
      "                fullname, [overlay] if path is None else path, target",
      "            )",
      "    sys.meta_path.insert(0, _UmivoOverlayFinder())",
      "",
      "_activate()",
      "",
    ].join("\r\n"),
    "utf8",
  );
  fs.writeFileSync(
    path.join(runtimeDir, "umivo.cmd"),
    '@echo off\r\nsetlocal\r\nset PYTHONNOUSERSITE=1\r\n"%~dp0python.exe" -s "%~dp0bundle_entry.py" %*\r\n',
    "utf8",
  );

  const machine = readPeMachine(path.join(runtimeDir, "python.exe"));
  if (machine !== 0x8664) throw new Error(`Expected PE x86-64 (0x8664) for python.exe, got ${machine}`);

  const pyds = [], badSo = [];
  (function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(p);
      else if (entry.name.endsWith(".pyd")) pyds.push(p);
      else if (entry.name.endsWith(".so") || entry.name.endsWith(".dylib")) badSo.push(p);
    }
  })(siteDir);
  if (badSo.length) throw new Error(`Non-Windows native binaries found in site-packages: ${badSo.join(", ")}`);
  for (const pyd of pyds) {
    if (readPeMachine(pyd) !== 0x8664) throw new Error(`Expected PE x86-64 .pyd binary: ${pyd}`);
  }
  console.log(`[bundle-cli-win] ✓ Verified Windows x64 runtime (${pyds.length} x64 .pyd binaries, 0 non-Windows .so)`);
}

main();
