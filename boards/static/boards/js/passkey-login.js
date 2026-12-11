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
  const report = (text) => {
    if (window.nbToast) window.nbToast(text, "error");
    else window.alert(text);
  };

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

  button.addEventListener("click", async (event) => {
    event.preventDefault();
    button.disabled = true;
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
      if (!(error && (error.name === "NotAllowedError" || error.name === "AbortError"))) {
        report(T.failed || "Could not sign in with a passkey. Use your password instead.");
      }
    }
  });
})();
