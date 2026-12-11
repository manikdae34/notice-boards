"""Email activation for accounts people create for themselves.

A self-registered account is not usable until its email address is proved.
The person gets a six-digit code and a link by email, and can use either one.

Two rules shape this module:

* **No row means activated.** An account with no ``AccountActivation`` row
  needs no activation: either it was activated already, or an admin created
  it. That is why admin-created accounts need no extra work.
* **The plain code is never stored.** It is kept as a password hash, which
  is slow to compute. A six-digit code has only a million possible values,
  so a fast hash could be brute-forced from a database dump; the slow one
  cannot.

This module deliberately imports nothing from ``boards.auth`` or the views,
so there is no import cycle.
"""

import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import AccountActivation

# The salt for the signed activation link. Changing it voids every link
# already sent out.
ACTIVATION_SALT = "boards.activation"

# Where in the session we keep the address we last sent a code to.
ACTIVATION_SESSION_KEY = "nb_activation_email"
# Set in the session when the activation email could not be sent.
ACTIVATION_FAILED_KEY = "nb_activation_failed"

# The results ``check_code`` can return.
OK = "ok"
WRONG = "wrong"
EXPIRED = "expired"
LOCKED = "locked"
NO_CODE = "no_code"
ALREADY = "already"

CODE_LENGTH = 6
CODE_ALPHABET = "0123456789"


def get_activation(user):
    """The activation row for this account, or None."""
    if user is None or not getattr(user, "pk", None):
        return None
    return AccountActivation.objects.filter(user=user).first()


def is_activated(user):
    """True when the account does not need activating.

    No row at all means activated, so accounts created by an admin (and
    every account that existed before this feature) work straight away.
    """
    row = get_activation(user)
    return row is None or row.activated_at is not None


def needs_activation(user):
    """True when the account still has to prove its email address."""
    return not is_activated(user)


def generate_code():
    """A random six-digit code, as a string.

    ``secrets`` is used rather than ``random`` because this has to be
    unguessable. Leading zeros are kept: "012345" is a valid code.
    """
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def issue_code(user, ttl=None):
    """Give this account a fresh code and a fresh link, and return ``(row, plain_code)``.

    Any code sent earlier stops working: the stored hash and the link nonce
    are both replaced, and the count of wrong tries is reset.
    """
    ttl = settings.ACTIVATION_TIMEOUT if ttl is None else ttl
    code = generate_code()
    row, _created = AccountActivation.objects.update_or_create(
        user=user,
        defaults={
            "code_hash": make_password(code),
            "link_nonce": secrets.token_urlsafe(),
            "attempts_used": 0,
            "expires_at": timezone.now() + timedelta(seconds=ttl),
            "sent_at": timezone.now(),
        },
    )
    return row, code


def check_code(user, code):
    """Check a code somebody typed. Returns one of the constants above.

    A wrong code counts as one try. The count is raised in the database with
    a conditional update, so two people guessing at the same time cannot
    slip past the limit.
    """
    row = get_activation(user)
    if row is None or row.activated_at:
        return ALREADY
    if row.is_expired:
        return EXPIRED
    if row.is_locked:
        return LOCKED
    if not row.code_hash:
        return NO_CODE
    if check_password(code, row.code_hash):
        return OK
    with transaction.atomic():
        AccountActivation.objects.filter(
            pk=row.pk, attempts_used__lt=settings.ACTIVATION_MAX_ATTEMPTS
        ).update(attempts_used=F("attempts_used") + 1)
    return WRONG


def activation_token(row):
    """A signed, expiring token for the activation link."""
    return signing.dumps({"uid": row.user_id, "nonce": row.link_nonce}, salt=ACTIVATION_SALT)


def read_activation_token(token):
    """The payload of an activation link, or None if it is no good.

    None covers a link that was tampered with, one that has expired, and one
    that was signed with an older key.
    """
    try:
        return signing.loads(token, salt=ACTIVATION_SALT, max_age=settings.ACTIVATION_TIMEOUT)
    except signing.BadSignature:
        return None


def activate(user):
    """Mark the account as activated. Safe to call more than once.

    The code and the link nonce are cleared, so nothing usable is left
    behind. The row itself is kept: it records when the account was
    activated, which is worth showing to an admin.
    """
    row = get_activation(user)
    if row is None:
        return None
    if row.activated_at is None:
        row.activated_at = timezone.now()
    row.code_hash = ""
    row.link_nonce = ""
    row.attempts_used = 0
    row.save(update_fields=["activated_at", "code_hash", "link_nonce", "attempts_used", "updated_at"])
    return row
