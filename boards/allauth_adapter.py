"""allauth's account adapter, pointed at this app's rules.

allauth knows how to run a sign-in and a sign-up. Three things about this app
are its own, and live here:

- the username is worked out from the email address, the way the app has
  always built it, instead of being typed in by the person;
- a brand new account cannot be used until the address is proved, so the
  person is not signed in after signing up: they are sent to the page that
  asks for the six-digit code;
- a passkey is another way to sign in, not a compulsory second step, so the
  step that would demand one after the password is left out.

Everything else — the credential handling, the rate limiting, the session,
the login stages — is allauth's own, untouched.
"""

from allauth.account.adapter import DefaultAccountAdapter
from django.shortcuts import redirect

from .activation import is_activated
from .auth import username_from_email


class NoticeBoardAccountAdapter(DefaultAccountAdapter):
    """allauth's account adapter, pointed at this app's rules."""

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
        """Keep a brand new account out of the session.

        allauth signs the person in straight after a sign-up. The app does
        not: the address has to be proved with the six-digit code first, so
        the person is sent to the page that asks for it.

        On the ordinary sign-in path this is not reached, because the app's
        own backend refuses an account that has not been activated.
        """
        response = super().pre_login(request, user, signup=signup, **kwargs)
        if response is not None:
            return response
        if signup and not is_activated(user):
            return redirect("activation_sent")
        return None
