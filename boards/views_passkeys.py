"""Passkeys: adding one from My account and removing one again.

The WebAuthn ceremony is allauth's and ``fido2``'s — the browser makes the key
and signs the challenge, and allauth checks the signature. This module only
supplies the two things the app does differently from allauth's bare pages:

* **Add** re-checks the password first. A stolen, already-open session must not
  be able to attach a key to the account, so the passkey ceremony is not
  offered until the password has been confirmed in this visit.
* **Remove** deletes the authenticator and says so.

Passkeys work on an HTTPS origin or on ``localhost``; browsers refuse them on
any other plain-http address.
"""

from allauth.account.internal.flows.reauthentication import (
    is_reauthentication_required,
    reauthenticate_by_password,
)
from allauth.mfa.models import Authenticator
from allauth.mfa.webauthn.forms import AddWebAuthnForm
from allauth.mfa.webauthn.internal import auth as webauthn_auth
from allauth.mfa.webauthn.internal import flows as webauthn_flows
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .activation import is_activated


def passkeys_of(user):
    return (Authenticator.objects.filter(user=user, type=Authenticator.Type.WEBAUTHN)
            .order_by("-created_at"))


def _allowed(request):
    """A passkey may only be added once the address is proved."""
    return is_activated(request.user)


@login_required
def passkey_add(request):
    """List the person's passkeys, and add one.

    GET  : the list, plus either the password box or the "Add" button, depending
           on whether the password has been confirmed in this visit.
    POST : ``confirm_password`` checks the password; ``register`` is the
           browser's finished credential.
    """
    if not _allowed(request):
        messages.error(request, _("Activate your account before adding a passkey."))
        return redirect("account")

    password_error = ""
    creation_options = None
    ready = not is_reauthentication_required(request, app="allauth.mfa")

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "confirm_password":
            if request.user.check_password(request.POST.get("password", "")):
                reauthenticate_by_password(request)
                return redirect("passkey_add")
            password_error = _("That password is not right.")

        elif action == "register":
            form = AddWebAuthnForm(request.POST, user=request.user)
            if form.is_valid():
                webauthn_flows.add_authenticator(
                    request, name=form.cleaned_data["name"],
                    credential=form.cleaned_data["credential"])
                messages.success(request, _("Passkey added. Next time you can sign in with it."))
                return redirect("passkey_add")
            messages.error(request, _("That passkey did not check out. Please try again."))

    if ready:
        # The challenge for the browser's create() call. It is kept in the
        # session, so the answer can be checked when the credential comes back.
        creation_options = webauthn_auth.begin_registration(request.user, passwordless=True)

    return render(request, "boards/passkeys.html", {
        "passkeys": passkeys_of(request.user),
        "ready": ready,
        "password_error": password_error,
        "creation_options": creation_options,
    })


@login_required
@require_POST
def passkey_remove(request, pk):
    authenticator = get_object_or_404(
        Authenticator, pk=pk, user=request.user, type=Authenticator.Type.WEBAUTHN)
    authenticator.delete()
    messages.success(request, _("Passkey removed. That device can no longer sign in on its own."))
    return redirect("passkey_add")
