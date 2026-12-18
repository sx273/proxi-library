const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("notification worker tags summaries and opens direct links with no tab", async () => {
  const handlers = {};
  const history = [];
  const self = {
    location: { origin: "https://proxi.test" },
    addEventListener: (type, handler) => { handlers[type] = handler; },
    registration: { showNotification: async (title, options) => history.push([title, options]) },
    clients: { matchAll: async () => [], openWindow: async url => history.push(url) },
  };
  vm.runInNewContext(fs.readFileSync("app/static/service-worker.js", "utf8"), { self, URL });

  let action;
  const waitUntil = result => { action = result; };
  handlers.push({ waitUntil, data: { json: () => ({ id: "download:q", title: "Completato", url: "/#downloads?job=q" }) } });
  await action;
  assert.equal(history[0][1].tag, "download:q");
  handlers.notificationclick({ waitUntil, notification: { close() {}, data: history[0][1].data } });
  await action;
  assert.equal(history[1], "https://proxi.test/#downloads?job=q");
  handlers.notificationclick({ waitUntil, notification: { close() {}, data: { url: "https://external.test/" } } });
  await action;
  assert.equal(history[2], "https://proxi.test/");
});
