const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("Atmos fallback displays cumulative transfers and the current attempt's progress", () => {
  const script = fs.readFileSync("app/static/app.js", "utf8");
  const start = script.indexOf("function currentJobTrack(");
  const end = script.indexOf("function renderActiveTrack(", start);
  const context = vm.createContext({});
  vm.runInContext(script.slice(start, end), context);
  const job = {
    format: "atmos", kind: "album", status: "downloading", track_numbers: [1, 2, 3],
    summary: { transferred: 2, validated: 1, published: 0, missing: 3 },
    tracks: { 1: { phase: "validated" }, 2: { phase: "queued" }, 3: { phase: "queued" } },
  };
  assert.equal(context.currentJobTrack(job, "2").transferred, 2);
  job.tracks[2] = { phase: "downloading", title: "Brano 2", progress: 10 };
  let frame = context.currentJobTrack(job, "1");
  assert.equal(frame.key, "2");
  assert.equal(frame.percent, 10);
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
  const start = script.indexOf("function renderJob(");
  const end = script.indexOf("async function loadRecent(", start);
  const row = {
    dataset: {}, removeAttribute() {}, toggleAttribute() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
  const list = { querySelector() { return row; } };
  const context = vm.createContext({
    document: { querySelector(selector) { return selector === "#jobList" ? list : {}; } },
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
