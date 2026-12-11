"""Passkey (WebAuthn) naming, pointed at this app.

The cryptography is allauth's and ``fido2``'s. This module only says how a
passkey is *labelled* on the person's phone: the relying-party name the browser
shows in the prompt, and a readable default name for a new key. The relying
party *id* is still the site's own host, which the default adapter already
does — browsers refuse a passkey whose id does not match the page's origin.

A passkey is offered as a way to sign in, not enforced as a second factor:
``NoticeBoardAccountAdapter.get_login_stages`` leaves out the stage that would
demand one after the password.
"""

from allauth.mfa.adapter import DefaultMFAAdapter
from django.conf import settings
from django.utils.translation import gettext_lazy as _


class NoticeBoardMFAAdapter(DefaultMFAAdapter):
    """allauth's MFA adapter, with this app's name in the passkey prompt."""

    def _get_site_name(self):
        return getattr(settings, "NOTICEBOARD_SITE_NAME", "Notice Board")

    def generate_authenticator_name(self, user, type):
        """A readable default label, so the person does not have to invent one."""
        return _("This device")
