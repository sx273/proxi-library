const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("the dashboard updates its script and revalidates the notification worker", async () => {
  const html = fs.readFileSync("app/static/index.html", "utf8");
  assert.match(html, /\/static\/app\.js\?v=59"/);
  assert.match(html, /\/static\/device-profile\.js\?v=4"/);
  const source = fs.readFileSync("app/static/device-profile.js", "utf8");
  const registrations = [];
  const worker = {};
  const context = {
    isSecureContext: true,
    navigator: { serviceWorker: { register: async (url, options) => {
      registrations.push([url, options.updateViaCache]);
      return worker;
    } } },
  };
  vm.runInNewContext(source.slice(source.indexOf("let workerRegistration;"), source.indexOf("let installPrompt;")), context);
  assert.equal(await context.registerProxiWorker(), worker);
  assert.equal(await context.registerProxiWorker(), worker);
  assert.deepEqual(registrations, [["/service-worker.js", "none"]]);
});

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

test("a background completion shows attribution and routes an existing app window", async () => {
  const handlers = {};
  const actions = [];
  const existing = {
    url: "https://proxi.test/",
    navigate: async url => {
      actions.push(url);
      return { focus: () => actions.push("focused") };
    },
  };
  const self = {
    location: { origin: "https://proxi.test" },
    addEventListener: (type, handler) => { handlers[type] = handler; },
    registration: { showNotification: async (_, options) => actions.push(options) },
    clients: { matchAll: async () => [existing] },
  };
  vm.runInNewContext(fs.readFileSync("app/static/service-worker.js", "utf8"), { self, URL });

  let action;
  const waitUntil = result => { action = result; };
  handlers.push({ waitUntil, data: { json: () => ({
    id: "download:q", title: "Download completato", body: "1 traccia\nScaricato da Marta",
    url: "/#downloads?job=q",
  }) } });
  await action;
  assert.match(actions[0].body, /Scaricato da Marta/);
  handlers.notificationclick({ waitUntil, notification: { close() {}, data: actions[0].data } });
  await action;
  assert.deepEqual(actions.slice(1), ["https://proxi.test/#downloads?job=q", "focused"]);
});
