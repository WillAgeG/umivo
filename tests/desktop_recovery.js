"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const recovery = require("../desktop/recovery");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "umivo-recovery-test-"));
const file = path.join(root, "recovery.json");
try {
  recovery.save(file, { "umivo.drafts": { a: "first", b: "other" }, "umivo.sideWidth": "300" });
  recovery.save(file, { "umivo.drafts": { a: "latest" } });
  recovery.ack(file, { "umivo.drafts": { a: "first", b: "other" }, "umivo.sideWidth": "300" });
  assert.deepEqual(recovery.read(file), { "umivo.drafts": { a: "latest" } });
  recovery.ack(file, { "umivo.drafts": { a: "latest" } });
  assert.deepEqual(recovery.read(file), {});
  assert.throws(() => recovery.save(file, { credentials: "forbidden" }));
  if (process.platform !== "win32") assert.equal(fs.statSync(file).mode & 0o777, 0o600);
} finally { fs.rmSync(root, { recursive: true, force: true }); }
