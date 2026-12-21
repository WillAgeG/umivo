// macOS Apple Notary Service (`xcrun notarytool`) hook for electron-builder `afterSign`.
// Supports App Store Connect API Key, Apple ID + app-specific password, or local Keychain profile.
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function resolveApiKeyFile(raw) {
  const val = String(raw || "").trim();
  if (!val || fs.existsSync(val)) return { keyPath: val, cleanup: () => {} };
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-asc-"));
  const tmpFile = path.join(tmpDir, "key.p8");
  const content = val.includes("BEGIN PRIVATE KEY") ? val : Buffer.from(val, "base64").toString("utf8");
  fs.writeFileSync(tmpFile, content, { mode: 0o600, flag: "wx" });
  return { keyPath: tmpFile, cleanup: () => { try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch { /* ignore */ } } };
}

exports.default = async function notarizeMac(context) {
  if (process.platform !== "darwin" || context.electronPlatformName !== "darwin") return;
  if (process.env.UMIVO_SKIP_NOTARIZE === "1") return void console.log("[notarize] Skipping notarization (UMIVO_SKIP_NOTARIZE=1).");
  if (!process.env.CSC_LINK && !process.env.CSC_NAME) {
    return void console.log("[notarize] Skipping notarization: no macOS Developer ID certificate configured (CSC_LINK / CSC_NAME).");
  }

  const env = process.env;
  const appPath = path.join(context.appOutDir, `${context.packager.appInfo.productFilename}.app`);
  let opts = null, cleanup = () => {};

  if (env.APPLE_API_KEY && env.APPLE_API_KEY_ID && env.APPLE_API_ISSUER) {
    const resolved = resolveApiKeyFile(env.APPLE_API_KEY);
    cleanup = resolved.cleanup;
    opts = { appleApiKey: resolved.keyPath, appleApiKeyId: env.APPLE_API_KEY_ID.trim(), appleApiIssuer: env.APPLE_API_ISSUER.trim() };
  } else if (env.APPLE_ID && env.APPLE_APP_SPECIFIC_PASSWORD && env.APPLE_TEAM_ID) {
    opts = { appleId: env.APPLE_ID.trim(), appleIdPassword: env.APPLE_APP_SPECIFIC_PASSWORD.trim(), teamId: env.APPLE_TEAM_ID.trim() };
  } else if (env.APPLE_KEYCHAIN_PROFILE) {
    opts = { keychainProfile: env.APPLE_KEYCHAIN_PROFILE.trim(), ...(env.APPLE_KEYCHAIN ? { keychain: env.APPLE_KEYCHAIN.trim() } : {}) };
  } else {
    return void console.log(
      "[notarize] Skipping notarization: set APPLE_API_KEY/APPLE_API_KEY_ID/APPLE_API_ISSUER, " +
      "APPLE_ID/APPLE_APP_SPECIFIC_PASSWORD/APPLE_TEAM_ID, or APPLE_KEYCHAIN_PROFILE.",
    );
  }

  const { notarize } = require("@electron/notarize");
  console.log(`[notarize] Submitting ${appPath} to Apple Notary Service...`);
  try {
    await notarize({ tool: "notarytool", appPath, ...opts });
    console.log(`[notarize] ✓ Notarized and stapled ${appPath}`);
  } finally {
    cleanup();
  }
};
