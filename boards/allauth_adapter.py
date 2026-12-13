"""allauth's account adapter, pointed at this app's rules.

allauth knows how to run a sign-in and a sign-up. Four things about this app
are its own, and live here:

- the username is worked out from the email address, the way the app has
  always built it, instead of being typed in by the person;
- a brand new account cannot be used until the address is proved, so the
  person is not signed in after signing up: they are sent to the page that
  asks for the six-digit code;
- a passkey is another way to sign in, not a compulsory second step, so the
  step that would demand one after the password is left out;
- the address of the visitor is worked out from the headers Cloudflare sends,
  so the rate limiting counts the right machine.

Everything else — the credential handling, the rate limiting, the session,
the login stages — is allauth's own, untouched.
"""

from allauth.account.adapter import DefaultAccountAdapter
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.shortcuts import redirect

from .activation import ACTIVATION_SESSION_KEY, is_activated
from .auth import username_from_email


# The address used when no address at all can be found. It is not a real
# address; it is a last resort so that a request is never turned away for
# want of one.
UNKNOWN_CLIENT_IP = "0.0.0.0"


def _is_an_address(value: str) -> bool:
    """Is this a plain IP address?

    Anything that is not one is ignored: a header that holds a hostname, a
    port, or something odd is not an address to count rate limits against.
    """
    import ipaddress

    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


class NoticeBoardAccountAdapter(DefaultAccountAdapter):
    """allauth's account adapter, pointed at this app's rules."""

    def get_client_ip(self, request: HttpRequest) -> str:
        """Work out the address of the machine that made the request.

        allauth counts the sign-in attempts against the address of the machine
        that made them, so it has to be able to find that address.

        The app is reached over a unix socket: nginx hands the request to
        gunicorn through /run/noticeboard.sock. A unix socket has no address
        of its own, so gunicorn leaves REMOTE_ADDR empty. allauth falls back
        to REMOTE_ADDR when it is told to trust no proxy, finds nothing, and
        refuses every sign-in and sign-up with "Unable to determine client IP
        address" — a 403 on a page that looks perfectly ordinary.

        The address of the visitor is in the headers Cloudflare sends.
        CF-Connecting-IP holds it, and X-Forwarded-For holds it too, as the
        first entry of a chain that ends with the address of the Cloudflare
        machine that spoke to nginx.

        Cloudflare sets both of those headers itself, on every request, so a
        visitor cannot put their own address there. nginx passes them on
        untouched. The socket is not on the network, so there is no way to
        reach gunicorn without going through Cloudflare and nginx first.

        If none of that yields an address, the address of the machine that
        spoke to nginx is used rather than nothing: a single shared address
        for everyone who gets that far is a poor rate limit, but it is far
        better than refusing the request outright.
        """
        for header in ("HTTP_CF_CONNECTING_IP", "HTTP_X_FORWARDED_FOR"):
            value = request.META.get(header)
            if not value:
                continue
            # X-Forwarded-For is a list: the visitor's address is first, and
            # the addresses of the proxies that passed the request on follow.
            candidate = value.split(",")[0].strip()
            if _is_an_address(candidate):
                return candidate

        # Nothing usable in the headers. Fall back to the machine that spoke
        # to nginx, which is what nginx put in X-Real-IP.
        candidate = (request.META.get("HTTP_X_REAL_IP") or "").strip()
        if _is_an_address(candidate):
            return candidate

        # Last of all: allauth's own answer. It looks at REMOTE_ADDR, which
        # is empty over a unix socket, so it raises rather than answering.
        # The request is not refused for that: an address that is the same
        # for everyone is a poor rate limit, but it is still an address, and
        # refusing the request is much worse.
        try:
            return super().get_client_ip(request)
        except PermissionDenied:
            return UNKNOWN_CLIENT_IP

    def get_login_stages(self):
        """The login stages, minus the one that would force a passkey.

        allauth treats a registered passkey as two-factor authentication and
        makes every later password sign-in go through a second step. This app
        offers a passkey as a choice on the sign-in page instead: someone with
        one can use it, and someone who prefers their password is not stopped
        to prove a second factor. So the authenticate stage is dropped here,
        while the passkey login page itself stays available.
        """
        return [stage for stage in super().get_login_stages()
                if stage != "allauth.mfa.stages.AuthenticateStage"]

    def populate_username(self, request, user):
        """Give the account the username its email address implies.

        allauth calls this after the email has been put on the user but
        before the user is saved, so the address is already known here.
        """
        from allauth.account.utils import user_email, user_username

        if user_username(user):
            # It is already there, so it is assumed to be valid.
            return
        email = user_email(user)
        if email:
            user_username(user, username_from_email(email))

    def pre_login(self, request, user, *, signup=False, **kwargs):
        """Keep an account out of the session until its address is proved.

        allauth signs the person in straight after a sign-up. The app does
        not: the address has to be proved with the six-digit code first, so
        the person is sent to the page that asks for it.

        With a password, a later sign-in does not get this far: the app's own
        backend refuses an account that has not been activated. Coming back
        through a provider skips that backend, so every sign-in is checked
        here, not only the first.
        """
        response = super().pre_login(request, user, signup=signup, **kwargs)
        if response is not None:
            return response
        if not is_activated(user):
            request.session[ACTIVATION_SESSION_KEY] = user.email
            return redirect("activation_sent")
        return None
