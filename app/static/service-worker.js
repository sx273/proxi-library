/* The worker is intentionally limited to notifications, leaving HTTP caching to the browser. */
function notificationURL(path) {
  const url = new URL(path || "/", self.location.origin);
  return url.origin === self.location.origin && url.pathname === "/" ? url : new URL("/", self.location.origin);
}

self.addEventListener("push", event => {
  let payload;
  try { payload = event.data?.json(); } catch { return; }
  if (!payload?.id || !payload.title) return;
  event.waitUntil(self.registration.showNotification(payload.title, {
    body: payload.body,
    tag: payload.id,
    renotify: false,
    icon: "/static/app-icon.png",
    data: { url: notificationURL(payload.url).href },
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = notificationURL(event.notification.data?.url);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const target = windows.find(client => new URL(client.url).origin === url.origin && new URL(client.url).pathname === "/");
    if (target) {
      try {
        const updated = await target.navigate(url.href);
        if (updated) return updated.focus();
      } catch { /* The tab may have closed while navigating. */ }
    }
    return self.clients.openWindow(url.href);
  })());
});
