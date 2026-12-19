const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { EventEmitter } = require("node:events");
const { install } = require("../app/services/provider_limits.cjs");

test("bridge stops retries before the original transport, including across restart", t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "limits-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  let calls = 0;
  function transport(provider) {
    const dir = path.join(root, "extensions", provider);
    fs.mkdirSync(dir, {recursive: true});
    const client = {request() { calls++; return new EventEmitter(); }};
    install(client, dir);
    return client;
  }
  const first = transport("amazon");
  const firstRequest = first.request();
  const duplicateRequest = first.request();
  const response = {statusCode: 429, headers: {"retry-after": "10700"}};
  firstRequest.emit("response", response);
  const markers = path.join(root, "extensions", "amazon");
  const saved = fs.readdirSync(markers);
  const clock = Date.now;
  t.mock.method(Date, "now", () => clock() + 120000);
  duplicateRequest.emit("response", response);
  assert.deepEqual(fs.readdirSync(markers), saved);
  assert.throws(() => first.request(), /suspended/);
  assert.throws(() => transport("amazon").request(), /suspended/);
  assert.equal(calls, 2);
  transport("tidal-web").request();
  assert.equal(calls, 3);
});

test("preload in a bridge child persists a 503 date before its callback retries", t => {
  const {spawnSync} = require("node:child_process");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-"));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  fs.writeFileSync(path.join(dir, "mock.cjs"), `
    const {EventEmitter} = require("node:events");
    require("node:https").request = () => new EventEmitter();
  `);
  fs.writeFileSync(path.join(dir, "_bridge.js"), `
    const https = require("node:https");
    const client = https.request();
    client.on("response", () => require("node:assert").throws(() => https.request(), /suspended/));
    client.emit("response", {statusCode:503, headers:{"retry-after":new Date(Date.now()+10700000).toUTCString()}});
  `);
  const result = spawnSync(process.execPath, ["--require", "./mock.cjs",
    "--require", require.resolve("../app/services/provider_limits.cjs"), "_bridge.js"], {cwd:dir});
  assert.equal(result.status, 0, String(result.stderr));
  assert.ok(fs.readdirSync(dir).some(name => name.startsWith(".proxi-until-")));
});

test("failed persistence leaves the native response callback and local cooldown intact", t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "limits-write-"));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  const transport = {request: () => new EventEmitter()};
  install(transport, dir);
  const request = transport.request();
  let received = false;
  request.on("response", () => { received = true; });
  const original = fs.writeFileSync;
  fs.writeFileSync = () => { throw Object.assign(new Error("fixture"), {code: "EACCES"}); };
  try {
    request.emit("response", {statusCode: 429, headers: {"retry-after": "10700"}});
  } finally {
    fs.writeFileSync = original;
  }
  assert.ok(received);
  assert.throws(() => transport.request(), /suspended/);
});
