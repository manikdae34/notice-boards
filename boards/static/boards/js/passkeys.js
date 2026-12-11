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
        say("That did not work: " + (error && error.message ? error.message : "unknown error"), "error");
      }
    }
  });
})();
