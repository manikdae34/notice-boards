/* The preloader while the next page is on its way.

   It waits a moment before showing, so a quick page never flashes it. Links and
   forms are watched directly because Safari on iPhone has no beforeunload;
   beforeunload catches the rest, such as form.submit() called from a script.

   A download leaves this page where it is, so nothing would ever take the
   preloader away: give such a link data-no-preloader. */
(function () {
  "use strict";
  const root = document.documentElement;
  const DELAY_MS = 200;
  const GIVE_UP_MS = 15000;
  let showTimer = 0;
  let hideTimer = 0;
  let staying = false; // the last click was a download or opened another app

  function stop() {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    root.classList.remove("nb-leaving");
  }

  function start() {
    stop();
    showTimer = setTimeout(() => root.classList.add("nb-leaving"), DELAY_MS);
    hideTimer = setTimeout(stop, GIVE_UP_MS);
  }

  // On window, so that every other handler has had its chance to cancel.
  window.addEventListener("click", (e) => {
    const link = e.target.closest && e.target.closest("a[href]");
    if (!link) return;
    staying = link.hasAttribute("data-no-preloader") || link.hasAttribute("download")
      || !/^https?:$/.test(link.protocol);
    if (staying) { setTimeout(() => { staying = false; }, 1000); return; }
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (link.target && link.target !== "_self") return;
    // A link to a place on this same page.
    if (link.hash && link.href.split("#")[0] === location.href.split("#")[0]) return;
    start();
  });

  window.addEventListener("submit", (e) => {
    const form = e.target;
    const target = form.getAttribute("target");
    if (e.defaultPrevented || form.getAttribute("method") === "dialog" || (target && target !== "_self")) return;
    start();
  });

  window.addEventListener("beforeunload", (e) => {
    // Unsaved changes: the browser is asking, and the person may well stay.
    if (e.defaultPrevented) stop();
    else if (!staying) start();
  });

  // Back and forward can bring this page out of memory just as it was left.
  window.addEventListener("pageshow", (e) => { if (e.persisted) stop(); });
  window.addEventListener("keydown", (e) => { if (e.key === "Escape") stop(); });
})();
