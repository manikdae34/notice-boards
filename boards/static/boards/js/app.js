/* Notice Board admin behaviour. Plain JS, progressive enhancement:
   every form still works without it. */
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const T = window.NB_I18N || {};

  /* ---------- toasts ---------- */
  function toast(text, level = "success") {
    let box = $(".toasts");
    if (!box) { box = document.createElement("div"); box.className = "toasts"; document.body.append(box); }
    const el = document.createElement("div");
    el.className = "toast " + level;
    el.setAttribute("role", "status");
    el.innerHTML = '<div></div><button type="button">✕</button>';
    el.querySelector("button").setAttribute("aria-label", T.close || "Close");
    el.firstChild.textContent = text;
    box.append(el);
    autoHide(el);
  }
  function autoHide(el) {
    const close = () => { el.classList.add("hide"); setTimeout(() => el.remove(), 300); };
    el.querySelector("button")?.addEventListener("click", close);
    if (!el.classList.contains("error")) setTimeout(close, 5000);
  }
  $$(".toast").forEach(autoHide);
  window.nbToast = toast;

  /* ---------- sidebar: collapsible rail on desktop, drawer on phones ---------- */
  const root = document.documentElement;
  const shell = $(".shell");
  const sidebarToggle = $(".sidebar-toggle");
  const menuToggle = $(".menu-toggle");
  const backdrop = $(".sidebar-backdrop");
  const phone = window.matchMedia("(max-width: 900px)");
  const isCollapsed = () => root.classList.contains("sidebar-collapsed") && !phone.matches;

  // Tooltips for the icon rail. One fixed-position element, so the sidebar's
  // scrolling area can't clip it.
  const tip = document.createElement("div");
  tip.className = "nb-tip";
  tip.setAttribute("role", "tooltip");
  tip.id = "nb-tip";
  document.body.append(tip);
  let tipTarget = null;
  function showTip(el) {
    if (!isCollapsed() || !el.dataset.tip) return;
    tipTarget = el;
    tip.textContent = el.dataset.tip;
    const r = el.getBoundingClientRect();
    tip.style.left = (r.right + 12) + "px";
    tip.style.top = (r.top + r.height / 2 - tip.offsetHeight / 2) + "px";
    tip.classList.add("show");
    el.setAttribute("aria-describedby", "nb-tip");
  }
  function hideTip() {
    tip.classList.remove("show");
    if (tipTarget) tipTarget.removeAttribute("aria-describedby");
    tipTarget = null;
  }

  function syncSidebarLabels() {
    if (!sidebarToggle) return;
    const collapsed = root.classList.contains("sidebar-collapsed");
    const label = collapsed ? sidebarToggle.dataset.labelExpand : sidebarToggle.dataset.labelCollapse;
    sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
    sidebarToggle.setAttribute("aria-label", label);
    sidebarToggle.dataset.tip = label + " (Ctrl+B)";
  }
  function setCollapsed(collapsed, remember = true) {
    root.classList.toggle("sidebar-collapsed", collapsed);
    if (remember) {
      try { localStorage.setItem("nb-sidebar", collapsed ? "collapsed" : "expanded"); } catch (e) { /* private mode */ }
    }
    syncSidebarLabels();
    hideTip();
    // Let iframes and other layout-sensitive parts know the width changed.
    setTimeout(() => window.dispatchEvent(new Event("resize")), 250);
  }
  sidebarToggle?.addEventListener("click", () => setCollapsed(!root.classList.contains("sidebar-collapsed")));
  syncSidebarLabels();

  // Collapsed org switcher: expand the sidebar and focus the real select.
  $$("[data-expand-focus]").forEach((btn) => btn.addEventListener("click", () => {
    setCollapsed(false);
    setTimeout(() => {
      const el = $(btn.dataset.expandFocus);
      if (!el) return;
      el.focus();
      try { el.showPicker?.(); } catch (e) { /* not allowed everywhere */ }
    }, 240);
  }));

  // Phone drawer.
  const mainEl = $(".main");
  let drawerReturnFocus = null;
  function setDrawer(open) {
    if (!shell) return;
    if (open && !shell.classList.contains("nav-open")) drawerReturnFocus = document.activeElement;
    shell.classList.toggle("nav-open", open);
    menuToggle?.setAttribute("aria-expanded", String(open));
    // Keep keyboard focus inside the drawer, and take the page behind it out
    // of the tab order until it closes.
    if (mainEl) mainEl.inert = open;
    if (backdrop) {
      if (open) backdrop.hidden = false;
      else setTimeout(() => { if (!shell.classList.contains("nav-open")) backdrop.hidden = true; }, 220);
    }
    document.body.style.overflow = open ? "hidden" : "";
    if (open) setTimeout(() => $(".sidebar .nav-link.active, .sidebar .nav-link")?.focus(), 50);
    else if (drawerReturnFocus && drawerReturnFocus.focus && !shell.classList.contains("nav-open")) {
      drawerReturnFocus.focus();
      drawerReturnFocus = null;
    }
  }
  menuToggle?.addEventListener("click", () => setDrawer(!shell.classList.contains("nav-open")));
  backdrop?.addEventListener("click", () => setDrawer(false));
  $$(".sidebar a").forEach((a) => a.addEventListener("click", () => { if (phone.matches) setDrawer(false); }));
  phone.addEventListener("change", () => { setDrawer(false); hideTip(); });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && shell?.classList.contains("nav-open")) { setDrawer(false); menuToggle?.focus(); }
    // Keep Tab inside the phone drawer while it is open.
    if (e.key === "Tab" && shell?.classList.contains("nav-open")) {
      const focusable = [menuToggle, ...sidebarEl.querySelectorAll("a[href], button:not([disabled]), select, input, [tabindex]:not([tabindex='-1'])")]
        .filter((el) => el && el.getClientRects().length > 0);
      if (focusable.length) {
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        const outsideSidebar = !sidebarEl.contains(document.activeElement);
        if (e.shiftKey && (document.activeElement === first || outsideSidebar)) {
          e.preventDefault(); last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || outsideSidebar)) {
          e.preventDefault(); first.focus();
        }
      }
    }
    // Ctrl/Cmd+B toggles the sidebar, except while typing.
    const typing = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "b" && !typing && sidebarToggle) {
      e.preventDefault();
      if (phone.matches) setDrawer(!shell.classList.contains("nav-open"));
      else setCollapsed(!root.classList.contains("sidebar-collapsed"));
    }
  });

  const sidebarEl = $(".sidebar");
  sidebarEl?.addEventListener("mouseover", (e) => { const t = e.target.closest("[data-tip]"); if (t && t !== tipTarget) showTip(t); });
  sidebarEl?.addEventListener("mouseleave", hideTip);
  sidebarEl?.addEventListener("focusin", (e) => { const t = e.target.closest("[data-tip]"); if (t) showTip(t); });
  sidebarEl?.addEventListener("focusout", hideTip);
  $(".sidebar-nav")?.addEventListener("scroll", hideTip, { passive: true });

  /* ---------- theme: light, dark, or follow the device ---------- */
  // The inline head script already set data-theme before paint; this keeps it
  // in step with the switch, the device setting and other open tabs.
  const THEMES = ["light", "dark", "system"];
  const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");
  const themeSwitch = $(".theme-switch");
  const themeCompact = $(".theme-compact");
  const ICON_FOR = { light: "sun", dark: "moon", system: "laptop" };
  function savedTheme() {
    let pref = null;
    try { pref = localStorage.getItem("nb-theme"); } catch (e) { /* private mode */ }
    return THEMES.includes(pref) ? pref : "system";
  }
  function applyTheme(pref) {
    const dark = pref === "dark" || (pref === "system" && darkQuery.matches);
    const next = dark ? "dark" : "light";
    if (root.dataset.theme !== next) {
      // Swap colours in one step instead of animating every element.
      root.classList.add("no-transition");
      root.dataset.theme = next;
      requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("no-transition")));
    }
    if (!themeSwitch) return;
    $$("[data-theme-set]", themeSwitch).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeSet === pref)));
    if (themeCompact) {
      const label = $(`[data-theme-set="${pref}"]`, themeSwitch)?.getAttribute("aria-label") || pref;
      const text = `${themeSwitch.dataset.label}: ${label}`;
      themeCompact.dataset.tip = text;
      themeCompact.setAttribute("aria-label", text);
      $("use", themeCompact)?.setAttribute("href", `#i-${ICON_FOR[pref]}`);
      if (tipTarget === themeCompact) showTip(themeCompact);
    }
  }
  function setTheme(pref) {
    try { localStorage.setItem("nb-theme", pref); } catch (e) { /* private mode */ }
    applyTheme(pref);
  }
  if (themeSwitch) {
    themeSwitch.hidden = false;
    $$("[data-theme-set]", themeSwitch).forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.themeSet)));
    themeCompact?.addEventListener("click", () => setTheme(THEMES[(THEMES.indexOf(savedTheme()) + 1) % THEMES.length]));
  }
  darkQuery.addEventListener("change", () => { if (savedTheme() === "system") applyTheme("system"); });
  window.addEventListener("storage", (e) => { if (e.key === "nb-theme") applyTheme(savedTheme()); });
  applyTheme(savedTheme());

  /* ---------- Ctrl/⌘ K command palette ---------- */
  const command = $("#command-dialog");
  if (command) {
    const input = $("#command-input", command);
    const results = $("#command-results", command);
    const macLike = /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent);
    $$("[data-command-key]").forEach((k) => { k.textContent = macLike ? "⌘ K" : "Ctrl K"; });

    let focusBefore = null, timer = null, controller = null, items = [], active = -1, seq = 0;

    const iconFor = (name) => {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "icon icon-sm");
      svg.setAttribute("aria-hidden", "true");
      const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
      use.setAttribute("href", "#i-" + name);
      svg.append(use);
      return svg;
    };

    function setActive(index) {
      active = index;
      items.forEach((el, i) => {
        el.classList.toggle("active", i === index);
        el.setAttribute("aria-selected", String(i === index));
      });
      if (index >= 0 && items[index]) {
        input.setAttribute("aria-activedescendant", items[index].id);
        items[index].scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function render(groups, query) {
      results.replaceChildren();
      items = [];
      groups.forEach((group) => {
        if (!group.items || !group.items.length) return;
        const head = document.createElement("div");
        head.className = "command-group";
        head.textContent = group.label;
        results.append(head);
        group.items.forEach((item) => {
          const link = document.createElement("a");
          link.className = "command-item";
          link.href = item.url;
          link.setAttribute("role", "option");
          link.id = "command-option-" + items.length;
          link.append(iconFor(item.icon || "dashboard"));
          const label = document.createElement("span");
          label.className = "ci-label";
          label.textContent = item.label;
          link.append(label);
          if (item.meta) {
            const meta = document.createElement("span");
            meta.className = "ci-meta";
            meta.textContent = item.meta;
            link.append(meta);
          }
          const index = items.length;
          link.addEventListener("mousemove", () => { if (active !== index) setActive(index); });
          items.push(link);
          results.append(link);
        });
      });
      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "command-empty";
        empty.textContent = T.searchEmpty || "No results";
        results.append(empty);
      }
      setActive(-1);
    }

    function load(query) {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const n = ++seq;
        controller?.abort();
        controller = new AbortController();
        try {
          const response = await fetch(command.dataset.url + "?q=" + encodeURIComponent(query), {
            signal: controller.signal, cache: "no-store", headers: { "X-Requested-With": "fetch" }
          });
          if (!response.ok) throw new Error("HTTP " + response.status);
          const data = await response.json();
          if (n === seq) render(data.groups || [], query);
        } catch (err) {
          if (err.name !== "AbortError" && n === seq) {
            results.replaceChildren();
            const message = document.createElement("div");
            message.className = "command-empty";
            message.textContent = T.searchFailed || "Search failed. Try again.";
            results.append(message);
            items = [];
            setActive(-1);
          }
        }
      }, 130);
    }

    function closeCommand() { if (command.open) command.close(); }

    function openCommand() {
      if (command.open) return;
      focusBefore = document.activeElement;
      command.showModal();
      input.value = "";
      render([], "");
      load("");
      if (shell?.classList.contains("nav-open")) setDrawer(false);
      setTimeout(() => input.focus(), 0);
    }

    $$("[data-command-open]").forEach((btn) => btn.addEventListener("click", openCommand));
    command.addEventListener("close", () => {
      controller?.abort();
      if (focusBefore?.focus) focusBefore.focus();
      focusBefore = null;
      setActive(-1);
    });

    input.addEventListener("input", () => load(input.value.trim()));
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (items.length) setActive((active + 1) % items.length);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (items.length) setActive((active - 1 + items.length) % items.length);
      } else if (e.key === "Enter" && items.length) {
        e.preventDefault();
        (items[active] || items[0]).click();
      }
    });

    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        command.open ? closeCommand() : openCommand();
      }
    });
  }

  /* ---------- confirm dialog for destructive forms ---------- */
  const confirmDialog = $("#confirm-dialog");
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (!form.dataset.confirm || form.dataset.confirmed) return;
    e.preventDefault();
    if (!confirmDialog) { if (window.confirm(form.dataset.confirm)) { form.dataset.confirmed = "1"; form.submit(); } return; }
    $("#confirm-text").textContent = form.dataset.confirm;
    const ok = $("#confirm-ok");
    ok.textContent = form.dataset.confirmButton || T.delete || "Delete";
    confirmDialog.showModal();
    ok.onclick = () => { confirmDialog.close(); form.dataset.confirmed = "1"; form.submit(); };
  });
  $$("[data-close-dialog]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
  $$("[data-open-dialog]").forEach((b) => b.addEventListener("click", () => $(b.dataset.openDialog).showModal()));
  // Clicking the backdrop closes a dialog. The photo cropper runs its own
  // bookkeeping on close (it puts back the picture staged before), so it is
  // left alone here.
  $$("dialog:not([data-photo-dialog])").forEach((d) => d.addEventListener("click", (e) => { if (e.target === d) d.close(); }));

  /* ---------- copy to clipboard ---------- */
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy]");
    if (!btn) return;
    try { await navigator.clipboard.writeText(btn.dataset.copy); toast(T.copied || "Link copied"); }
    catch { window.prompt(T.copyManual || "Copy this link:", btn.dataset.copy); }
  });

  /* ---------- toggles that reveal related fields ---------- */
  $$("[data-reveal]").forEach((input) => {
    const target = document.getElementById(input.dataset.reveal);
    const sync = () => { if (target) target.hidden = !input.checked; };
    // A radio only fires "change" when it gets selected, so listen to its whole group.
    const group = input.type === "radio" && input.form
      ? $$(`input[type=radio][name="${input.name}"]`, input.form) : [input];
    group.forEach((r) => r.addEventListener("change", sync)); sync();
  });

  /* ---------- notice set: show only the settings the mode uses ----------
     A slideshow needs seconds and a transition; a scroll needs a speed. The
     others stay in the page (hidden) so a re-shown form keeps its values. */
  const modeSelect = $("select[name=mode]");
  if (modeSelect) {
    const rows = $$("[data-mode]");
    const syncMode = () => {
      const mode = modeSelect.value;
      rows.forEach((row) => { row.hidden = !row.dataset.mode.split(" ").includes(mode); });
    };
    modeSelect.addEventListener("change", syncMode);
    syncMode();
  }

  /* ---------- alert sound on the board form ---------- */
  const soundBox = $("[data-alert-sound]");
  if (soundBox) {
    const tone = $("select[name=alert_sound]", soundBox);
    const volume = $("input[name=alert_volume]", soundBox);
    const out = $("[data-volume-out]", soundBox);
    const testBtn = $("[data-sound-test]", soundBox);
    const testLabel = testBtn?.innerHTML;
    let player = null;
    const sync = () => {
      const on = tone && tone.value !== "none";
      $$("[data-sound-options]", soundBox).forEach((n) => { n.hidden = !on; });
      if (out && volume) out.textContent = volume.value + "%";
    };
    tone?.addEventListener("change", sync);
    volume?.addEventListener("input", sync);
    sync();
    testBtn?.addEventListener("click", async () => {
      if (!window.NBAlertSound?.supported) return;
      player = player || window.NBAlertSound.createPlayer();
      const played = await player.test(tone.value, Number(volume.value));
      // The click itself should unlock audio; if the browser still refuses, say so.
      testBtn.innerHTML = played ? testLabel : testBtn.dataset.labelBlocked;
    });
  }

  /* ---------- warn before leaving with unsaved changes ---------- */
  $$("form[data-dirty-guard]").forEach((form) => {
    form.isDirty = false;
    const mark = () => { form.isDirty = true; };
    form.addEventListener("input", mark);
    form.addEventListener("change", mark);
    form.addEventListener("submit", () => { form.isDirty = false; });
    window.addEventListener("beforeunload", (e) => { if (form.isDirty) { e.preventDefault(); e.returnValue = ""; } });
    window.nbDirtyForm = form;
  });

  /* ---------- board editor: layout picker drives zone rows + preview ---------- */
  const picker = $("[data-layout-picker]");
  if (picker) {
    const counts = JSON.parse($("#zone-counts").textContent);
    const preview = $("#layout-preview");
    const syncZones = () => {
      const checked = $("input[name=layout]:checked", picker);
      if (!checked) return;
      const n = counts[checked.value];
      $$("[data-zone-row]").forEach((row) => { row.hidden = Number(row.dataset.zoneRow) >= n; });
      const opt = checked.closest(".layout-option").querySelector(".mini-layout");
      if (preview && opt) { preview.setAttribute("style", opt.getAttribute("style")); preview.innerHTML = opt.innerHTML; fillPreviewNames(); }
    };
    const fillPreviewNames = () => {
      if (!preview) return;
      $$("div", preview).forEach((cell, i) => {
        const sel = $(`select[name=zone_${i}]`);
        const label = sel && sel.value ? sel.options[sel.selectedIndex].text : "";
        cell.textContent = label ? `${cell.dataset.letter} · ${label}` : cell.dataset.letter;
        cell.classList.toggle("filled", !!label);
      });
    };
    picker.addEventListener("change", syncZones);
    $$("select[name^=zone_]").forEach((s) => s.addEventListener("change", fillPreviewNames));
    syncZones();
  }

  /* ---------- orientation switch for the live preview ---------- */
  const orientation = $("select[name=orientation]");
  if (orientation) {
    const sync = () => $("#layout-preview")?.classList.toggle("portrait", orientation.value === "portrait");
    orientation.addEventListener("change", sync); sync();
  }

  /* ---------- notice set items: drag to reorder, remove, schedule ---------- */
  const list = $("[data-sortable]");
  if (list) {
    let dragged = null;
    const renumber = () => $$(".item", list).forEach((item, i) => {
      const order = $("input[data-order]", item); if (order) order.value = i;
      const num = $(".item-num", item); if (num) num.textContent = i + 1;
    });
    $$(".item", list).forEach((item) => {
      const grip = $(".grip", item);
      grip.addEventListener("mousedown", () => { item.draggable = true; });
      grip.addEventListener("touchstart", () => { item.draggable = true; }, { passive: true });
      item.addEventListener("dragstart", (e) => { dragged = item; item.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
      item.addEventListener("dragend", () => {
        item.classList.remove("dragging"); item.draggable = false;
        $$(".drop-before", list).forEach((x) => x.classList.remove("drop-before"));
        renumber(); window.nbDirtyForm?.dispatchEvent(new Event("change"));
      });
      item.addEventListener("dragover", (e) => {
        if (!dragged || dragged === item) return;
        e.preventDefault();
        const rect = item.getBoundingClientRect();
        const after = e.clientY > rect.top + rect.height / 2;
        list.insertBefore(dragged, after ? item.nextSibling : item);
      });
      // Keyboard alternative to dragging.
      $$("[data-move]", item).forEach((btn) => btn.addEventListener("click", () => {
        if (btn.dataset.move === "up" && item.previousElementSibling) list.insertBefore(item, item.previousElementSibling);
        if (btn.dataset.move === "down" && item.nextElementSibling) list.insertBefore(item.nextElementSibling, item);
        renumber(); btn.focus(); window.nbDirtyForm?.dispatchEvent(new Event("change"));
      }));
      const del = $("input[name$='-DELETE']", item);
      $("[data-remove]", item)?.addEventListener("click", (e) => {
        del.checked = !del.checked;
        item.classList.toggle("removed", del.checked);
        e.currentTarget.title = del.checked ? (T.undo || "Undo") : (T.remove || "Remove");
        e.currentTarget.classList.toggle("btn-danger", !del.checked);
        window.nbDirtyForm?.dispatchEvent(new Event("change"));
      });
      $("[data-schedule]", item)?.addEventListener("click", () => item.classList.toggle("show-schedule"));
    });
  }

  /* ---------- content picker dialog: search, filter, count ---------- */
  const pickerDialog = $("#picker");
  if (pickerDialog) {
    const search = $("#picker-search");
    let kind = "";
    const apply = () => {
      const q = search.value.trim().toLowerCase();
      $$(".pick", pickerDialog).forEach((p) => {
        p.hidden = (q && !p.dataset.name.includes(q)) || (kind && p.dataset.kind !== kind);
      });
    };
    search.addEventListener("input", apply);
    $$("[data-pick-kind]", pickerDialog).forEach((chip) => chip.addEventListener("click", () => {
      kind = chip.dataset.pickKind;
      $$("[data-pick-kind]", pickerDialog).forEach((c) => c.classList.toggle("on", c === chip));
      apply();
    }));
    const count = $("#picker-count");
    const submit = $("#picker-submit");
    pickerDialog.addEventListener("change", () => {
      const n = $$(".pick input:checked", pickerDialog).length;
      count.textContent = n;
      submit.disabled = n === 0;
    });
    // Adding items reloads the page: save unsaved edits to the set first.
    $("#picker-form")?.addEventListener("submit", (e) => {
      if (window.nbDirtyForm?.isDirty) {
        e.preventDefault();
        toast(T.saveFirst || "Save your changes first, then add more contents.", "warning");
        pickerDialog.close();
      }
    });
  }

  /* ---------- library: drag & drop upload with progress ---------- */
  const drop = $("[data-dropzone]");
  if (drop) {
    const form = drop.closest("form");
    const input = $("input[type=file]", form);
    const bar = $("#upload-progress");
    const status = $("#upload-status");
    const send = (files) => {
      if (!files.length) return;
      const data = new FormData(form);
      data.delete("files");
      Array.from(files).forEach((f) => data.append("files", f));
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action);
      xhr.setRequestHeader("X-Requested-With", "fetch");
      bar.hidden = false; status.textContent = (T.uploading || "Uploading") + ` ${files.length}…`;
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstElementChild.style.width = (e.loaded / e.total * 100) + "%"; };
      xhr.onload = () => {
        let res = {};
        try { res = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
        if (xhr.status === 200 && res.ok) { status.textContent = res.message; window.location.reload(); }
        else { bar.hidden = true; status.textContent = ""; (res.errors || [T.uploadFailed || "Upload failed"]).forEach((m) => toast(m, "error")); }
      };
      xhr.onerror = () => { bar.hidden = true; status.textContent = ""; toast(T.uploadFailed || "Upload failed", "error"); };
      xhr.send(data);
    };
    drop.addEventListener("click", () => input.click());
    drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
    input.addEventListener("change", () => send(input.files));
    ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("drag"); }));
    drop.addEventListener("drop", (e) => send(e.dataTransfer.files));
  }

  /* ---------- library: bulk selection ---------- */
  const bulk = $("#bulk-bar");
  if (bulk) {
    const sync = () => {
      const n = $$(".media-select:checked").length;
      bulk.hidden = n === 0;
      $("#bulk-count").textContent = n;
    };
    document.addEventListener("change", (e) => { if (e.target.classList.contains("media-select")) sync(); });
    $("#bulk-clear")?.addEventListener("click", () => { $$(".media-select").forEach((c) => { c.checked = false; }); sync(); });
  }

  /* ---------- text notice: live preview ---------- */
  const textInput = $("#id_text");
  const textPreview = $("#text-preview");
  if (textInput && textPreview) {
    const size = $("#id_text_size");
    const sizeOut = $("#text-size-out");
    const update = () => {
      textPreview.textContent = textInput.value || "…";
      const align = $("input[name=text_align]:checked, select[name=text_align]");
      textPreview.style.textAlign = align ? align.value : "center";
      textPreview.style.fontSize = (size ? size.value / 100 : 1) * 1.15 + "rem";
      if (sizeOut && size) sizeOut.textContent = size.value + "%";
    };
    document.addEventListener("input", update); document.addEventListener("change", update); update();
  }

  /* ---------- settings: live header preview + logo previews ---------- */
  const headerPreview = $("#header-preview");
  if (headerPreview) {
    const map = { header_bg: ["[data-hp=header]", "background"], header_fg: ["[data-hp=header]", "color"],
      headline_bg: ["[data-hp=headline]", "background"], headline_fg: ["[data-hp=headline]", "color"],
      ticker_bg: ["[data-hp=ticker]", "background"], ticker_fg: ["[data-hp=ticker]", "color"],
      screen_bg: ["[data-hp=screen]", "background"], screen_bg_light: ["[data-hp=screen-light]", "background"] };
    const update = () => Object.entries(map).forEach(([name, [sel, prop]]) => {
      const input = $(`[name=${name}]`); const el = $(sel, headerPreview);
      if (input && el) el.style[prop] = input.value;
    });
    document.addEventListener("input", update); update();
    $("#id_name")?.addEventListener("input", (e) => { $("[data-hp=name]").textContent = e.target.value; });
    $("#id_alt_name")?.addEventListener("input", (e) => { $("[data-hp=alt]").textContent = e.target.value; });
  }
  $$("input[type=file][data-preview]").forEach((input) => input.addEventListener("change", () => {
    const img = document.getElementById(input.dataset.preview);
    if (img && input.files[0]) { img.src = URL.createObjectURL(input.files[0]); img.hidden = false; }
  }));

  /* ---------- dashboard: live screen status ---------- */
  const live = $("[data-dashboard-live]");
  if (live) {
    let busy = false, last = 0;
    const paint = (data) => {
      (data.boards || []).forEach((board) => {
        const row = document.querySelector(`[data-board-id="${board.id}"]`);
        if (!row) return;
        const badge = $(".js-board-badge", row);
        if (badge) {
          badge.className = "badge js-board-badge" + (board.state === "online" ? " badge-success" : "");
          badge.replaceChildren();
          if (board.dot || board.state === "offline") {
            const dot = document.createElement("span");
            dot.className = board.dot ? "dot on" : "dot";
            badge.append(dot, document.createTextNode(" "));
          }
          badge.append(document.createTextNode(board.label));
        }
        const seen = $(".js-board-seen", row);
        if (seen) seen.textContent = board.seen;
      });
      const count = $("[data-online-count]");
      if (count) count.textContent = data.online_count;
    };
    const refresh = async () => {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const response = await fetch(live.dataset.url, {
          cache: "no-store", headers: { "X-Requested-With": "fetch" }
        });
        if (response.ok) paint(await response.json());
      } catch (err) { /* keep the last good status */ }
      finally { busy = false; last = Date.now(); }
    };
    // Poll while visible; a background tab catches up as soon as it returns.
    setInterval(refresh, 30000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && Date.now() - last > 30000) refresh();
    });
  }

  /* ---------- status band: the clock in the strip along the bottom ---------- */
  const clock = $("[data-status-clock]");
  if (clock) {
    const pad = (n) => (n < 10 ? "0" : "") + n;
    const tick = () => {
      const now = new Date();
      clock.textContent = pad(now.getHours()) + ":" + pad(now.getMinutes());
      clock.setAttribute("datetime", now.toISOString());
    };
    tick();
    // Once a minute is enough: the clock shows the hour and the minute, so a
    // faster tick would only repaint the same text.
    setInterval(tick, 30000);
  }
})();

/* Re-open a dialog after a failed submit so the errors are visible. */
document.querySelectorAll("dialog[data-open-on-load]").forEach((d) => d.showModal());
