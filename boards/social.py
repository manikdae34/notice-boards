"""Social sign-in: which providers are on offer, and what happens without them.

The provider buttons come from ``django-allauth``. A provider is set up by
putting its client id and secret in the ``.env`` file; the settings file
leaves a provider out entirely unless **both** are there, so a half-filled
pair never reaches the sign-in page.

allauth's own page for a provider that is not set up raises
``SocialApp.DoesNotExist``, which Django turns into a server error. The
page is never linked to in that case, but somebody who types the address
out should get a plain "not found" rather than an error, so
``NoticeBoardSocialAdapter`` raises ``Http404`` instead.
"""

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.http import Http404

from .auth import users_with_email


class NoticeBoardSocialAdapter(DefaultSocialAccountAdapter):
    """allauth's social adapter, pointed at this app's rules.

    Two things differ: a provider that is not set up gives a plain "not
    found" rather than a server error, and an address counts as taken
    whatever its capital letters.
    """

    def is_auto_signup_allowed(self, request, sociallogin):
        """Never open a second account for an address that already has one.

        allauth checks this too, but only against addresses saved in small
        letters. An account saved as "Gina@example.com" slipped past it, and
        two accounts sharing an address can no longer sign in with it.
        """
        email = sociallogin.user.email
        if email and users_with_email(email).exists():
            return False
        return super().is_auto_signup_allowed(request, sociallogin)

    def get_provider(self, request, provider, client_id=None):
        from allauth.socialaccount.models import SocialApp

        try:
            return super().get_provider(request, provider, client_id=client_id)
        except SocialApp.DoesNotExist as error:
            raise Http404("This sign-in provider is not set up.") from error
