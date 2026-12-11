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


class NoticeBoardSocialAdapter(DefaultSocialAccountAdapter):
    """allauth's social adapter, pointed at this app's rules.

    The only difference is what happens when somebody asks for a provider
    that is not set up: a plain "not found" rather than a server error.
    """

    def get_provider(self, request, provider, client_id=None):
        from allauth.socialaccount.models import SocialApp

        try:
            return super().get_provider(request, provider, client_id=client_id)
        except SocialApp.DoesNotExist as error:
            raise Http404("This sign-in provider is not set up.") from error
