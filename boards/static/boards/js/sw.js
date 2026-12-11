/* Service worker: shows emergency alert notifications, even when no tab of the site is open.
   Served at /sw.js so its scope is the whole site. */

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data && event.data.text() }; }
  const title = data.title || "Emergency alert";
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || "",
    tag: data.tag || "alert",
    renotify: true,              // buzz again even if an older alert notification is still showing
    requireInteraction: true,    // stays on screen until someone deals with it
    icon: "/static/boards/img/alert-icon.png",
    badge: "/static/boards/img/alert-badge.png",
    vibrate: [300, 100, 300, 100, 300],
    data: { url: data.url || "/" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data && event.notification.data.url || "/", self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of windows) {
      if (new URL(client.url).origin === self.location.origin && "focus" in client) {
        await client.focus();
        if ("navigate" in client) return client.navigate(target);
        return;
      }
    }
    return self.clients.openWindow(target);
  })());
});
