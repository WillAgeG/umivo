// A last-mile write-ahead copy for renderer changes made while the local HTTP service is unavailable.
const fs = require("node:fs");
const path = require("node:path");
const allowed = (key) => key.startsWith("umivo.") || ["folded", "next", "noside"].includes(key);
const object = (value) => value && typeof value === "object" && !Array.isArray(value);
const sameValue = (a, b) => a === b || JSON.stringify(a) === JSON.stringify(b);

function read(file) {
  try { const data = JSON.parse(fs.readFileSync(file, "utf8")); return object(data) ? data : {}; } catch { return {}; }
}
function write(file, data) {
  const encoded = JSON.stringify(data);
  if (Buffer.byteLength(encoded) > 96_000_000) throw new Error("Draft recovery storage exceeds 96 MB");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file + ".tmp", encoded, { mode: 0o600 });
  fs.renameSync(file + ".tmp", file);
}
function save(file, changes) {
  if (!object(changes)) throw new Error("Invalid UI preference payload");
  const entries = Object.entries(changes);
  if (!entries.length) return;
  const data = read(file);
  for (const [key, value] of entries) {
    if (!allowed(key) || key.length > 200) throw new Error("Invalid UI preference key");
    data[key] = object(value) ? { ...(object(data[key]) ? data[key] : {}), ...value } : value;
  }
  write(file, data);
}
function ack(file, changes) {
  if (!object(changes)) return;
  const data = read(file);
  let changed = false;
  for (const [key, value] of Object.entries(changes)) {
    if (!Object.hasOwn(data, key)) continue;
    if (object(value) && object(data[key])) {
      for (const [part, entry] of Object.entries(value)) {
        if (Object.hasOwn(data[key], part) && sameValue(data[key][part], entry)) { delete data[key][part]; changed = true; }
      }
      if (!Object.keys(data[key]).length) { delete data[key]; changed = true; }
    } else if (sameValue(data[key], value)) { delete data[key]; changed = true; }
  }
  if (changed) write(file, data);
}
module.exports = { read, save, ack };
