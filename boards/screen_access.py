"""Screen passwords and the signed cookie that remembers an unlocked screen.

A display screen is a public kiosk: it has no account and no session. When a
board has a screen password, the page and its JSON endpoint both stay locked
until the visitor has proved the password once. What proves it afterwards is a
signed cookie, not a database session:

* the cookie holds only the board's id and its password version, so it says
  nothing useful to somebody who reads it;
* changing or removing the password rotates the version, which makes every
  cookie issued before that moment invalid;
* it is ``HttpOnly`` and ``SameSite=Lax``, and ``Secure`` whenever the request
  is over HTTPS.

The password itself is kept on the board as a slow Django password hash and is
never stored, logged or put in a URL.
"""

import ipaddress

from django.conf import settings
from django.core import signing
from django.core.cache import cache

from .models import Membership

# The salt for the unlock cookie. Changing it voids every screen already unlocked.
SCREEN_UNLOCK_SALT = "boards.screen_unlock"
COOKIE_PREFIX = "nb_screen_"

UNKNOWN_CLIENT_IP = "0.0.0.0"


def cookie_name(board):
    return f"{COOKIE_PREFIX}{board.pk}"


def client_ip(request):
    """The visitor's address, the same way allauth works it out for rate limits."""
    for header in ("HTTP_CF_CONNECTING_IP", "HTTP_X_FORWARDED_FOR"):
        value = request.META.get(header)
        if not value:
            continue
        candidate = value.split(",")[0].strip()
        if _is_address(candidate):
            return candidate
    candidate = (request.META.get("HTTP_X_REAL_IP") or "").strip()
    if _is_address(candidate):
        return candidate
    return request.META.get("REMOTE_ADDR") or UNKNOWN_CLIENT_IP


def _is_address(value):
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def is_org_member(request, board):
    """True when this signed-in person can already work on the board.

    Such a person can see the board in the dashboard and its editor, so asking
    them for the screen password as well would add nothing. The membership is
    checked against the board's own organization, never merely the
    organization currently selected in the session.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return Membership.objects.filter(user=user, organization_id=board.organization_id).exists()


def _signed_value(board):
    return signing.dumps(
        {"b": board.pk, "v": str(board.screen_password_version)},
        salt=SCREEN_UNLOCK_SALT,
    )


def set_unlock_cookie(response, request, board):
    """Remember this browser as unlocked for this board."""
    max_age = settings.NOTICEBOARD_SCREEN_UNLOCK_SECONDS
    response.set_cookie(
        cookie_name(board),
        _signed_value(board),
        max_age=max_age,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure() or settings.SESSION_COOKIE_SECURE,
        path="/",
    )
    return response


def is_unlocked(request, board):
    """Can this request see the board's content and its polling endpoint?"""
    if not board.has_screen_password:
        return True
    if is_org_member(request, board):
        return True
    value = request.COOKIES.get(cookie_name(board))
    if not value:
        return False
    try:
        data = signing.loads(
            value,
            salt=SCREEN_UNLOCK_SALT,
            max_age=settings.NOTICEBOARD_SCREEN_UNLOCK_SECONDS,
        )
    except signing.BadSignature:  # includes SignatureExpired
        return False
    if not isinstance(data, dict):
        return False
    return (
        data.get("b") == board.pk
        and str(data.get("v")) == str(board.screen_password_version)
    )


# ---------------------------------------------------------------- attempts
# Display passwords are short enough to be typed on a TV remote, so guessing
# has to be slow. Limits are kept in the cache, like the password-reset ones.

def _attempt_key(board, ip):
    return f"screen-unlock:{board.pk}:{ip}"


def _board_attempt_key(board):
    return f"screen-unlock-board:{board.pk}"


def _over_limit(key, limit, window):
    cache.add(key, 0, window)
    try:
        hits = cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)
        hits = 1
    return hits > limit


def attempts_exceeded(board, ip):
    window = settings.NOTICEBOARD_SCREEN_ATTEMPT_WINDOW
    return (
        _over_limit(_attempt_key(board, ip), settings.NOTICEBOARD_SCREEN_MAX_ATTEMPTS, window)
        or _over_limit(_board_attempt_key(board), settings.NOTICEBOARD_SCREEN_BOARD_MAX_ATTEMPTS, window)
    )


def record_failed_attempt(board, ip):
    """Count one wrong password. The check above already counted this request."""
    cache.add(_attempt_key(board, ip), 0, settings.NOTICEBOARD_SCREEN_ATTEMPT_WINDOW)
    cache.add(_board_attempt_key(board), 0, settings.NOTICEBOARD_SCREEN_ATTEMPT_WINDOW)


def clear_attempts(board, ip):
    cache.delete(_attempt_key(board, ip))
    cache.delete(_board_attempt_key(board))