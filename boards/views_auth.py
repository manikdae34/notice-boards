"""Forgot-password flow: Django's signed one-time links, plus throttling.

The reset page always answers "check your email", whether or not the address
belongs to an account, so it cannot be used to find out who has one. Requests
are limited per IP address and per email address so it cannot be used to
flood someone's inbox.
"""

import logging

from django.conf import settings
from django.contrib.auth import views as auth_views
from django.core.cache import cache
from django.http import HttpResponseRedirect
from django.urls import reverse_lazy

from .forms import PasswordResetRequestForm

logger = logging.getLogger(__name__)

PASSWORD_RESET_URLS = dict(
    template_name="boards/password_reset_form.html",
    email_template_name="boards/emails/password_reset.txt",
    html_email_template_name="boards/emails/password_reset.html",
    subject_template_name="boards/emails/password_reset_subject.txt",
    success_url=reverse_lazy("password_reset_done"),
)


def _over_limit(key, limit, window):
    """Count one hit for ``key``; True once it went past ``limit`` within ``window`` seconds."""
    cache.add(key, 0, window)
    try:
        hits = cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)
        hits = 1
    return hits > limit


class ThrottledPasswordResetView(auth_views.PasswordResetView):
    template_name = PASSWORD_RESET_URLS["template_name"]
    email_template_name = PASSWORD_RESET_URLS["email_template_name"]
    html_email_template_name = PASSWORD_RESET_URLS["html_email_template_name"]
    subject_template_name = PASSWORD_RESET_URLS["subject_template_name"]
    success_url = PASSWORD_RESET_URLS["success_url"]
    extra_email_context = {"site_name": "Notice Board"}
    # Include accounts created through a social provider. Django's own form
    # silently skips anyone without a usable password, which is every Google
    # account, so those people never got a reset link. See the form's docstring.
    form_class = PasswordResetRequestForm

    def form_valid(self, form):
        window = settings.PASSWORD_RESET_THROTTLE_WINDOW
        ip = self.request.META.get("REMOTE_ADDR", "")
        email = form.cleaned_data["email"].strip().lower()
        ip_blocked = _over_limit(f"pwreset:ip:{ip}", settings.PASSWORD_RESET_MAX_PER_IP, window)
        email_blocked = _over_limit(f"pwreset:email:{email}", settings.PASSWORD_RESET_MAX_PER_EMAIL, window)
        if ip_blocked or email_blocked:
            # Same answer as success, so the limit reveals nothing; just don't send.
            logger.warning("Password reset throttled (ip=%s, email=%s)", ip, email)
            return HttpResponseRedirect(self.get_success_url())
        return super().form_valid(form)


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "boards/password_reset_confirm.html"
    success_url = reverse_lazy("password_reset_complete")
