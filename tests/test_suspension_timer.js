const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("suspensions resync once on return and ignore stale replies and local clock changes", async () => {
  let monotonic = 100;
  let wall = 100000;
  let nextTimer = 0;
  const timers = new Map();
  const handlers = {};
  const requests = [];
  const pausedJobs = new Map();
  const document = { hidden: false, addEventListener(name, cb) { handlers[name] = cb; }, querySelector() { return null; } };
  const ctx = vm.createContext({
    AbortController, document, window: { addEventListener(name, cb) { handlers[name] = cb; } },
    performance: { now: () => monotonic }, Date: { now: () => wall },
    setTimeout(cb, delay) { timers.set(++nextTimer, { cb, delay }); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
    pausedJobs, activeCircuitWaits: new Map(), menuSuspensions: new Map(), activeJobs: new Set(), jobActions: new Map(),
    confirmDialog: { open: false }, providerNames: {}, formatSeconds: String,
    suspensionTimer: null, suspensionResumeTimer: null, suspensionLastResume: -Infinity,
    suspensionGeneration: 0,
    request(url, options) { return new Promise(resolve => requests.push({ url, options, resolve })); },
  });
  const source = fs.readFileSync("app/static/app.js", "utf8");
  vm.runInContext(source.slice(source.indexOf("function withLocalDeadlines("), source.indexOf("function openFormatPickerOverlay(")), ctx);
  const pause = { sources: [{ provider: "qobuz", until: 400 }], server_time: 100, can_retry: false };
  pausedJobs.set("job", ctx.withLocalDeadlines(pause));
  monotonic += 180000;
  wall += 3600000;
  assert.equal(ctx.suspensionRemaining(pausedJobs.get("job"), 400), 120000);

  const obsolete = ctx.refreshPausedJob("job");
  document.hidden = true;
  handlers.visibilitychange();
  assert.equal(requests[0].options.signal.aborted, true);
  wall += 8 * 60000; // performance.now may stall during sleep.
  document.hidden = false;
  for (const event of ["visibilitychange", "pageshow", "focus", "online"]) handlers[event]();
  const foreground = [...timers.entries()].filter(([, timer]) => timer.delay === 80);
  assert.equal(foreground.length, 1);
  timers.delete(foreground[0][0]);
  foreground[0][1].cb();
  assert.equal(requests.length, 2);
  assert.equal(pausedJobs.get("job").can_retry, false);
  requests[1].resolve({ ...pause, server_time: 580, sources: [{ provider: "qobuz", until: 640 }] });
  await new Promise(setImmediate);
  requests[0].resolve({ server_time: 400, sources: [], can_retry: true });
  await obsolete;
  assert.equal(pausedJobs.get("job").can_retry, false);
  assert.equal(ctx.suspensionRemaining(pausedJobs.get("job"), 640), 60000);

  monotonic += 60000;
  assert.equal(ctx.downloadPausedText(pausedJobs.get("job")), "Download sospesi");
  const renewed = ctx.refreshPausedJob("job");
  requests[2].resolve({ server_time: 641, sources: [], can_retry: true });
  await renewed;
  assert.equal(pausedJobs.get("job").can_retry, true);
});

test("an active Mornye circuit wait counts down independently of suspension retry", () => {
  let monotonic = 100;
  const source = fs.readFileSync("app/static/app.js", "utf8");
  const ctx = vm.createContext({
    performance: { now: () => monotonic }, Date, providerNames: { "ext:qobuz-web": "Qobuz" },
    formatSeconds: String,
  });
  vm.runInContext(source.slice(source.indexOf("function withLocalDeadlines("), source.indexOf("async function refreshSuspension(")), ctx);
  const state = ctx.withLocalDeadlines({ server_time: 100, waits: [{ providers: ["ext:qobuz-web"], until: 400 }] });
  assert.equal(ctx.circuitWaitText(state), "Qobuz · 300");
  monotonic += 300000;
  assert.equal(ctx.circuitWaitText(state), "Qobuz · in attesa di Mornye");
  assert.equal(state.can_retry, undefined);
});

test("Turnstile uses the server deadline even without a circuit breaker", () => {
  const source = fs.readFileSync("app/static/app.js", "utf8");
  let tick = 0;
  const ctx = vm.createContext({ performance: { now: () => tick }, providerNames: { "ext:amazon": "Amazon" },
    formatSeconds: seconds => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}` });
  vm.runInContext(source.slice(source.indexOf("function withLocalDeadlines("), source.indexOf("function circuitWaitText(")), ctx);
  const pause = ctx.withLocalDeadlines({ sources: [{ provider: "ext:amazon", until: 400, reason: "verification" }], server_time: 100 });
  assert.equal(ctx.downloadPausedText(pause), "Download sospesi per 5:00");
  assert.equal(ctx.downloadPausedText({ ...pause, reason: "shared_verification" }),
    "Sessione Mornye sospesa per 5:00");
  tick += 299000;
  assert.equal(ctx.downloadPausedText(pause), "Download sospesi per 0:01");
  assert.equal(ctx.downloadPausedText({ ...pause, reason: "shared_verification", can_retry: true }),
    "Pausa della sessione Mornye terminata. Puoi riprovare il download.");
  const rate = ctx.withLocalDeadlines({sources: [
    {provider: "ext:amazon", until: 400, reason: "rate_limited", retry_after: 50212}
  ], server_time: 390});
  assert.equal(ctx.downloadPausedText(rate), "Download sospesi per 0:10");
});
