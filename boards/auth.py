"""Sign in with either a username or an email address."""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.forms import AuthenticationForm
from django.utils.translation import gettext_lazy as _

from .activation import is_activated


def users_with_email(email, exclude_pk=None):
    """Accounts using this email address (case-insensitive)."""
    qs = get_user_model().objects.filter(email__iexact=email.strip())
    return qs.exclude(pk=exclude_pk) if exclude_pk else qs


# How many digits to try before giving up on a name and using the whole address.
USERNAME_MAX_ATTEMPTS = 100
# The characters Django allows in a username besides letters and digits.
USERNAME_EXTRA = "@.+-_"


def _username_char_ok(char):
    """True if Django would accept this character in a username.

    Django allows letters, numbers and "@ . + - _". This follows the same
    rule, so the name we build is always one Django will take. Note that
    scripts like Bangla put their vowel signs in separate combining marks,
    which Django does not allow either, so they are dropped here as well.
    """
    return char in USERNAME_EXTRA or char.isalnum()


def username_from_email(email):
    """A username taken from the first part of an email address.

    "Rina.Khan@example.com" becomes "rina.khan". Anything Django would not
    accept in a username is dropped, and the result is made unique by
    appending a number: "rina.khan", then "rina.khan2", "rina.khan3" and so on.
    """
    local = (email or "").strip().split("@")[0].lower()
    base = "".join(c for c in local if _username_char_ok(c)).strip(".") or "user"
    UserModel = get_user_model()
    candidate, suffix = base, 1
    while UserModel.objects.filter(username__iexact=candidate).exists():
        if suffix > USERNAME_MAX_ATTEMPTS:
            # Far too many people share this name: fall back to the full address.
            candidate = email.strip().lower()
            if UserModel.objects.filter(username__iexact=candidate).exists():
                candidate = f"{base}-{suffix}"
            break
        suffix += 1
        candidate = f"{base}{suffix}"
    return candidate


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
            if not is_activated(user):
                # The password is right, but the address was never proved.
                # Only somebody who knows the password learns this.
                if request is not None:
                    request.activation_required = True
                return None
            return user
        return None


class LoginForm(AuthenticationForm):
    """The sign-in form, with room for a full email address in the first box."""

    username = forms.CharField(
        label=_("Username or email"), max_length=254,
        widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}))
