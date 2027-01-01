const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("manual verification opens once, ignores stale replies and closes when finished", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("function applyAccessState(");
  const end = script.indexOf("async function loadAccessStatus(", start);
  const elements = new Map();
  let polling = false;
  const context = vm.createContext({
    document: {
      querySelector(selector) {
        if (!elements.has(selector)) elements.set(selector, {
          hidden: true, dataset: {}, querySelector: (key) => context.document.querySelector(key), classList: { add() {}, remove() {} }, setAttribute(key, value) { this[key] = value; },
        });
        return elements.get(selector);
      },
    },
    currentSettings: { service: "proxi-mornye" },
    previousVerificationRequest: null,
    cloudflareModalDismissed: false,
    lastAccessStatus: {},
    mornyeDownloadActive: true,
    renderPrepareState() {},
    syncRemoteBrowserLinks() {},
    scheduleCloudflarePoll() { polling = true; },
    clearCloudflarePoll() { polling = false; },
  });
  vm.runInContext(script.slice(start, end), context);
  const update = (browser_snapshot, cloudflare_required, vnc_ready, verification_request_id = "request", verification_status = "manual") =>
    context.applyAccessState({ browser_snapshot, cloudflare_required, vnc_ready, verification_request_id, verification_status });
  const panel = () => elements.get("#cloudflare-modal");

  update(1, true, false);
  assert.equal(panel().hidden, true);
  assert.equal(polling, true);
  update(2, false, true, "request", "automatic");
  assert.equal(panel().hidden, false);
  assert.match(elements.get("#cloudflareModalLink").href, /vnc\/websockify/);
  assert.equal(elements.get("#cloudflareModalTitle").textContent, "Verifica Cloudflare in corso");
  context.cloudflareModalDismissed = true;
  panel().hidden = true;
  update(3, false, false);
  update(4, true, true);
  assert.equal(panel().hidden, true);
  update(5, true, true, "next-request");
  assert.equal(panel().hidden, false);
  context.mornyeDownloadActive = false;
  update(6, false, false, null);
  update(5, true, true, "next-request");
  assert.equal(panel().hidden, true);
  assert.equal(polling, false);
});
