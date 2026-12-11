"""Activating an account by email link or by code.

A self-registered account is not usable until its email address is proved.
The person gets a six-digit code and a link by email; either one will do.

Every page here gives the same answer whatever really happened, so the pages
cannot be used to find out whether an address has an account. The resend
throttle is checked before the account is even looked up, for the same
reason.
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .activation import (ACTIVATION_FAILED_KEY, ACTIVATION_SESSION_KEY, ALREADY, EXPIRED, LOCKED,
                         OK, WRONG, activate, check_code, get_activation, is_activated, issue_code,
                         read_activation_token)
from .forms import ActivateForm, ResendActivationForm
from .models import AccountActivation
from .notifications import send_activation_email

logger = logging.getLogger(__name__)


def _over_limit(key, limit, window):
    """Count one hit for ``key``; True once it went past ``limit`` within ``window`` seconds."""
    cache.add(key, 0, window)
    try:
        hits = cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)
        hits = 1
    return hits > limit


def _mask_email(email):
    """Hide most of an address, so a shared screen does not show all of it."""
    if not email or "@" not in email:
        return ""
    local, _, domain = email.partition("@")
    if len(local) <= 2:
        shown = local[:1]
    else:
        shown = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{shown}@{domain}"


def _find_user(email):
    """The account using this address, or None. Case does not matter."""
    email = (email or "").strip()
    if not email:
        return None
    return get_user_model().objects.filter(email__iexact=email).first()


def _remember_email(request, email):
    request.session[ACTIVATION_SESSION_KEY] = email
    request.session.pop(ACTIVATION_FAILED_KEY, None)


def activate_page(request):
    """Type in the six-digit code. Open to everybody: the person cannot sign
    in yet, so there is nothing to protect here."""
    initial_email = ""
    if request.user.is_authenticated:
        initial_email = request.user.email
    if not initial_email:
        initial_email = request.session.get(ACTIVATION_SESSION_KEY, "") or request.GET.get("email", "")

    form = ActivateForm(request.POST or None, initial={"email": initial_email})
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        user = _find_user(email)
        if user is None:
            # Say nothing about whether the address has an account.
            form.add_error("email", _("That code is not right."))
        else:
            result = check_code(user, form.cleaned_data["code"])
            if result == OK:
                activate(user)
                return redirect("activation_done")
            if result == ALREADY:
                return redirect("activation_done")
            if result == WRONG:
                row = get_activation(user)
                left = max(0, settings.ACTIVATION_MAX_ATTEMPTS - (row.attempts_used if row else 0))
                message = (_("That code is not right. %(left)d tries left.") % {"left": left})
                form.add_error("code", message)
            elif result == LOCKED:
                form.add_error("code", _("Too many wrong codes. Ask for a new one."))
            elif result == EXPIRED:
                form.add_error("code", _("That code has expired. Ask for a new one."))
            else:
                form.add_error("code", _("We have no code for that address. Ask for a new one."))

    return render(request, "boards/activate.html", {"form": form})


def activation_sent(request):
    """The page that says "check your email"."""
    email = request.session.get(ACTIVATION_SESSION_KEY, "")
    failed = request.session.get(ACTIVATION_FAILED_KEY, False)
    return render(request, "boards/activation_sent.html", {
        "email": _mask_email(email),
        "resend_form": ResendActivationForm(initial={"email": email}),
        "send_failed": failed,
    })


@require_POST
def activation_resend(request):
    """Ask for a new code. Always ends at the same page, whatever happened."""
    form = ResendActivationForm(request.POST or None)
    email = ""
    if form.is_valid():
        email = form.cleaned_data["email"].strip()

    window = settings.ACTIVATION_THROTTLE_WINDOW
    ip = request.META.get("REMOTE_ADDR", "")
    # The counters are checked before the account is looked up, so a stranger
    # cannot learn whether an address has one. Each key is counted exactly
    # once, so both are evaluated before either is tested.
    email_blocked = _over_limit(f"activation:email:{email.lower()}", settings.ACTIVATION_MAX_PER_EMAIL, window)
    ip_blocked = _over_limit(f"activation:ip:{ip}", settings.ACTIVATION_MAX_PER_IP, window)
    if email_blocked or ip_blocked:
        logger.warning("Activation resend throttled (ip=%s, email=%s)", ip, email)
        return redirect("activation_sent")

    user = _find_user(email)
    if user is None or is_activated(user):
        # Nothing to do, and nothing to say about it either way.
        _remember_email(request, email)
        return redirect("activation_sent")

    row, code = issue_code(user)
    try:
        send_activation_email(user, code, request)
        _remember_email(request, email)
    except Exception:
        # The account and the new code are kept, so the person can try again.
        logger.exception("Could not send the activation email to %s", email)
        request.session[ACTIVATION_SESSION_KEY] = email
        request.session[ACTIVATION_FAILED_KEY] = True
    return redirect("activation_sent")


def activate_link(request, token):
    """Activate straight from the link in the email."""
    payload = read_activation_token(token)
    row = _row_from_token(payload)
    if row is None:
        return render(request, "boards/activation_invalid.html", {"reason": "expired"}, status=400)
    activate(row.user)
    return redirect("activation_done")


def _row_from_token(payload):
    """The activation row a link points at, or None if the link is stale.

    The nonce has to match the one on the row: asking for a new code gives a
    new nonce, which makes every link sent before that one useless.
    """
    if not payload:
        return None
    row = AccountActivation.objects.filter(user_id=payload.get("uid")).first()
    if row is None or row.activated_at is not None:
        return None
    nonce = payload.get("nonce")
    if not nonce or not row.link_nonce or nonce != row.link_nonce:
        return None
    return row


def activation_done(request):
    """The account is active now. The person can sign in."""
    return render(request, "boards/activation_done.html")
