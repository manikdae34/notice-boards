/* Sign in with a passkey, from the sign-in page.

   The button asks the server for a challenge (allauth's login view answers a
   GET with JSON), lets the browser sign it with navigator.credentials.get(),
   and posts the result. allauth checks the signature and logs the person in,
   so none of the crypto is written here.

   The button lives inside the sign-in form, and a <form> cannot be nested
   inside another one, so the passkey post is made from a small form built
   here and appended to the page — never nested. */
(function () {
  "use strict";

  const button = document.getElementById("passkey-login");
  if (!button) return;

  const T = window.NB_PASSKEY_I18N || {};

  // The sign-in page has no toast area of its own, so the message is shown
  // under the button row. A toast is used when the page has one.
  //
  // The note goes after the list of buttons, not inside it: the list is a
  // flex row, and a paragraph inside one of its items would make that item
  // wider than the rest and break the row apart.
  const note = document.createElement("p");
  note.className = "small";
  note.setAttribute("role", "status");
  note.hidden = true;
  note.style.textAlign = "center";
  note.style.color = "var(--danger)";
  const row = button.closest(".social-list");
  (row ? row.parentNode : button.parentNode).append(note);

  function report(text) {
    if (window.nbToast) {
      window.nbToast(text, "error");
      return;
    }
    note.textContent = text;
    note.hidden = false;
  }

  const supported = window.isSecureContext && window.PublicKeyCredential
    && typeof navigator.credentials?.get === "function" && window.webauthnJSON;
  if (!supported) {
    button.disabled = true;
    button.title = window.isSecureContext
      ? (T.unsupported || "This browser cannot use a passkey. Sign in with your password.")
      : (T.insecure || "Passkeys need HTTPS, or localhost, to work.");
    return;
  }

  // A form of our own, sharing the page's CSRF token. Built once and reused.
  function buildForm() {
    const form = document.createElement("form");
    form.method = "post";
    form.action = button.dataset.action;
    form.hidden = true;
    const csrf = document.createElement("input");
    csrf.type = "hidden"; csrf.name = "csrfmiddlewaretoken"; csrf.value = button.dataset.csrf;
    const credential = document.createElement("input");
    credential.type = "hidden"; credential.name = "credential";
    const next = document.createElement("input");
    next.type = "hidden"; next.name = "next"; next.value = button.dataset.next || "";
    form.append(csrf, credential, next);
    document.body.append(form);
    return { form, credential };
  }

  // Say what went wrong, in words the person can act on.
  //
  // The browser refuses a passkey in a few situations, and each has its own
  // cause. "Something went wrong" helps nobody, so each is named.
  function why(error) {
    switch (error && error.name) {
      case "NotAllowedError":
        // Also covers the person dismissing the prompt, which is not a fault.
        return null;
      case "AbortError":
        return null;
      case "InvalidStateError":
        // The credential is already registered on this device.
        return T.alreadyAdded || "That passkey is already on this device.";
      case "SecurityError":
        // The page's address is not one a passkey may be used from.
        return T.insecure || "Passkeys need HTTPS, or localhost, to work.";
      case "NotSupportedError":
        return T.unsupported || "This browser cannot use a passkey. Sign in with your password.";
      case "UnknownError":
        return T.unknown || "The browser could not use the passkey. Sign in with your password.";
      default:
        return T.failed || "Could not sign in with a passkey. Use your password instead.";
    }
  }

  button.addEventListener("click", async (event) => {
    event.preventDefault();
    button.disabled = true;
    note.hidden = true;
    try {
      const response = await fetch(button.dataset.action, {
        method: "GET", headers: { Accept: "application/json" }, credentials: "same-origin",
      });
      if (!response.ok) throw new Error("server");
      const data = await response.json();
      const credential = await window.webauthnJSON.get(data.request_options);
      const { form, credential: field } = buildForm();
      field.value = JSON.stringify(credential);
      form.submit();
    } catch (error) {
      button.disabled = false;
      // Cancelling the browser prompt is normal, so it is not reported as a fault.
      const message = why(error);
      if (message) report(message);
    }
  });
})();
