#!/usr/bin/env node
// npm entry point: runs the Python server that ships in this package.
// Cloud Desk itself is Python standard library only; this file just finds python3.
"use strict";
const { spawnSync } = require("child_process");
const os = require("os");
const path = require("path");

const server = path.join(__dirname, "..", "server.py");
const env = Object.assign({}, process.env);
// npx installs into a cache folder that changes between versions, so keep
// to-dos and config.json in the home folder instead of next to server.py.
if (!env.CLOUD_DESK_DATA) env.CLOUD_DESK_DATA = path.join(os.homedir(), ".cloud-desk");

const candidates = process.platform === "win32" ? ["py", "python", "python3"] : ["python3", "python"];
for (const py of candidates) {
  const args = py === "py" ? ["-3", server] : [server];
  const r = spawnSync(py, args.concat(process.argv.slice(2)), { stdio: "inherit", env });
  if (r.error && r.error.code === "ENOENT") continue;
  process.exit(r.status === null ? 1 : r.status);
}
console.error("cloud-desk needs Python 3.9 or newer (python3 was not found on your PATH).");
process.exit(1);
