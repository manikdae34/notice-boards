"""Passkey (WebAuthn) naming and origin checking, pointed at this app.

The cryptography is allauth's and ``fido2``'s. This module says how a passkey
is *labelled* on the person's phone — the relying-party name the browser shows
in the prompt, and a readable default name for a new key — and it decides which
origins a passkey may be used from.

A passkey is offered as a way to sign in, not enforced as a second factor:
``NoticeBoardAccountAdapter.get_login_stages`` leaves out the stage that would
demand one after the password.
"""

from urllib.parse import urlparse

from allauth.mfa.adapter import DefaultMFAAdapter
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from fido2.rpid import verify_rp_id


# The host names a browser treats as a secure origin even over plain http.
# ``localhost`` is the one the web platform names; the loopback addresses are
# the ones every browser treats the same way.
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _is_loopback(host):
    if host in LOOPBACK_HOSTS:
        return True
    # ``127.0.0.2`` and the rest of the 127.0.0.0/8 range are loopback too.
    return bool(host and host.startswith("127."))


def host_of(address):
    """The host part of ``address``, without the port.

    ``address`` is a host as the browser wrote it, with or without a port.
    An IPv6 address is written in square brackets, so the port is taken off
    from the right rather than by splitting on the first colon — which for
    ``[::1]:8000`` would leave just ``[``. A bare IPv6 address, with no
    brackets and no port, is left whole.
    """
    if not address:
        return ""
    if address.startswith("["):
        # "[::1]" or "[::1]:8000"
        end = address.find("]")
        if end != -1:
            return address[1:end]
        return address
    if address.count(":") > 1:
        # A bare IPv6 address: it has no port to take off.
        return address
    return address.partition(":")[0]


def origin_checker(rp_id):
    """Make a check for the origins a passkey may be used from.

    ``fido2``'s own check refuses any plain-http origin except
    ``http://localhost``. That is stricter than the browsers: they treat every
    loopback address as a secure context, so a passkey made on
    ``http://127.0.0.1:8000`` is signed without complaint and then rejected by
    the server with a bare "Incorrect code."

    So the rule here is: the origin must belong to the site — the same host as
    the relying-party id, or a subdomain of it — and it must be either served
    over https or be a loopback address. Over https the origin has to be the
    site exactly, so a passkey cannot be carried to another site.

    The returned function is what ``fido2`` calls with the origin it saw.
    """
    rp_id = host_of(rp_id)

    def check(origin):
        if not rp_id or not origin:
            return False
        url = urlparse(origin)
        host = url.hostname
        if not host:
            return False
        if url.scheme == "https":
            return bool(verify_rp_id(rp_id, origin))
        # Plain http is allowed only for a loopback address, and only when the
        # host is the site itself.
        if not _is_loopback(host):
            return False
        return host == rp_id

    return check


class NoticeBoardMFAAdapter(DefaultMFAAdapter):
    """allauth's MFA adapter, with this app's name in the passkey prompt."""

    # allauth's own wording is "Incorrect code.", which is what a one-time
    # code would say. This app has no one-time codes — a passkey is the only
    # second factor it offers — so the message names the passkey and says
    # what to do instead.
    error_messages = {
        **DefaultMFAAdapter.error_messages,
        "incorrect_code": _(
            "That passkey could not be used. It may belong to another address, "
            "or the page may have been open too long. Try again, or sign in "
            "with your password."),
    }

    def _get_site_name(self):
        return getattr(settings, "NOTICEBOARD_SITE_NAME", "Notice Board")

    def generate_authenticator_name(self, user, type):
        """A readable default label, so the person does not have to invent one."""
        return _("This device")

    def get_public_key_credential_rp_entity(self):
        """The relying party the browser is told to scope the passkey to.

        The id is the site's own host: a browser refuses a passkey whose id is
        not the host of the page it was made on. The port is left off, because
        a passkey belongs to the site and not to one of its ports.

        allauth's own version takes the host by splitting on the first colon,
        which leaves ``[`` for an IPv6 address such as ``[::1]:8000``. This
        one takes the host off properly.
        """
        from allauth.core import context

        entity = super().get_public_key_credential_rp_entity()
        entity["id"] = host_of(context.request.get_host())
        return entity
