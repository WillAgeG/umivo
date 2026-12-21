// Pack-time hook for Umivo desktop:
//   1. Stamps `resources/update-meta.json` with Developer-ID / Authenticode signing status.
//   2. Signed macOS: signs nested PyInstaller Mach-O binaries inside Contents/Resources/umivo/.
//   3. Unsigned macOS: seals the .app with a clean ad-hoc signature for Apple Silicon AMFI/Gatekeeper.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { computeRuntimeCompat } = require("./runtime-compat");

const MACH_O_MAGICS = new Set([0xfeedface, 0xcefaedfe, 0xfeedfacf, 0xcffaedfe, 0xcafebabe, 0xbebafeca]);
const MAGIC_BUF = Buffer.allocUnsafe(4);

function isMachO(filePath) {
  let fd;
  try {
    fd = fs.openSync(filePath, "r");
    return fs.readSync(fd, MAGIC_BUF, 0, 4, 0) === 4 && MACH_O_MAGICS.has(MAGIC_BUF.readUInt32BE(0));
  } catch {
    return false;
  } finally {
    if (fd !== undefined) try { fs.closeSync(fd); } catch { /* ignore */ }
  }
}

function walkMachO(rootDir, out = []) {
  if (!fs.existsSync(rootDir)) return out;
  for (const entry of fs.readdirSync(rootDir, { withFileTypes: true })) {
    if (entry.isSymbolicLink()) continue;
    const full = path.join(rootDir, entry.name);
    if (entry.isDirectory()) walkMachO(full, out);
    else if (entry.isFile() && isMachO(full)) out.push(full);
  }
  return out;
}

async function resolveMacSigningTarget(context) {
  let keychainFile = "";
  try { keychainFile = (await context.packager?.codeSigningInfo?.value)?.keychainFile || ""; } catch { /* ignore */ }
  let identity = (process.env.CSC_NAME || "").trim();
  if (!identity) {
    try {
      const args = ["find-identity", "-v", "-p", "codesigning", ...(keychainFile ? [keychainFile] : [])];
      const out = execFileSync("security", args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
      identity = out.match(/^\s*\d+\)\s+([0-9A-F]{40})\s+"Developer ID Application:/m)?.[1] || "";
    } catch { /* fall through */ }
  }
  return { identity, keychainFile };
}

async function afterPack(context) {
  const platform = context.electronPlatformName;
  const isMac = platform === "darwin" || platform === "mas";
  const macSigned = isMac && Boolean(process.env.CSC_LINK || process.env.CSC_NAME);
  const winSigned = platform === "win32" && Boolean(
    process.env.WIN_CSC_LINK || process.env.CSC_LINK ||
    process.env.AZURE_TRUSTED_SIGNING_ENDPOINT || process.env.WIN_SIGN_COMMAND,
  );
  const appName = `${context.packager.appInfo.productFilename}.app`;
  const resourcesDir = isMac
    ? path.join(context.appOutDir, appName, "Contents", "Resources")
    : path.join(context.appOutDir, "resources");

  try {
    const runtimeCompat = computeRuntimeCompat(path.resolve(__dirname, "..", ".."));
    fs.mkdirSync(resourcesDir, { recursive: true });
    fs.writeFileSync(path.join(resourcesDir, "update-meta.json"), JSON.stringify({
      macSigned, winSigned, runtimeCompat, version: context.packager.appInfo.version, platform, builtAt: new Date().toISOString(),
    }, null, 2) + "\n", "utf8");
  } catch (err) {
    console.warn(`[afterPack] Could not write update-meta.json: ${err.message}`);
  }

  if (process.platform !== "darwin" || !isMac) return;
  const appBundle = path.join(context.appOutDir, appName);
  if (!fs.existsSync(appBundle)) return;

  if (macSigned) {
    const umivoRes = path.join(resourcesDir, "umivo");
    if (!fs.existsSync(umivoRes)) return;
    const { identity, keychainFile } = await resolveMacSigningTarget(context);
    if (!identity) {
      throw new Error("[afterPack] macOS signing enabled (CSC_LINK/CSC_NAME), but no Developer ID Application identity was found.");
    }
    const entitlements = path.join(__dirname, "..", "build", "entitlements.mac.plist");
    const binaries = walkMachO(umivoRes);
    console.log(`[afterPack] Signing ${binaries.length} nested Mach-O binaries in Resources/umivo with Developer ID...`);
    for (const binPath of binaries) {
      const args = ["--force", "--timestamp", "--options", "runtime", "--entitlements", entitlements,
        ...(keychainFile ? ["--keychain", keychainFile] : []), "--sign", identity, binPath];
      execFileSync("codesign", args, { stdio: "inherit" });
    }
    return;
  }

  console.log(`[afterPack] Ad-hoc signing macOS bundle: ${appBundle}`);
  execFileSync("xattr", ["-cr", appBundle], { stdio: "inherit" });
  execFileSync("codesign", ["--force", "--deep", "--sign", "-", "--identifier", "pro.umivo.desktop", appBundle], { stdio: "inherit" });
  execFileSync("codesign", ["--verify", "--deep", "--strict", appBundle], { stdio: "inherit" });
}

exports.default = afterPack;
exports.isMachO = isMachO;
exports.walkMachO = walkMachO;
