/* Sign-in and sign-up page behaviour: the "show password" button, the
   password strength meter and the rule checklist on the sign-up page.

   Progressive enhancement: every form still submits and validates without
   this file. The button is a <button type="button">, so it can never
   submit the form by accident.
*/
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const T = window.NB_AUTH_I18N || {};

  /* ---------- light, dark, or follow the device ---------- */
  // The head script set the theme before the first paint. This button steps
  // through the three choices and saves the one picked under the same name
  // the app uses, so the choice carries over to the app and back.
  const themeButton = $("[data-auth-theme]");
  if (themeButton) {
    const THEMES = ["light", "dark", "system"];
    const ICON_FOR = { light: "sun", dark: "moon", system: "laptop" };
    const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");
    const saved = () => {
      let pref = null;
      try { pref = localStorage.getItem("nb-theme"); } catch (err) { /* private mode */ }
      return THEMES.includes(pref) ? pref : "system";
    };
    const apply = (pref) => {
      const dark = pref === "dark" || (pref === "system" && darkQuery.matches);
      document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
      const label = `${T.theme || "Theme"}: ${T[pref] || pref}`;
      themeButton.setAttribute("aria-label", label);
      themeButton.setAttribute("title", label);
      $("use", themeButton).setAttribute("href", `#i-${ICON_FOR[pref]}`);
    };
    themeButton.addEventListener("click", () => {
      const next = THEMES[(THEMES.indexOf(saved()) + 1) % THEMES.length];
      try { localStorage.setItem("nb-theme", next); } catch (err) { /* private mode */ }
      apply(next);
    });
    darkQuery.addEventListener("change", () => { if (saved() === "system") apply("system"); });
    window.addEventListener("storage", (e) => { if (e.key === "nb-theme") apply(saved()); });
    apply(saved());
    themeButton.hidden = false;
  }

  /* ---------- show / hide password ---------- */
  $$("[data-pw-toggle]").forEach((button) => {
    const input = document.getElementById(button.dataset.pwToggle);
    if (!input) return;

    const show = $(`[data-pw-icon="show"]`, button);
    const hide = $(`[data-pw-icon="hide"]`, button);
    const set = (visible) => {
      input.type = visible ? "text" : "password";
      button.setAttribute("aria-pressed", visible ? "true" : "false");
      button.setAttribute("aria-label", visible ? (T.hide || "Hide password") : (T.show || "Show password"));
      button.setAttribute("title", visible ? (T.hide || "Hide password") : (T.show || "Show password"));
      if (show) show.hidden = visible;
      if (hide) hide.hidden = !visible;
    };

    set(false);
    button.addEventListener("click", () => {
      set(input.type === "password");
      // Keep the caret where the person left it.
      const end = input.value.length;
      input.focus();
      try { input.setSelectionRange(end, end); } catch (err) { /* not all types allow it */ }
    });
  });

  /* ---------- password strength ---------- */
  const meter = $("[data-pw-meter]");
  if (meter) {
    const bar = $(".pw-meter-bar", meter);
    const text = $(".pw-meter-text", meter);

    const LEVELS = [T.tooShort || "Too short", T.weak || "Weak", T.fair || "Fair", T.strong || "Strong"];

    const score = (value) => {
      if (!value) return 0;
      let points = 0;
      if (value.length >= 8) points += 1;
      if (value.length >= 12) points += 1;
      if (/[0-9]/.test(value)) points += 1;
      if (/[A-Z]/.test(value) && /[a-z]/.test(value)) points += 1;
      if (/[^A-Za-z0-9]/.test(value)) points += 1;
      // A long passphrase beats a short complicated one.
      if (value.length >= 16) points += 1;
      return Math.max(1, Math.min(3, Math.round((points / 6) * 3)));
    };

    const update = () => {
      const field = document.getElementById(meter.dataset.pwMeter);
      if (!field) return;
      const value = field.value;

      const level = score(value);
      meter.dataset.level = String(level);
      bar.style.width = (level / 3 * 100) + "%";
      // Nothing to say about an empty field.
      text.textContent = value ? LEVELS[level] : "";
    };

    const field = document.getElementById(meter.dataset.pwMeter);
    if (field) {
      field.addEventListener("input", update);
      update();
    }
  }

  /* ---------- do the two passwords match? ---------- */
  // The note element carries the data attributes itself, and doubles as the
  // place the message is written. It stays empty until there is something
  // worth saying: a blank form should not be cluttered with warnings.
  const note = $("[data-pw-match]");
  if (note) {
    const field = document.getElementById(note.dataset.pwMatch);
    const source = document.getElementById(note.dataset.pwMatchSource);
    const fieldWrap = field ? field.closest(".field") : null;
    if (field && source) {
      const update = () => {
        const bothFilled = field.value.length > 0 && source.value.length > 0;
        const same = bothFilled && field.value === source.value;
        if (!bothFilled) {
          note.textContent = "";
          note.classList.remove("ok");
          if (fieldWrap) fieldWrap.classList.remove("has-error");
          return;
        }
        note.textContent = same
          ? (T.match || "The two passwords match.")
          : (T.noMatch || "The two passwords do not match yet.");
        note.classList.toggle("ok", same);
        if (fieldWrap) fieldWrap.classList.toggle("has-error", !same);
      };
      field.addEventListener("input", update);
      source.addEventListener("input", update);
      update();
    }
  }

  /* ---------- the language menu ---------- */
  // A globe in the corner that opens a short list of languages. Without the
  // script the list stays hidden, so the globe button is the only way in —
  // but the form itself still works, which is what matters if the script
  // never arrives.
  const langToggle = $("[data-lang-toggle]");
  if (langToggle) {
    const list = document.getElementById(langToggle.getAttribute("aria-controls"));
    const close = () => {
      if (!list) return;
      list.hidden = true;
      langToggle.setAttribute("aria-expanded", "false");
    };
    const open = () => {
      if (!list) return;
      list.hidden = false;
      langToggle.setAttribute("aria-expanded", "true");
    };
    langToggle.addEventListener("click", (event) => {
      event.stopPropagation();
      if (list && list.hidden) open(); else close();
    });
    // Clicking anywhere else closes it.
    document.addEventListener("click", (event) => {
      if (list && !list.hidden && !list.contains(event.target) && event.target !== langToggle) close();
    });
    // So does the escape key.
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        close();
        langToggle.focus();
      }
    });
  }

  /* ---------- stop the double submit ---------- */
  $$("form[data-no-double-submit]").forEach((form) => {
    form.addEventListener("submit", () => {
      const button = $("button[type=submit]", form);
      if (button) {
        button.disabled = true;
        // If the browser blocks the submit (e.g. a validation error), give
        // the button back so the person can try again.
        setTimeout(() => { button.disabled = false; }, 8000);
      }
    });
  });
})();
