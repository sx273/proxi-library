// Mornye 2.3.6 executes the bridge HTTP requests on the Node main thread.
// Its sandbox permits writes only inside the extension's own working directory.
const fs = require("node:fs");
const path = require("node:path");
const prefix = ".proxi-until-";
const observedResponses = new WeakSet();

function deadline(directory) {
  let files;
  try {
    files = fs.readdirSync(directory);
  } catch (error) {
    if (error.code === "ENOENT") return 0;
    throw error;
  }
  let until = 0;
  for (const name of files) {
    if (name.startsWith(prefix) && /^\d+$/.test(name.slice(prefix.length))) {
      until = Math.max(until, Number(name.slice(prefix.length)));
    }
  }
  return until;
}

function install(transport, directory) {
  const request = transport.request;
  const limits = path.resolve(directory, "../../.proxi-limits");
  let local = 0;
  let warned = false;
  transport.request = function (...args) {
    const until = Math.max(local, deadline(directory), deadline(path.join(limits, "global")),
      deadline(path.join(limits, path.basename(directory))));
    if (until > Date.now()) {
      throw new Error("Provider suspended until " + until);
    }
    const req = request.apply(this, args);
    req.prependOnceListener("response", response => {
      if (observedResponses.has(response)) return;
      observedResponses.add(response);
      const header = response.headers["retry-after"];
      const now = Date.now();
      const when = /^\d+$/.test(header) ? now + Number(header) * 1000 : Date.parse(header);
      const fallback = {429: 60000, 502: 5000, 503: 15000}[response.statusCode] || 0;
      const expiry = Number.isFinite(when) ? when : now + fallback;
      if (expiry <= now) return;
      local = Math.max(local, expiry);
      const provider = path.basename(directory);
      const trace = {amazon: "PROXI_AMAZON_ATMOS_TRACE", "apple-music": "PROXI_APPLE_ATMOS_TRACE"}[provider];
      if (trace && process.env[trace] === "1") {
        const serverTime = Date.parse(response.headers.date);
        process.stderr.write("[proxi-limits] " + JSON.stringify({
          provider, origin: "bridge_http", status: response.statusCode,
          header: /^\d+$/.test(header) ? "relative" : Number.isFinite(when) ? "date" : "absent",
          observed: now, serverTime: Number.isFinite(serverTime) ? serverTime : null, expiry
        }) + "\n");
      }
      try {
        fs.writeFileSync(path.join(directory, prefix + expiry), JSON.stringify({
          retry_after: Number.isFinite(when) ? (when - now) / 1000 : null,
          status: response.statusCode
        }), {flag: "wx"});
      } catch (error) {
        // A thrown response listener prevents the bridge from settling its
        // metadata RPC. Keep the in-process deadline and deliver the response.
        if (error.code !== "EEXIST" && !warned) {
          warned = true;
          process.stderr.write("[proxi-limits] Could not persist provider suspension\n");
        }
      }
    });
    return req;
  };
}

if (path.basename(process.argv[1] || "") === "_bridge.js") {
  for (const protocol of ["node:http", "node:https"]) install(require(protocol), process.cwd());
}
module.exports = {install};
