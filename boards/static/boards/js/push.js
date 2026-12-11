/* Emergency alert push notifications for this browser.

   Every admin page loads this. It keeps an existing subscription known to the
   server (once a day), and powers any [data-push] widget on the page:
     [data-push-status]  gets the current state's text
     [data-push-on]      button that turns notifications on
     [data-push-off]     button that turns them off
     [data-push-when]    elements shown only in some states (space-separated list)
   State texts come from data-msg-<state> attributes on the [data-push] element. */
(function () {
  "use strict";
  const keyMeta = document.querySelector('meta[name="nb-push-key"]');
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const publicKey = keyMeta ? keyMeta.content : "";
  const csrf = csrfMeta ? csrfMeta.content : "";
  const SYNC_KEY = "nb-push-sync";
  const DAY = 24 * 3600 * 1000;

  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function keyBytes(b64) {
    const pad = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  function sameKey(sub) {
    const key = sub.options && sub.options.applicationServerKey;
    if (!key) return true;  // browser doesn't tell: assume it matches
    const a = new Uint8Array(key), b = keyBytes(publicKey);
    return a.length === b.length && a.every((v, i) => v === b[i]);
  }

  function post(url, body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    }).then((r) => r.json().catch(() => ({})).then((data) => {
      if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
      return data;
    }));
  }

  async function registration() {
    return (await navigator.serviceWorker.getRegistration("/")) ||
      navigator.serviceWorker.register("/sw.js", { scope: "/" });
  }

  async function currentSubscription() {
    if (!supported) return null;
    const reg = await navigator.serviceWorker.getRegistration("/");
    return reg ? reg.pushManager.getSubscription() : null;
  }

  async function state() {
    if (!window.isSecureContext) return "insecure";
    if (!supported) return "unsupported";
    if (!publicKey) return "unconfigured";
    if (Notification.permission === "denied") return "denied";
    const sub = await currentSubscription();
    return sub && Notification.permission === "granted" ? "on" : "off";
  }

  async function enable() {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") return state();
    const reg = await registration();
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (sub && !sameKey(sub)) { await sub.unsubscribe(); sub = null; }  // the server's keys changed
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(publicKey) });
    await post("/push/subscribe/", sub.toJSON());
    localStorage.setItem(SYNC_KEY, JSON.stringify({ endpoint: sub.endpoint, at: Date.now() }));
    return "on";
  }

  async function disable() {
    const sub = await currentSubscription();
    if (sub) {
      await post("/push/unsubscribe/", { endpoint: sub.endpoint }).catch(() => {});
      await sub.unsubscribe();
    }
    localStorage.removeItem(SYNC_KEY);
    return state();
  }

  // Keep the server's copy fresh: browsers sometimes renew subscriptions on their own.
  async function sync() {
    if (!supported || !publicKey || Notification.permission !== "granted") return;
    const sub = await currentSubscription();
    if (!sub) return;
    if (!sameKey(sub)) { await sub.unsubscribe(); localStorage.removeItem(SYNC_KEY); return; }
    let last = {};
    try { last = JSON.parse(localStorage.getItem(SYNC_KEY) || "{}"); } catch (e) {}
    if (last.endpoint === sub.endpoint && Date.now() - (last.at || 0) < DAY) return;
    await post("/push/subscribe/", sub.toJSON());
    localStorage.setItem(SYNC_KEY, JSON.stringify({ endpoint: sub.endpoint, at: Date.now() }));
  }

  function render(widget, current, endpoint) {
    const status = widget.querySelector("[data-push-status]");
    if (status) {
      status.textContent = widget.dataset["msg" + current.charAt(0).toUpperCase() + current.slice(1)] || "";
      status.dataset.state = current;
    }
    widget.querySelectorAll("[data-push-when]").forEach((el) => {
      el.hidden = !el.dataset.pushWhen.split(" ").includes(current);
    });
    widget.querySelectorAll("[data-endpoint]").forEach((el) => {
      el.classList.toggle("is-this-device", !!endpoint && el.dataset.endpoint === endpoint);
    });
  }

  async function refresh(widget) {
    const sub = await currentSubscription().catch(() => null);
    render(widget, await state(), sub && sub.endpoint);
  }

  function setBusy(widget, busy) {
    widget.querySelectorAll("[data-push-on],[data-push-off]").forEach((b) => { b.disabled = busy; });
  }

  document.querySelectorAll("[data-push]").forEach((widget) => {
    refresh(widget);
    widget.addEventListener("click", async (event) => {
      const on = event.target.closest("[data-push-on]");
      const off = event.target.closest("[data-push-off]");
      if (!on && !off) return;
      event.preventDefault();
      setBusy(widget, true);
      const status = widget.querySelector("[data-push-status]");
      if (status && on && widget.dataset.msgWorking) { status.textContent = widget.dataset.msgWorking; status.dataset.state = "working"; }
      try {
        await (on ? enable() : disable());
        if (widget.dataset.reload !== undefined) { location.reload(); return; }
      } catch (err) {
        const status = widget.querySelector("[data-push-status]");
        if (status) { status.textContent = (widget.dataset.msgFailed || "") + " " + err.message; status.dataset.state = "failed"; }
        setBusy(widget, false);
        return;
      }
      setBusy(widget, false);
      refresh(widget);
    });
  });

  document.querySelectorAll("[data-push-dismiss]").forEach((btn) => {
    btn.addEventListener("click", () => {
      localStorage.setItem("nb-push-nudge", String(Date.now()));
      btn.closest("[data-push-nudge]").hidden = true;
    });
  });
  document.querySelectorAll("[data-push-nudge]").forEach(async (nudge) => {
    const dismissed = Number(localStorage.getItem("nb-push-nudge") || 0);
    const s = await state();
    // Only worth showing where it can work, and not again for 30 days after "Not now".
    nudge.hidden = !(s === "off") || Date.now() - dismissed < 30 * DAY;
  });

  sync().catch(() => {});
  window.NBPush = { state, enable, disable, sync };
})();
