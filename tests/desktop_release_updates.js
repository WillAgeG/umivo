"use strict";

// Check that the release builder and the installed updater agree on a real core archive.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const pkg = require("../desktop/package.json");
const lock = require("../desktop/package-lock.json");
const { buildCoreBundle } = require("../desktop/scripts/build-core-bundle");
const { computeRuntimeCompat, FROZEN_MODULES } = require("../desktop/scripts/runtime-compat");
const overlay = require("../desktop/core-overlay");

const root = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-release-"));
try {
  assert.equal(lock.version, pkg.version);
  assert.equal(lock.packages[""].version, pkg.version);
  const { archivePath, manifestPath } = buildCoreBundle(root);
  const manifest = overlay.parseCoreManifest(JSON.parse(fs.readFileSync(manifestPath, "utf8")));
  assert.equal(manifest.version, pkg.version);
  assert.equal(manifest.runtimeCompat, computeRuntimeCompat());
  assert.ok(FROZEN_MODULES.includes("html.parser"), "WebFetch needs html.parser in frozen builds");
  assert.notEqual(manifest.runtimeCompat, "c4e0db9c5a5929f9", "0.3.20 lacks html.parser and needs the full installer");
  assert.equal(manifest.filename, path.basename(archivePath));
  const content = fs.readFileSync(archivePath);
  assert.equal(manifest.size, content.length);
  assert.equal(manifest.sha512, crypto.createHash("sha512").update(content).digest("base64"));
  const dir = path.join(root, pkg.version);
  overlay.extractTarGzSafe(archivePath, dir);
  for (const file of ["runtime/agent.py", "runtime/providers.py", "web/app.js"]) {
    assert.deepEqual(fs.readFileSync(path.join(dir, "umivo", file)),
      fs.readFileSync(path.join(__dirname, "../src/umivo", file)));
  }
  overlay.activateCoreOverlay(root, { ...manifest, dir });
  const previous = { bundledVersion: "0.0.1", runtimeCompat: manifest.runtimeCompat };
  assert.equal(overlay.readActiveCoreOverlay(root, previous).version, pkg.version);
  assert.equal(overlay.readActiveCoreOverlay(root, { ...previous, bundledVersion: pkg.version }), null);
  assert.equal(overlay.readActiveCoreOverlay(root, { ...previous, runtimeCompat: "0000000000000000" }), null);
  overlay.clearActiveCoreOverlay(root);
  assert.equal(overlay.readActiveCoreOverlay(root, previous), null);
} finally {
  fs.rmSync(root, { recursive: true, force: true });
}
