// Custom Windows Authenticode signing hook for electron-builder (`win.signtoolOptions.sign`).
// Runs `WIN_SIGN_COMMAND` directly via execFileSync (no shell interpolation of targetPath).
const { execFileSync } = require("node:child_process");

function splitCommand(raw) {
  return (String(raw || "").match(/"[^"]*"|'[^']*'|\S+/g) || [])
    .map((tok) => ((tok.startsWith('"') && tok.endsWith('"')) || (tok.startsWith("'") && tok.endsWith("'")) ? tok.slice(1, -1) : tok));
}

exports.default = async function signWindows(configuration) {
  const targetPath = configuration.path;
  if (!targetPath) return;
  const tokens = splitCommand(process.env.WIN_SIGN_COMMAND);
  if (!tokens.length) return void console.log(`[sign-win] Skipping signing for ${targetPath} (WIN_SIGN_COMMAND unset).`);
  const hasPlaceholder = tokens.some((t) => t.includes("{file}"));
  const [exe, ...rawArgs] = tokens.map((t) => t.replaceAll("{file}", targetPath));
  const args = hasPlaceholder ? rawArgs : [...rawArgs, targetPath];
  console.log(`[sign-win] Running custom signer on ${targetPath}`);
  execFileSync(exe, args, { stdio: "inherit" });
};
