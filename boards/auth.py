"""Sign in with either a username or an email address."""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.forms import AuthenticationForm
from django.utils.translation import gettext_lazy as _


def users_with_email(email, exclude_pk=None):
    """Accounts using this email address (case-insensitive)."""
    qs = get_user_model().objects.filter(email__iexact=email.strip())
    return qs.exclude(pk=exclude_pk) if exclude_pk else qs


class UsernameOrEmailBackend(ModelBackend):
    """Like Django's default backend, but also accepts an email address.

    An exact username match always wins, so usernames that contain "@" keep
    working. Otherwise the text is looked up as an email address, but only if
    exactly one account uses it: if several do, we cannot tell which one is
    meant, so those people must sign in with their username.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if not username or password is None:
            return None
        login = username.strip()
        user = UserModel._default_manager.filter(**{UserModel.USERNAME_FIELD: login}).first()
        if user is None and "@" in login:
            matches = list(users_with_email(login)[:2])
            user = matches[0] if len(matches) == 1 else None
        if user is None:
            # Run the password hasher anyway so the response time doesn't reveal
            # whether the account exists.
            UserModel().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None


class LoginForm(AuthenticationForm):
    """The sign-in form, with room for a full email address in the first box."""

    username = forms.CharField(
        label=_("Username or email"), max_length=254,
        widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}))
