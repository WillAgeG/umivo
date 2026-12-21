// Deterministic platform-independent fingerprint of Electron shell + Python runtime dependencies.
// Stays identical across releases that only modify `src/umivo/**` (enabling ~1 MB core overlay updates),
// and automatically changes whenever dependencies, Electron version, or desktop shell JS files change.
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

// Core overlays share the frozen interpreter. Include any new standard library
// requirements here so older shells fall back to a complete installer.
const FROZEN_MODULES = Object.freeze(["html.parser"]);

const SHELL_FILES = [
  "desktop/bundle_entry.py",
  "desktop/core-overlay.js",
  "desktop/main.js",
  "desktop/notice-preload.js",
  "desktop/notice-sound.js",
  "desktop/notice.html",
  "desktop/notice.js",
  "desktop/preload.js",
  "desktop/recovery.js",
  "desktop/updates.js",
];

function readProjectDeps(pyprojectPath) {
  const raw = fs.readFileSync(pyprojectPath, "utf8").replace(/\r\n/g, "\n");
  const m = raw.match(/^\s*dependencies\s*=\s*\[([\s\S]*?)\]/m);
  const deps = m ? [...m[1].matchAll(/"([^"]+)"|'([^']+)'/g)].map((x) => (x[1] || x[2]).trim()).filter(Boolean) : [];
  if (!deps.length) throw new Error(`No [project].dependencies found in ${pyprojectPath}`);
  return deps.sort();
}

function computeRuntimeCompat(umivoRoot = path.resolve(__dirname, "..", "..")) {
  const hash = crypto.createHash("sha256");
  hash.update("umivo-runtime-compat-v1\n");

  hash.update("frozen-modules:" + FROZEN_MODULES.join(",") + "\n");
  const deps = readProjectDeps(path.join(umivoRoot, "pyproject.toml"));
  hash.update("python-deps:\n" + deps.join("\n") + "\n");

  const pkg = JSON.parse(fs.readFileSync(path.join(umivoRoot, "desktop", "package.json"), "utf8"));
  const pkgDeps = Object.entries(pkg.dependencies || {}).sort(([a], [b]) => a.localeCompare(b));
  const buildFiles = [...(pkg.build?.files || [])].sort();
  hash.update("desktop-pkg:\n" + JSON.stringify({
    electron: pkg.devDependencies?.electron || "",
    dependencies: pkgDeps,
    buildFiles,
  }) + "\n");

  for (const rel of SHELL_FILES) {
    const abs = path.join(umivoRoot, rel);
    if (!fs.existsSync(abs)) throw new Error(`Missing desktop shell file for runtimeCompat: ${rel}`);
    const content = fs.readFileSync(abs, "utf8").replace(/\r\n/g, "\n");
    hash.update(`file:${rel}\n`);
    hash.update(content);
    hash.update("\n");
  }

  return hash.digest("hex").slice(0, 16);
}

module.exports = { FROZEN_MODULES, SHELL_FILES, computeRuntimeCompat };
