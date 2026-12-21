// Build the self-contained CLI on each target OS/architecture without copying user settings or credentials.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { walkMachO } = require("./after-pack");

const root = path.resolve(__dirname, "..", "..");
const uv = process.platform === "win32" ? "uv.exe" : "uv";
const MAX_MACOS_MINOS = [14, 0]; // Match LSMinimumSystemVersion (macOS 14 Sonoma+, required by PyAV arm64 wheels)

const parseVer = (text) => { const m = String(text || "").trim().match(/^(\d+)\.(\d+)/); return m ? [+m[1], +m[2]] : null; };
const cmpVer = (a, b) => (a[0] !== b[0] ? a[0] - b[0] : a[1] - b[1]);
const fmtVer = (v) => `${v[0]}.${v[1]}`;

function readMachOMinOs(filePath, arch = process.arch === "arm64" ? "arm64" : "x86_64") {
  let out = "";
  try {
    out = execFileSync("otool", ["-arch", arch, "-l", filePath], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
  } catch {
    try { out = execFileSync("otool", ["-l", filePath], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }); }
    catch { return null; }
  }
  const lines = out.split(/\r?\n/);
  let maxFound = null;
  for (let i = 0; i < lines.length; i += 1) {
    const isBuild = lines[i].includes("LC_BUILD_VERSION");
    if (!isBuild && !lines[i].includes("LC_VERSION_MIN_MACOSX")) continue;
    const pat = isBuild ? /\bminos\s+(\d+\.\d+(?:\.\d+)?)/ : /\bversion\s+(\d+\.\d+(?:\.\d+)?)/;
    for (let j = i + 1; j < Math.min(i + 7, lines.length); j += 1) {
      const m = lines[j].match(pat);
      if (m) {
        const parsed = parseVer(m[1]);
        if (parsed && (!maxFound || cmpVer(parsed, maxFound) > 0)) maxFound = parsed;
        break;
      }
    }
  }
  return maxFound;
}

function isPortableMacPython(pythonBin) {
  if (!pythonBin || !fs.existsSync(pythonBin)) return false;
  let targets = [];
  try {
    const code = "import os,sys,sysconfig;p=[os.path.realpath(sys.executable)];l=sysconfig.get_config_var('LDLIBRARY') or '';"
      + "p+=[os.path.realpath(os.path.join(b,l)) for b in (sysconfig.get_config_var('LIBDIR'),sysconfig.get_config_var('PYTHONFRAMEWORKPREFIX')) if b and l and os.path.exists(os.path.join(b,l))];"
      + "print('\\n'.join(dict.fromkeys(x for x in p if x and os.path.exists(x))))";
    targets = execFileSync(pythonBin, ["-c", code], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })
      .trim().split(/\r?\n/).filter(Boolean);
  } catch { return false; }
  return targets.length > 0 && targets.every((t) => {
    const minos = readMachOMinOs(t);
    return !minos || cmpVer(minos, MAX_MACOS_MINOS) <= 0;
  });
}

function selectMacBundlePython() {
  const candidates = [];
  if (process.env.UMIVO_BUNDLE_PYTHON) candidates.push(process.env.UMIVO_BUNDLE_PYTHON);
  for (const ver of ["3.13", "3.12"]) {
    try {
      const found = execFileSync(uv, ["python", "find", "--managed-python", ver], {
        cwd: root, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"],
      }).trim();
      if (found) candidates.push(found);
    } catch { /* not installed yet */ }
  }
  for (const ver of ["3.13", "3.12", "3.11"]) {
    candidates.push(`/Library/Frameworks/Python.framework/Versions/${ver}/bin/python${ver}`);
  }
  for (const c of candidates) {
    if (isPortableMacPython(c)) {
      console.log(`[bundle-cli] Using portable macOS Python (minos <= ${fmtVer(MAX_MACOS_MINOS)}): ${c}`);
      return c;
    }
  }
  console.log("[bundle-cli] Installing portable uv-managed Python 3.13 (macOS 11.0+ compatible)...");
  execFileSync(uv, ["python", "install", "3.13"], { cwd: root, stdio: "inherit" });
  const installed = execFileSync(uv, ["python", "find", "--managed-python", "3.13"], { cwd: root, encoding: "utf8" }).trim();
  if (!isPortableMacPython(installed)) {
    throw new Error(`No macOS <= ${fmtVer(MAX_MACOS_MINOS)} compatible Python found (checked ${installed})`);
  }
  console.log(`[bundle-cli] Using portable uv-managed Python: ${installed}`);
  return installed;
}

function verifyMacBundleMinOs(bundleDir) {
  const binaries = walkMachO(bundleDir);
  if (!binaries.length) throw new Error(`No Mach-O binaries found in ${bundleDir}`);
  const bad = [];
  let highest = [0, 0];
  for (const full of binaries) {
    const minos = readMachOMinOs(full);
    if (!minos) continue;
    if (cmpVer(minos, highest) > 0) highest = minos;
    if (cmpVer(minos, MAX_MACOS_MINOS) > 0) bad.push(`${path.relative(bundleDir, full)} (minos ${fmtVer(minos)})`);
  }
  if (bad.length) {
    throw new Error(`Bundled macOS binaries require newer macOS than ${fmtVer(MAX_MACOS_MINOS)}:\n  - ${bad.join("\n  - ")}`);
  }
  console.log(`[bundle-cli] ✓ Verified macOS compatibility: ${binaries.length} Mach-O binaries checked, max minos = ${fmtVer(highest)} (limit <= ${fmtVer(MAX_MACOS_MINOS)})`);
}

const { FROZEN_MODULES } = require("./runtime-compat");
const env = { ...process.env };
const args = ["run"];
if (process.platform === "darwin") {
  args.push("--isolated", "--python", selectMacBundlePython());
  env.MACOSX_DEPLOYMENT_TARGET = fmtVer(MAX_MACOS_MINOS);
}
args.push(
  "--with", "pyinstaller", "pyinstaller", "--noconfirm", "--clean", "--onedir", "--name", "umivo",
  "--distpath", "desktop/runtime", "--workpath", "desktop/.pyinstaller", "--specpath", "desktop/.pyinstaller",
  "--collect-all", "umivo", "--collect-all", "anthropic", "--collect-all", "prompt_toolkit", "--collect-all", "rich",
  "--collect-all", "playwright", "--collect-all", "greenlet", "--collect-all", "av",
  ...FROZEN_MODULES.flatMap((name) => ["--hidden-import", name]),
  "--hidden-import", "umivo.terminal_child", "--hidden-import", "umivo.winpty",
  "--hidden-import", "umivo.acp_mcp", "--hidden-import", "umivo.sandbox._linux_exec",
  "--hidden-import", "umivo.umivo_cloud", "--hidden-import", "umivo.runtime.safety",
  "--hidden-import", "umivo.runtime.image_gen", "--hidden-import", "umivo.runtime.browser_tool",
  "--hidden-import", "umivo.runtime.web_search", "--hidden-import", "umivo.__main__", "desktop/bundle_entry.py",
);
const runtimeDir = path.join(root, "desktop", "runtime", "umivo");
fs.rmSync(runtimeDir, { recursive: true, force: true });
execFileSync(uv, args, { cwd: root, env, stdio: "inherit" });

// Strip Playwright's 140 MB bundled Node binary (macOS minos 13.5) and greenlet test binaries;
// Desktop runs Playwright's cli.js through Electron's built-in Node.js (UMIVO_ELECTRON_NODE_PATH + ELECTRON_RUN_AS_NODE=1).
let pwCliFound = false;
(function pruneBundledPlaywright(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "tests" && path.basename(dir) === "greenlet") {
        fs.rmSync(full, { recursive: true, force: true });
        continue;
      }
      pruneBundledPlaywright(full);
    } else if (
      (entry.name === "node" || entry.name === "node.exe")
      && path.basename(dir) === "driver"
      && path.basename(path.dirname(dir)) === "playwright"
    ) {
      fs.rmSync(full, { force: true });
      console.log(`[bundle-cli] Stripped redundant Playwright Node binary: ${path.relative(runtimeDir, full)}`);
    } else if (
      entry.name === "cli.js"
      && path.basename(dir) === "package"
      && path.basename(path.dirname(dir)) === "driver"
    ) {
      pwCliFound = true;
    }
  }
})(runtimeDir);
if (!pwCliFound) {
  throw new Error(`Missing Playwright driver cli.js in ${runtimeDir} — browser tool would not work in Desktop`);
}
console.log("[bundle-cli] ✓ Verified Playwright driver package bundled (Electron Node mode)");

if (process.platform === "darwin") verifyMacBundleMinOs(runtimeDir);

const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-bundle-"));
try {
  const binary = path.join(runtimeDir, process.platform === "win32" ? "umivo.exe" : "umivo");
  execFileSync(binary, ["--version"], { cwd: root, env: { ...env, UMIVO_HOME: tmpHome }, stdio: "inherit" });
} finally {
  fs.rmSync(tmpHome, { recursive: true, force: true });
}
