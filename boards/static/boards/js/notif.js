/* The notification bell: live badge and a dropdown of recent notifications.

   Delivery is polling, matching how this project is deployed — gunicorn runs one
   synchronous worker, so a WebSocket or SSE stream per open dashboard would tie
   that worker up. The feed endpoint answers with an ETag, so a poll that finds
   nothing new costs a 304 and no body; a poll that finds something new returns
   the list and this script repaints the bell and the panel.

   Contract with _notif_bell.html (all required):
     [data-notif]            the wrapper, carries data-feed-url / data-read-url
     [data-notif-toggle]     the bell button
     [data-notif-panel]      the dropdown
     [data-notif-badge]      the unread count span
     [data-notif-list]       where notification rows are rendered
     [data-notif-empty]      the "all caught up" note
     [data-notif-mark-all]   the "mark all as read" button

   Each poll pauses while the tab is hidden and catches up the moment it is shown,
   so a background tab does not keep asking the single worker for updates. */
(function () {
  "use strict";
  const root = document.querySelector("[data-notif]");
  if (!root) return;

  const T = window.NB_I18N || {};
  const feedUrl = root.dataset.feedUrl;
  const readUrl = root.dataset.readUrl;
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const toggle = root.querySelector("[data-notif-toggle]");
  const panel = root.querySelector("[data-notif-panel]");
  const badge = root.querySelector("[data-notif-badge]");
  const list = root.querySelector("[data-notif-list]");
  const empty = root.querySelector("[data-notif-empty]");
  const markAll = root.querySelector("[data-notif-mark-all]");
  const status = root.querySelector("[data-notif-status]");

  const POLL_MS = 8000;
  let etag = null;
  let items = [];
  let lastUnread = Number(badge ? badge.textContent.trim() : 0) || 0;
  let open = false;
  let busy = false;

  const say = (text) => { if (status) status.textContent = text || ""; };

  /* ---------- rendering ---------- */
  function paintBadge(unread) {
    if (!badge) return;
    if (unread > 0) {
      badge.textContent = unread > 99 ? "99+" : String(unread);
      badge.hidden = false;
      // A subtle pulse whenever the count goes up, so a new arrival is noticed.
      if (unread > lastUnread) {
        badge.classList.remove("is-new");
        // force reflow so the animation can restart
        void badge.offsetWidth;
        badge.classList.add("is-new");
      }
    } else {
      badge.hidden = true;
    }
    if (markAll) markAll.hidden = unread === 0;
    if (empty) empty.hidden = items.length > 0;
    lastUnread = unread;
  }

  function rowFor(item) {
    const row = document.createElement("div");
    row.className = "notif-item" + (item.read ? "" : " unread");
    row.dataset.id = item.id;

    const dot = document.createElement("span");
    dot.className = "notif-dot";
    dot.setAttribute("aria-hidden", "true");

    const main = document.createElement("div");
    main.className = "notif-main";

    const title = document.createElement("strong");
    title.className = "notif-title";
    title.textContent = item.title;

    const body = document.createElement("span");
    body.className = "notif-body";
    body.textContent = item.body;

    const time = document.createElement("time");
    time.className = "notif-time";
    time.dateTime = item.created;
    time.textContent = relativeTime(item.created);

    main.append(title, body, time);

    if (item.url) {
      const link = document.createElement("a");
      link.className = "notif-link";
      link.href = item.url;
      link.setAttribute("aria-label", item.title);
      link.addEventListener("click", () => markRead([item.id], false));
      row.append(link);
    }

    if (!item.read) {
      const read = document.createElement("button");
      read.type = "button";
      read.className = "notif-read";
      read.title = T.notifMarkRead || "Mark as read";
      read.setAttribute("aria-label", T.notifMarkRead || "Mark as read");
      read.innerHTML = '<svg class="icon icon-sm" aria-hidden="true"><use href="#i-check"></use></svg>';
      read.addEventListener("click", (e) => { e.stopPropagation(); markRead([item.id]); });
      row.append(read);
    }

    row.append(dot, main);
    return row;
  }

  function renderList() {
    if (!list) return;
    list.querySelectorAll(".notif-item").forEach((n) => n.remove());
    items.forEach((item) => list.appendChild(rowFor(item)));
    if (empty) empty.hidden = items.length > 0;
  }

  /* A compact "3m ago", worded by the browser in the page's language. Bengali
     keeps 0-9 digits, as the dates on every other page do. */
  const locale = document.documentElement.lang === "bn" ? "bn-u-nu-latn" : "en-GB";
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: "auto", style: "narrow" });
  function relativeTime(iso) {
    const then = new Date(iso).getTime();
    if (!then) return "";
    const secs = Math.max(0, Math.round((Date.now() - then) / 1000));
    if (secs < 60) return relative.format(0, "second");
    const mins = Math.round(secs / 60);
    if (mins < 60) return relative.format(-mins, "minute");
    const hours = Math.round(mins / 60);
    if (hours < 24) return relative.format(-hours, "hour");
    const days = Math.round(hours / 24);
    if (days < 7) return relative.format(-days, "day");
    return new Date(iso).toLocaleDateString(locale);
  }

  /* ---------- data ---------- */
  async function poll() {
    if (busy || document.hidden) return;
    busy = true;
    try {
      const headers = { "X-Requested-With": "fetch" };
      if (etag) headers["If-None-Match"] = etag;
      const response = await fetch(feedUrl, { headers, credentials: "same-origin", cache: "no-store" });
      if (response.status === 304) { say(""); return; }
      if (!response.ok) throw new Error("HTTP " + response.status);
      etag = response.headers.get("ETag") || etag;
      const data = await response.json();
      items = data.items || [];
      paintBadge(data.unread || 0);
      // Only rebuild the rows while the panel is open; otherwise the badge and
      // count are all that is visible, so there is nothing to redraw yet.
      if (open) renderList();
      say("");
    } catch (err) {
      say(T.notifFailed || "Could not load notifications.");
    } finally {
      busy = false;
    }
  }

  async function markRead(ids, rerender = true) {
    const body = ids ? { ids } : { all: true };
    try {
      const response = await fetch(readUrl, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, "X-Requested-With": "fetch" },
        body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const data = await response.json();
      // Reflect it locally without waiting for the next poll.
      if (ids) {
        items = items.map((item) => ids.includes(item.id) ? Object.assign({}, item, { read: true }) : item);
      } else {
        items = items.map((item) => Object.assign({}, item, { read: true }));
      }
      paintBadge(data.unread || 0);
      if (rerender && open) renderList();
      // Our own change moved the etag: drop it so the next poll fetches fresh.
      etag = null;
    } catch (err) {
      say(T.notifFailed || "Could not load notifications.");
    }
  }

  /* ---------- open / close ---------- */
  function setOpen(next) {
    open = next;
    if (!panel) return;
    panel.hidden = !next;
    toggle.setAttribute("aria-expanded", next ? "true" : "false");
    if (next) {
      renderList();
      // Opening is a good moment to fetch, in case the poll is mid-cycle.
      poll();
    }
  }

  toggle.addEventListener("click", (e) => {
    e.stopPropagation();
    setOpen(!open);
  });

  document.addEventListener("click", (e) => {
    if (open && !root.contains(e.target)) setOpen(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && open) { setOpen(false); toggle.focus(); }
  });

  markAll && markAll.addEventListener("click", () => markRead(null, true));

  /* ---------- initial paint + schedule ---------- */
  // The server already rendered the badge; render the panel list once so the
  // first open has content even before a poll lands.
  poll();
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();
