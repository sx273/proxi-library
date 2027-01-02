const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("download events cannot open verification while Lucida preparation still can", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("function applyAccessState(");
  const end = script.indexOf("async function loadAccessStatus(", start);
  const elements = new Map();
  let polling = false;
  const context = vm.createContext({
    document: {
      querySelector(selector) {
        if (!elements.has(selector)) elements.set(selector, {
          hidden: true, open: false, showModal() { this.open = true; }, close() { this.open = false; }, querySelector: (key) => context.document.querySelector(key), classList: { add() {}, remove() {} }, setAttribute(key, value) { this[key] = value; },
        });
        return elements.get(selector);
      },
    },
    currentSettings: { service: "proxi-mornye" },
    previousVerificationRequest: null,
    cloudflareModalDismissed: false,
    lastAccessStatus: {},
    renderPrepareState() {},
    syncRemoteBrowserLinks() {},
    scheduleCloudflarePoll() { polling = true; },
    clearCloudflarePoll() { polling = false; },
  });
  vm.runInContext(script.slice(start, end), context);
  const update = (browser_snapshot, fields) => context.applyAccessState({
    browser_snapshot, running: false, vnc_ready: false, cloudflare_required: false, ...fields,
  });
  const panel = () => elements.get("#cloudflare-modal");

  update(1, { verification_request_id: "stale", verification_status: "automatic", vnc_ready: true });
  assert.equal(panel().hidden, true);
  assert.equal(elements.get("#sessionBanner").hidden, true);
  assert.equal(polling, false);
  update(2, { verification_request_id: "legacy", cloudflare_required: true, vnc_ready: true });
  assert.equal(panel().hidden, true);
  assert.equal(elements.get("#sessionBanner").hidden, true);
  update(3, { running: true, cloudflare_required: true });
  assert.equal(panel().hidden, true);
  update(4, { running: true, cloudflare_required: true, vnc_ready: true });
  assert.equal(panel().open, true);
  assert.equal(elements.get("#sessionBanner").hidden, false);
  assert.match(elements.get("#cloudflareModalLink").href, /vnc\/websockify/);
  assert.equal(polling, true);
  update(5, {});
  update(4, { running: true, cloudflare_required: true, vnc_ready: true });
  assert.equal(panel().open, false);
  assert.equal(panel().hidden, true);
  assert.equal(polling, false);
});

test("manual validation ignores stale state and resets the masked field on record changes", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const elements = new Map();
  const context = vm.createContext({
    URLSearchParams, providerNames: {}, formatSeconds: String,
    pausedJobs: new Map(), showToast() {}, refreshPausedJob() {},
    document: {
      querySelector(selector) {
        if (!elements.has(selector)) elements.set(selector, {
          hidden: true, open: false, value: "",
          showModal() { this.open = true; }, close() { this.open = false; },
          removeAttribute(key) { delete this[key]; },
        });
        return elements.get(selector);
      },
    },
  });
  vm.runInContext(script.slice(script.indexOf("let mornyeManualState"), script.indexOf("async function pollMornyeManual")), context);
  const update = (revision, fields = {}) => context.applyMornyeManualState({
    revision, results: {}, current: [], server_time: 100, ...fields,
  });
  update(1, { stage: "idle" });
  assert.equal(elements.get("#mornyeManualModal").open, false);
  update(2, { stage: "waiting", request_id: "run", step: "one", active: true, viewer: true });
  assert.equal(elements.get("#mornyeManualModal").open, true);
  assert.match(elements.get("#mornyeManualViewer").href, /verification%3Done/);
  const input = elements.get("#mornyeManualGrant");
  input.value = "fixture entry";
  update(3, { stage: "waiting", request_id: "run", step: "two", active: true, viewer: true });
  assert.equal(input.value, "");
  update(2, { stage: "cancelled", request_id: "old" });
  assert.equal(elements.get("#mornyeManualModal").open, true);
  update(4, { stage: "valid", request_id: "run" });
  assert.equal(elements.get("#mornyeManualModal").open, false);
});
