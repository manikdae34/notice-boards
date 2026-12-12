/* Add a passkey from My account.

   The browser makes the key with navigator.credentials.create(); allauth's
   bundled webauthn-json.js turns the options to and from the JSON the server
   expects. This file only wires the button to that call and posts the result,
   so there is no hand-written WebAuthn encoding to get wrong.

   When the browser cannot do passkeys at all (an older browser, or a site that
   is not on https or localhost), the button says so instead of failing with a
   raw exception. */
(function () {
  "use strict";

  const button = document.getElementById("passkey-create");
  const status = document.getElementById("passkey-status");
  const form = document.getElementById("passkey-form");
  const nameInput = document.getElementById("id_passkey_name");
  const formName = document.getElementById("passkey-form-name");
  const formCredential = document.getElementById("passkey-form-credential");
  const optionsEl = document.getElementById("passkey-creation-options");
  if (!button || !status || !form || !optionsEl) return;

  const say = (text, kind) => {
    status.textContent = text;
    status.style.color = kind === "error" ? "var(--danger)" : kind === "ok" ? "var(--success)" : "";
  };

  const supported = window.isSecureContext && window.PublicKeyCredential
    && typeof navigator.credentials?.create === "function" && window.webauthnJSON;
  if (!supported) {
    button.disabled = true;
    say(window.isSecureContext
      ? "This browser cannot make a passkey. Try a recent Chrome, Edge, Firefox or Safari."
      : "Passkeys need this site to be reached over HTTPS (or on localhost).", "error");
    return;
  }

  // Say what went wrong, in words the person can act on. The browser's own
  // wording ("This is an invalid domain") does not say which address is the
  // problem or why.
  function why(error) {
    const message = (error && error.message) || "";
    if (error && error.name === "SecurityError") {
      return "This address cannot be used for a passkey. Browsers only allow a "
        + "passkey on a site with a proper address (not a bare IP number) — "
        + "try https, or localhost while developing.";
    }
    if (message.toLowerCase().includes("invalid domain")) {
      return "This address cannot be used for a passkey. Browsers only allow a "
        + "passkey on a site with a proper address (not a bare IP number) — "
        + "try https, or localhost while developing.";
    }
    if (error && error.name === "NotSupportedError") {
      return "This browser cannot make a passkey. Try a recent Chrome, Edge, Firefox or Safari.";
    }
    return "That did not work: " + (message || "unknown error");
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    say("Waiting for your fingerprint, face or screen lock…");
    try {
      // The options are already in the shape webauthnJSON.create() expects:
      // { publicKey: { challenge, user, ... } }, written by the server.
      const options = JSON.parse(optionsEl.textContent);
      const credential = await window.webauthnJSON.create(options);
      formCredential.value = JSON.stringify(credential);
      formName.value = (nameInput && nameInput.value.trim()) || "This device";
      form.submit();
    } catch (error) {
      button.disabled = false;
      // A cancelled prompt is a normal thing to do, not an error to shout about.
      if (error && (error.name === "NotAllowedError" || error.name === "AbortError")) {
        say("Cancelled. Nothing was changed.", "");
      } else {
        say(why(error), "error");
      }
    }
  });
})();
