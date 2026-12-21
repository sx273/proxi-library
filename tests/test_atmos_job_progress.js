const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("Atmos fallback displays cumulative transfers and the current attempt's progress", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("const mornyeFlacProgressByJob");
  const end = script.indexOf("function renderActiveTrack(", start);
  const context = vm.createContext({ providerNames: { "ext:amazon": "Amazon Music" } });
  const helpers = script.slice(script.indexOf("const isActiveDownload"), script.indexOf("function renderDownloadTracks"));
  vm.runInContext(helpers + script.slice(start, end), context);
  const job = {
    format: "atmos", kind: "album", status: "downloading", track_numbers: [1, 2, 3],
    summary: { transferred: 2, validated: 1, published: 0, missing: 3 },
    tracks: { 1: { phase: "validated" }, 2: { phase: "queued" }, 3: { phase: "queued" } },
  };
  assert.equal(context.currentJobTrack(job, "2").transferred, 2);
  job.tracks[2] = { phase: "downloading", title: "Brano 2", progress: 10, provider: "ext:amazon", bytes_per_second: 1048576 };
  let frame = context.currentJobTrack(job, "1");
  assert.equal(frame.key, "2");
  assert.equal(frame.percent, 10);
  assert.equal(frame.provider, "Amazon Music");
  assert.equal(frame.speed, "1.0 MiB/s");
  assert.equal(frame.transferred, 2);
  job.tracks[2].phase = "finalizing";
  frame = context.currentJobTrack(job, "1");
  assert.equal(frame.phase, "Finalizzazione e verifica");
  assert.equal(frame.key, "2");
  assert.equal(frame.percent, null);
  job.publishing = true;
  assert.equal(context.currentJobTrack(job, "2").phase, "Pubblicazione dei file");
});

test("partial album card displays the missing tracks and retry action", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("const isActiveDownload");
  const end = script.indexOf("async function loadRecent(", start);
  const row = {
    dataset: {}, removeAttribute() {}, toggleAttribute() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
  const list = { querySelector() { return row; } };
  row.parentElement = list;
  const context = vm.createContext({
    document: { querySelector(selector) { return list; } },
    pausedJobs: new Map(), activeCircuitWaits: new Map(), activeJobs: new Set(), escapeHtml: String,
    jobVerificationMessage() { return ""; }, jobLogText() { return ""; },
  });
  vm.runInContext(script.slice(start, end), context);
  const job = {
    status: "partial", kind: "album", format: "atmos", title: "Album", artist: "Artista",
    tracks: { 1: { label: "Primo", phase: "complete" }, 2: { label: "Secondo", phase: "error" } },
    summary: { published: 1, missing: 1, owned: 0 },
  };
  context.renderJob(job);
  assert.match(row.innerHTML, /Album scaricato parzialmente/);
  assert.match(row.innerHTML, /1 salvate · 1 mancanti/);
  assert.match(row.innerHTML, /Secondo.*File non pubblicato/);
  assert.match(row.innerHTML, /data-partial-retry>Riprova brani mancanti/);
});

test("Atmos confirmation explains each probe outcome and partial album coverage", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("function atmosConfirmationText");
  const end = script.indexOf("function openFormatPickerOverlay", start);
  const context = vm.createContext({});
  vm.runInContext(script.slice(start, end), context);
  const warnings = {
    available: /rilevato/,
    unavailable: /probabilmente assente/,
    unknown: /non verificato.*potrebbe fallire/,
    timeout: /non verificato.*potrebbe fallire/,
    suspended: /non verificato.*potrebbe fallire/,
  };
  for (const [status, pattern] of Object.entries(warnings)) {
    const message = context.atmosConfirmationText({ kind: "album", atmos_status: status }, 1);
    assert.match(message, pattern);
    assert.match(message, /JOC verificato.*alcune tracce/);
  }
  assert.doesNotMatch(context.atmosConfirmationText({ kind: "track" }, 1), /alcune tracce/);
});

test("a deferred queue event before retry cannot replace the next generation", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const ctx = vm.createContext({ queueRevision: 10, jobActions: new Map() });
  vm.runInContext(script.slice(script.indexOf("const queueStates ="), script.indexOf("function refreshQueue(")), ctx);
  vm.runInContext('retryGenerations.set("A", 2)', ctx);
  ctx.applyQueue({ revision: 11, jobs: [{ id: "A", generation: 1 }] });
  assert.equal(ctx.queueRevision, 10);
});

test("Mornye FLAC album progress advances on transfers and stays monotonic across retries", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const ctx = vm.createContext({ providerNames: {} });
  const start = script.indexOf("const mornyeFlacProgressByJob");
  const end = script.indexOf("function renderActiveTrack(", start);
  const helpers = script.slice(script.indexOf("const isActiveDownload"), script.indexOf("function renderDownloadTracks"));
  vm.runInContext(helpers + script.slice(start, end), ctx);
  const job = {
    id: "flac-1", format: "flac", service: "proxi-mornye", kind: "album", status: "downloading",
    tracks: { 1: { phase: "owned" }, 2: { phase: "downloading" }, 3: { phase: "queued" } },
    summary: { transferred: 0 },
  };
  const counts = [ctx.currentJobTrack(job, "").transferred];
  job.tracks[2].phase = "transferred";
  counts.push(ctx.currentJobTrack(job, "").transferred);
  job.tracks[2] = { phase: "finalizing", transferred: true };
  job.tracks[3] = { phase: "finalizing" };
  counts.push(ctx.currentJobTrack(job, "").transferred);
  job.tracks[3].transferred = true;
  counts.push(ctx.currentJobTrack(job, "").transferred);
  const retry = {
    ...job, generation: 1, tracks: {
      1: { phase: "owned" }, 2: { phase: "queued" }, 3: { phase: "complete" },
    },
  };
  counts.push(ctx.currentJobTrack(retry, "").transferred);
  const anotherJob = { ...retry, id: "flac-2" };
  assert.equal(ctx.currentJobTrack(anotherJob, "").transferred, 2);
  assert.deepEqual(counts, [1, 2, 2, 3, 3]);
  for (const other of [{ ...retry, format: "atmos" }, { ...retry, service: "amazon" }]) {
    const frame = ctx.currentJobTrack(other, "");
    assert.equal(frame.flacProgress, null);
    assert.equal(frame.transferred, 0);
  }
});
