const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("the false-positive message requires a confirmed failed Atmos job", () => {
  const source = fs.readFileSync("app/static/app.js", "utf8");
  const ctx = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf("function atmosIssueMessage("), source.indexOf("async function actOnJob(")), ctx);
  const apology = "Ops, ci siamo sbagliati! Questo brano non è disponibile in Dolby Atmos";
  const job = { format: "atmos", status: "error", error: "no_atmos_stream" };
  assert.notEqual(ctx.jobErrorMessage(job), apology);
  for (const code of ["quality_unknown", "temporary_gateway", "rate_limited", "authentication", "invalid_joc", "mixed"]) {
    assert.notEqual(ctx.jobErrorMessage({ ...job, atmos_outcome: { code } }), apology);
  }
  assert.equal(ctx.jobErrorMessage({ ...job, atmos_outcome: { code: "confirmed_unavailable" } }), apology);
  assert.notEqual(ctx.jobErrorMessage({ ...job, status: "partial", atmos_outcome: { code: "confirmed_unavailable" } }), apology);
});
