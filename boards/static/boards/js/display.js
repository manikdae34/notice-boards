/* Display screen player.
   Polls the board's JSON, renders header / zones / ticker / alert, and only
   rebuilds the parts that changed so videos and slides don't restart. Keeps
   the last good payload in localStorage so the screen survives network loss
   and reboots. */
(function () {
  "use strict";
  const cfg = window.NB_DISPLAY;
  const CACHE_KEY = "nb-display-" + cfg.token;
  const screen = document.getElementById("screen");
  const parts = {};          // last rendered JSON per part, for diffing
  const zoneRunners = {};    // area -> {stop()}
  let version = null;
  let pollTimer = null;
  let clockTimer = null;

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const changed = (key, value) => {
    const json = JSON.stringify(value);
    if (parts[key] === json) return false;
    parts[key] = json;
    return true;
  };

  /* ---------------- header, headline, clock ---------------- */
  function renderChrome(data) {
    const c = data.org.colors;
    const s = screen.style;
    s.setProperty("--header-bg", c.header_bg); s.setProperty("--header-fg", c.header_fg);
    s.setProperty("--headline-bg", c.headline_bg); s.setProperty("--headline-fg", c.headline_fg);
    s.setProperty("--ticker-bg", c.ticker_bg); s.setProperty("--ticker-fg", c.ticker_fg);
    s.setProperty("--screen-bg", c.screen_bg);
    s.setProperty("--screen-bg-light", c.screen_bg_light || "#f1f5f9");
    themeCfg = data.board.theme || { mode: "dark" };
    applyTheme();

    const b = data.board;
    if (changed("header", [data.org, b.show_header, b.show_clock, b.show_date, b.locale])) {
      screen.querySelector(".d-header")?.remove();
      screen.querySelector(".d-clock.floating")?.remove();
      let clockHost = null;
      if (b.show_header) {
        const h = el("header", "d-header");
        if (data.org.logo) { const img = el("img", "logo"); img.src = data.org.logo; img.alt = ""; h.append(img); }
        const titles = el("div", "titles");
        titles.append(el("h1", null, data.org.name));
        if (data.org.alt_name) titles.append(el("div", "alt", data.org.alt_name));
        h.append(titles);
        if (b.show_clock || b.show_date) { clockHost = el("div", "d-clock"); h.append(clockHost); }
        if (data.org.extra_logo) { const img = el("img", "logo"); img.src = data.org.extra_logo; img.alt = ""; h.append(img); }
        screen.prepend(h);
      } else if (b.show_clock || b.show_date) {
        clockHost = el("div", "d-clock floating");
        screen.append(clockHost);
      }
      startClock(clockHost, b);
    }

    if (changed("headline", b.headline)) {
      screen.querySelector(".d-headline")?.remove();
      if (b.headline) {
        const hl = el("div", "d-headline", b.headline);
        const header = screen.querySelector(".d-header");
        header ? header.after(hl) : screen.prepend(hl);
      }
    }
  }

  /* ---------------- theme ---------------- */
  // "auto" is decided here with the screen's own clock, so it keeps switching
  // even while the network is down.
  let themeCfg = null;
  let themeApplied = false;
  const minutes = (hhmm) => { const [h, m] = String(hhmm).split(":").map(Number); return h * 60 + (m || 0); };
  function isNight(from, until, now = new Date()) {
    const m = now.getHours() * 60 + now.getMinutes();
    const f = minutes(from), u = minutes(until);
    return f < u ? (m >= f && m < u) : (m >= f || m < u);  // the dark period may cross midnight
  }
  function applyTheme() {
    if (!themeCfg) return;
    let mode = themeCfg.mode;
    if (mode === "auto") mode = isNight(themeCfg.dark_from || "18:00", themeCfg.dark_until || "06:00") ? "dark" : "light";
    if (screen.dataset.theme === mode) return;
    // No fade on the first paint; afterwards switch gently.
    if (!themeApplied) screen.style.transition = "none";
    screen.classList.toggle("theme-light", mode === "light");
    screen.dataset.theme = mode;
    if (!themeApplied) { void screen.offsetWidth; screen.style.transition = ""; themeApplied = true; }
  }
  setInterval(applyTheme, 30 * 1000);

  function startClock(host, b) {
    clearInterval(clockTimer);
    if (!host) return;
    const time = el("div", "time"); const date = el("div", "date");
    if (b.show_clock) host.append(time);
    if (b.show_date) host.append(date);
    const tick = () => {
      const now = new Date();
      time.textContent = now.toLocaleTimeString(b.locale, { hour: "numeric", minute: "2-digit" });
      date.textContent = now.toLocaleDateString(b.locale, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    };
    tick();
    clockTimer = setInterval(tick, 1000);
  }

  /* ---------------- ticker ---------------- */
  function renderTicker(b) {
    if (!changed("ticker", [b.ticker, b.ticker_speed])) return;
    screen.querySelector(".d-ticker")?.remove();
    if (!b.ticker.length) return;
    const bar = el("footer", "d-ticker");
    const track = el("div", "track");
    // Repeat short messages so the line is never empty mid-scroll.
    b.ticker.forEach((m) => track.append(el("span", null, m)));
    bar.append(track);
    screen.append(bar);
    requestAnimationFrame(() => {
      const distance = track.scrollWidth;
      const seconds = Math.max(8, distance / b.ticker_speed);
      track.style.animation = `ticker ${seconds}s linear infinite`;
    });
  }

  /* ---------------- zones ---------------- */
  function renderLayout(data) {
    let grid = screen.querySelector(".d-zones");
    if (changed("layout", data.layout) || !grid) {
      Object.values(zoneRunners).forEach((r) => r.stop());
      Object.keys(zoneRunners).forEach((k) => delete zoneRunners[k]);
      Object.keys(parts).filter((k) => k.startsWith("zone-")).forEach((k) => delete parts[k]);
      grid?.remove();
      grid = el("main", "d-zones");
      grid.style.gridTemplateAreas = data.layout.areas.map((r) => `"${r}"`).join(" ");
      grid.style.gridTemplateColumns = data.layout.columns;
      grid.style.gridTemplateRows = data.layout.rows;
      const before = screen.querySelector(".d-ticker");
      before ? before.before(grid) : screen.append(grid);
    }
    data.zones.forEach((z) => {
      if (!changed("zone-" + z.area, z.playlist)) return;
      zoneRunners[z.area]?.stop();
      let box = grid.querySelector(`[data-area="${z.area}"]`);
      if (!box) { box = el("section", "zone"); box.dataset.area = z.area; box.style.gridArea = z.area; grid.append(box); }
      box.replaceChildren();
      box.className = "zone";
      const p = z.playlist;
      if (!p || !p.items.length) {
        box.classList.add("empty");
        if (cfg.preview) box.textContent = p ? cfg.t.emptySet : cfg.t.noSet;
        zoneRunners[z.area] = { stop() {} };
        return;
      }
      box.style.setProperty("--fit", p.fit);
      zoneRunners[z.area] = p.mode === "scroll" ? runScroll(box, p) : runSlideshow(box, p);
    });
  }

  function buildItem(item, opts = {}) {
    const wrap = el("div", opts.scroll ? "s-item" : "slide");
    if (item.kind === "image") {
      const img = el("img"); img.src = item.url; img.alt = ""; img.decoding = "async"; wrap.append(img);
    } else if (item.kind === "video") {
      const v = el("video"); v.src = item.url; v.muted = true; v.playsInline = true; v.preload = "auto";
      if (opts.scroll) { v.loop = true; v.autoplay = true; }
      wrap.append(v);
    } else {
      const t = el("div", "text-item " + (item.align || "center"), item.text);
      t.style.setProperty("--s", (item.size || 100) / 100);
      wrap.append(t);
    }
    if (item.caption) wrap.append(el("div", "caption", item.caption));
    return wrap;
  }

  function runSlideshow(box, p) {
    box.classList.add("t-" + p.transition);
    const slides = p.items.map((it) => { const s = buildItem(it); box.append(s); return s; });
    let dots = null;
    if (slides.length > 1 && slides.length <= 20) {
      dots = el("div", "dots");
      slides.forEach(() => dots.append(el("span")));
      box.append(dots);
    }
    let i = -1, timer = null, stopped = false;
    const show = (n) => {
      if (stopped) return;
      const prev = slides[i];
      i = n % slides.length;
      const cur = slides[i];
      const item = p.items[i];
      if (prev && prev !== cur) {
        prev.classList.remove("active"); prev.classList.add("leaving");
        setTimeout(() => {
          // Jump back to the start position without animating across the zone.
          prev.style.transition = "none"; prev.classList.remove("leaving");
          void prev.offsetWidth; prev.style.transition = "";
        }, 950);
        const pv = prev.querySelector("video"); if (pv) pv.pause();
      }
      cur.classList.add("active");
      if (dots) Array.from(dots.children).forEach((d, k) => d.classList.toggle("on", k === i));
      clearTimeout(timer);
      const video = cur.querySelector("video");
      if (video) {
        video.currentTime = 0;
        video.loop = slides.length === 1;
        video.play().catch(() => {});
        if (slides.length > 1) {
          video.onended = () => show(i + 1);
          // Safety net in case a video stalls or never fires "ended".
          const arm = () => {
            clearTimeout(timer);
            const known = isFinite(video.duration) && video.duration > 0;
            timer = setTimeout(() => show(i + 1), (known ? video.duration + 5 : Math.max(item.duration, 120)) * 1000);
          };
          arm();
          video.onloadedmetadata = arm;
        }
      } else if (slides.length > 1) {
        timer = setTimeout(() => show(i + 1), item.duration * 1000);
      }
    };
    show(0);
    return { stop() { stopped = true; clearTimeout(timer); box.querySelectorAll("video").forEach((v) => v.pause()); } };
  }

  function runScroll(box, p) {
    const scroller = el("div", "scroller");
    p.items.forEach((it) => scroller.append(buildItem(it, { scroll: true })));
    box.append(scroller);
    let raf = null, last = null, offset = 0, stopped = false, cloned = false, pauseUntil = 0;
    const step = (ts) => {
      if (stopped) return;
      const contentH = cloned ? scroller.scrollHeight / 2 : scroller.scrollHeight;
      const boxH = box.clientHeight;
      if (contentH <= boxH + 2) {
        // Everything fits: no need to scroll. Check again later (images may still be loading).
        scroller.style.transform = "";
        last = null;
        raf = setTimeout(() => requestAnimationFrame(step), 1000);
        return;
      }
      if (!cloned) {
        // Duplicate content once so the loop is seamless.
        Array.from(scroller.children).forEach((c) => scroller.append(c.cloneNode(true)));
        scroller.querySelectorAll("video").forEach((v) => { v.muted = true; v.play().catch(() => {}); });
        cloned = true;
        pauseUntil = ts + 3000;  // let people read the top first
      }
      if (last != null && ts > pauseUntil) offset += ((ts - last) / 1000) * p.scroll_speed;
      if (offset >= contentH) { offset -= contentH; }
      last = ts;
      scroller.style.transform = `translateY(${-offset}px)`;
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return { stop() { stopped = true; cancelAnimationFrame(raf); clearTimeout(raf); } };
  }

  /* ---------------- alert & on/off ---------------- */
  // The device clock can be wrong, so keep how far it is from the server's.
  // Remembered across reboots so a screen that starts offline is still right.
  const OFFSET_KEY = "nb-clock-offset";
  let clockOffset = 0;
  try { clockOffset = Number(localStorage.getItem(OFFSET_KEY)) || 0; } catch (e) { /* ignore */ }
  const serverNow = () => Date.now() + clockOffset;
  function syncClock(serverTime, sentAt) {
    if (typeof serverTime !== "number") return;
    const receivedAt = Date.now();
    clockOffset = serverTime - (sentAt + receivedAt) / 2;  // assume the reply took half the round trip
    try { localStorage.setItem(OFFSET_KEY, String(Math.round(clockOffset))); } catch (e) { /* ignore */ }
  }

  // A scheduled alert is started and stopped here, every second, so it is on
  // time even between polls or while offline. Older payloads only had "alert".
  let alertCfg = null;

  // Alert sound. Silent in the admin preview. Browsers block audio until the
  // page gets a click or key press, so say so on screen well before it matters.
  let soundCfg = null;
  let soundKey = "";
  const soundNote = document.querySelector(".d-sound-blocked");
  const player = !cfg.preview && window.NBAlertSound?.supported
    ? window.NBAlertSound.createPlayer({
      onBlocked: () => { if (soundNote) soundNote.hidden = false; },
      onUnblocked: () => { if (soundNote) soundNote.hidden = true; },
    })
    : null;
  function syncSound(text) {
    if (!player) return;
    const key = text && soundCfg ? JSON.stringify([text, soundCfg]) : "";
    if (key === soundKey) return;
    soundKey = key;
    if (key) player.start(soundCfg); else player.stop();
  }
  if (player) {
    const unlock = () => player.unlock();
    ["pointerdown", "keydown", "touchstart"].forEach((t) => document.addEventListener(t, unlock, { passive: true }));
  }

  function applyAlert() {
    let text = "";
    if (alertCfg) {
      const now = serverNow();
      const started = alertCfg.starts == null || now >= alertCfg.starts;
      const ended = alertCfg.ends != null && now >= alertCfg.ends;
      if (started && !ended) text = alertCfg.text;
    }
    syncSound(text);
    if (!changed("alert", text)) return;
    screen.querySelector(".d-alert")?.remove();
    if (text) {
      const a = el("div", "d-alert"); const box = el("div", "box");
      box.append(el("div", "sign", "⚠"), el("div", "msg", text));
      a.append(box); screen.append(a);
    }
  }
  setInterval(applyAlert, 1000);

  function renderState(b) {
    alertCfg = b.alert_schedule !== undefined ? b.alert_schedule : (b.alert ? { text: b.alert } : null);
    const newSound = b.alert_sound || null;
    if (player && changed("sound", newSound)) {
      soundCfg = newSound;
      if (soundCfg) player.ready();  // shows the "click to allow sound" note if needed
      else if (soundNote) soundNote.hidden = true;
    }
    applyAlert();
    if (changed("active", b.active)) {
      screen.querySelector(".d-off")?.remove();
      if (!b.active) screen.append(el("div", "d-off", cfg.t.off));
    }
  }

  /* ---------------- data loop ---------------- */
  function render(data) {
    screen.querySelector(".d-loading")?.remove();
    renderChrome(data);
    renderLayout(data);
    renderTicker(data.board);
    renderState(data.board);
    version = data.version;
  }

  async function poll() {
    clearTimeout(pollTimer);
    let wait = cfg.pollSeconds;
    try {
      const url = cfg.api + "?v=" + encodeURIComponent(version || "") + (cfg.preview ? "&preview=1" : "");
      const sentAt = Date.now();
      const res = await fetch(url, { cache: "no-store" });
      // 401/403: the screen was locked (or its password changed) while open.
      // Reload so the browser shows the password page. 404: the address is gone.
      if (res.status === 401 || res.status === 403 || res.status === 404) { location.reload(); return; }
      if (!res.ok) throw new Error(res.status);
      const data = await res.json();
      syncClock(data.server_time, sentAt);
      document.body.classList.remove("is-offline");
      if (!cfg.preview) wait = data.poll_seconds || wait;
      if (!data.unchanged) {
        render(data);
        if (!cfg.preview) try { localStorage.setItem(CACHE_KEY, JSON.stringify(data)); } catch (e) { /* storage full */ }
      }
    } catch (e) {
      document.body.classList.add("is-offline");
      wait = Math.min(cfg.pollSeconds, 10);
    }
    pollTimer = setTimeout(poll, wait * 1000);
  }

  /* ---------------- start ---------------- */
  if (!cfg.preview) {
    try { const cached = JSON.parse(localStorage.getItem(CACHE_KEY)); if (cached) render(cached); } catch (e) { /* ignore */ }
    document.body.classList.add("kiosk");
    // Keep the screen awake where the browser allows it.
    const wake = () => navigator.wakeLock?.request("screen").catch(() => {});
    wake(); document.addEventListener("visibilitychange", () => { if (!document.hidden) wake(); });
    // Double-click (or Enter on a remote) toggles full screen.
    const fs = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.();
    document.addEventListener("dblclick", fs);
    document.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === "f") fs(); });
    const hint = document.querySelector(".d-hint");
    if (hint) setTimeout(() => { hint.style.opacity = 0; setTimeout(() => hint.remove(), 600); }, 6000);
    // Reload every 6 hours to pick up app updates and keep memory use low.
    setTimeout(() => { if (navigator.onLine) location.reload(); }, 6 * 3600 * 1000);
  } else {
    document.querySelector(".d-hint")?.remove();
  }
  poll();
})();
