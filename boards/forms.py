import logging
import os
import re

from allauth.account.forms import BaseSignupForm, LoginForm as AllauthBaseLoginForm
from allauth.socialaccount.forms import SignupForm as AllauthSocialSignupForm
from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import PasswordResetForm as AuthPasswordResetForm
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .activation import ACTIVATION_FAILED_KEY, ACTIVATION_SESSION_KEY, issue_code
from .auth import users_with_email
from .layouts import zone_count
from .notifications import send_activation_email
from . import sms
from .models import (Asset, Board, Membership, Organization, Playlist, PlaylistItem, Profile, RegistrationRequest,
                     validate_screen_slug)

logger = logging.getLogger(__name__)


def clean_phone_value(raw):
    """A typed mobile number, stored in E.164 form (+8801711223344)."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    number = sms.normalize(raw)
    if number is None:
        raise forms.ValidationError(_("This doesn't look like a mobile number. Write it like 01711-223344 "
                                      "or +8801711223344."))
    return number


# How big a profile photo may be. Photos are shown as small circles, so there
# is no reason to accept a large file.
PHOTO_MAX_MB = 5
PHOTO_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


class PhotoInput(forms.ClearableFileInput):
    """A file picker that says "Remove" instead of showing the stored path.

    Django's own clearable widget prints the file's name in the media folder,
    which is noise to somebody who just wants to pick a picture. The picture
    beside the input already shows what is saved.
    """

    template_name = "boards/widgets/photo_input.html"

    def __init__(self, attrs=None):
        default = {"accept": "image/jpeg,image/png,image/gif,image/webp"}
        if attrs:
            default.update(attrs)
        super().__init__(attrs=default)


def photo_field():
    """The file picker for a profile photo."""
    return forms.ImageField(
        label=_("Profile photo"), required=False,
        widget=PhotoInput(),
        help_text=_("A square picture works best. JPG, PNG, GIF or WEBP, up to 5 MB."))


def clean_photo(upload):
    """Check that a photo is an image small enough to keep.

    A file that is already stored (the person did not pick a new one) has no
    size and no type of its own, so it is passed straight through.
    """
    if upload is None:
        return upload
    if not upload:
        # The tick box was ticked to remove the picture.
        return upload
    if not getattr(upload, "content_type", ""):
        # Already on disk from an earlier visit: nothing new to check.
        return upload
    if upload.size > PHOTO_MAX_MB * 1024 * 1024:
        raise forms.ValidationError(_("That photo is larger than %(mb)s MB."),
                                    params={"mb": PHOTO_MAX_MB})
    if upload.content_type not in PHOTO_TYPES:
        raise forms.ValidationError(_("Please choose a JPG, PNG, GIF or WEBP picture."))
    return upload


def phone_field():
    return forms.CharField(label=_("Mobile number"), max_length=20, required=False,
                           widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel",
                                                         "placeholder": "01711-223344"}),
                           help_text=_("For emergency alert texts (SMS), if your organization uses them."))


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": "image/*,video/*"}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data]
        return [single(data, initial)] if data else []


def check_upload(upload, org, already_adding=0):
    """Validate type, size and remaining quota of one uploaded file."""
    if Asset.kind_for_filename(upload.name) is None:
        raise forms.ValidationError(
            _("%(name)s: only images (JPG, PNG, GIF, WEBP, SVG) and videos (MP4, WEBM) are supported."),
            params={"name": upload.name})
    limit = settings.NOTICEBOARD_MAX_UPLOAD_MB * 1024 * 1024
    if upload.size > limit:
        raise forms.ValidationError(_("%(name)s is larger than %(mb)s MB."),
                                    params={"name": upload.name, "mb": settings.NOTICEBOARD_MAX_UPLOAD_MB})
    quota = org.storage_quota_mb * 1024 * 1024
    if org.storage_used_bytes() + already_adding + upload.size > quota:
        raise forms.ValidationError(_("Not enough storage left for %(name)s. Delete unused content first."),
                                    params={"name": upload.name})


class UploadForm(forms.Form):
    files = MultipleFileField(label=_("Files"))
    tags = forms.CharField(label=_("Tags"), required=False,
                           help_text=_("Optional, comma separated. Added to every uploaded file."))

    def __init__(self, *args, organization, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization

    def clean_files(self):
        files = self.cleaned_data["files"]
        running = 0
        for f in files:
            check_upload(f, self.organization, running)
            running += f.size
        return files

    def save(self, user):
        created = []
        for f in self.cleaned_data["files"]:
            name = os.path.splitext(os.path.basename(f.name))[0].replace("_", " ").strip() or f.name
            created.append(Asset.objects.create(
                organization=self.organization, name=name[:200], kind=Asset.kind_for_filename(f.name), file=f,
                tags=self.cleaned_data["tags"], created_by=user))
        return created


class TextAssetForm(forms.ModelForm):
    class Meta:
        model = Asset
        fields = ["name", "text", "text_align", "text_size", "tags"]
        widgets = {
            "text": forms.Textarea(attrs={"rows": 8}),
            "text_size": forms.NumberInput(attrs={"type": "range", "min": 50, "max": 300, "step": 10}),
        }

    def clean_text(self):
        text = self.cleaned_data["text"]
        if not text.strip():
            raise forms.ValidationError(_("Write the notice text."))
        return text

    def clean_text_size(self):
        return max(50, min(300, self.cleaned_data["text_size"]))


class FileAssetForm(forms.ModelForm):
    """Rename, retag or replace the file of an image or video."""

    file = forms.FileField(label=_("Replace file"), required=False,
                           widget=forms.FileInput(attrs={"accept": "image/*,video/*"}))

    class Meta:
        model = Asset
        fields = ["name", "tags"]

    def clean_file(self):
        upload = self.cleaned_data.get("file")
        if upload:
            check_upload(upload, self.instance.organization)
            if Asset.kind_for_filename(upload.name) != self.instance.kind:
                raise forms.ValidationError(_("The new file must be the same type as the old one."))
        return upload

    def save(self, commit=True):
        upload = self.cleaned_data.get("file")
        if upload:
            old = self.instance.file
            if old and old.name:
                old.storage.delete(old.name)
            self.instance.file = upload
        return super().save(commit)


class PlaylistForm(forms.ModelForm):
    class Meta:
        model = Playlist
        fields = ["name", "description", "mode", "transition", "default_duration", "scroll_speed", "fit",
                  "show_captions"]
        widgets = {
            "default_duration": forms.NumberInput(attrs={"min": 2, "max": 600}),
            "scroll_speed": forms.NumberInput(attrs={"min": 10, "max": 300}),
        }


class DateTimeLocalInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%dT%H:%M", **kwargs)


class PlaylistItemForm(forms.ModelForm):
    class Meta:
        model = PlaylistItem
        fields = ["order", "duration", "caption", "starts_at", "ends_at"]
        widgets = {
            "order": forms.HiddenInput(attrs={"data-order": ""}),
            "duration": forms.NumberInput(attrs={"min": 2, "max": 3600, "placeholder": "auto"}),
            "caption": forms.TextInput(attrs={"placeholder": _("Optional caption")}),
            "starts_at": DateTimeLocalInput(),
            "ends_at": DateTimeLocalInput(),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_at"), data.get("ends_at")
        if start and end and end <= start:
            self.add_error("ends_at", _("Must be after the start time."))
        return data


PlaylistItemFormSet = forms.inlineformset_factory(
    Playlist, PlaylistItem, form=PlaylistItemForm, extra=0, can_delete=True)


class ScreenPasswordForm(forms.Form):
    """Set or change the password that opens one display screen.

    The screen password is shared by everyone who needs to open the TV, so it
    is checked against Django's normal password rules rather than a user
    account. The inputs carry ``form="screen-password-form"`` because they sit
    inside the board's main form on the page while belonging to a separate
    POST form, since HTML forms cannot be nested.
    """

    password1 = forms.CharField(
        label=_("New password"),
        widget=forms.PasswordInput(attrs={
            "autocomplete": "new-password",
            "form": "screen-password-form",
        }),
        help_text=_("At least 8 characters. Everyone who opens the screen will use this password."),
    )
    password2 = forms.CharField(
        label=_("Repeat password"),
        widget=forms.PasswordInput(attrs={
            "autocomplete": "new-password",
            "form": "screen-password-form",
        }),
    )

    def clean_password1(self):
        password = self.cleaned_data["password1"]
        try:
            password_validation.validate_password(password)
        except forms.ValidationError as exc:
            raise forms.ValidationError(exc.messages)
        return password

    def clean(self):
        data = super().clean()
        first, second = data.get("password1"), data.get("password2")
        if first and second and first != second:
            self.add_error("password2", _("The two passwords do not match."))
        return data


class ScreenUnlockForm(forms.Form):
    """The password typed on a locked screen."""

    password = forms.CharField(
        label=_("Screen password"), max_length=128,
        widget=forms.PasswordInput(attrs={
            "autocomplete": "current-password",
            "autofocus": True,
            "inputmode": "text",
        }),
    )


class BoardForm(forms.ModelForm):
    """Board settings. Editors get a reduced form: what plays, headline, ticker and alert."""

    EDITOR_FIELDS = {"show_headline", "headline", "show_ticker", "ticker_text", "ticker_speed",
                     "alert_active", "alert_text", "alert_starts_at", "alert_ends_at",
                     "alert_sound", "alert_sound_repeat", "alert_volume"}

    # Declared rather than generated from the model so the address can be
    # tidied (lowercase, no stray spaces) before its validators run.
    screen_slug = forms.CharField(
        label=_("Custom screen address"), required=False, max_length=60,
        widget=forms.TextInput(attrs={"placeholder": "lobby-tv", "autocomplete": "off",
                                      "autocapitalize": "none", "spellcheck": "false"}),
        help_text=_("Optional. Lowercase letters, numbers and single hyphens, for example lobby-tv. "
                    "Leave empty to keep the private default link."),
    )

    class Meta:
        model = Board
        fields = [
            "name", "location", "screen_slug", "layout", "orientation", "is_active",
            "show_header", "title", "show_clock", "show_date", "clock_locale",
            "screen_theme", "dark_from", "dark_until",
            "show_headline", "headline",
            "show_ticker", "ticker_text", "ticker_speed",
            "alert_active", "alert_text", "alert_starts_at", "alert_ends_at",
            "alert_sound", "alert_sound_repeat", "alert_volume",
        ]
        widgets = {
            "layout": forms.RadioSelect,
            "headline": forms.Textarea(attrs={"rows": 3}),
            "ticker_text": forms.Textarea(attrs={"rows": 3}),
            "alert_text": forms.Textarea(attrs={"rows": 3}),
            "alert_starts_at": DateTimeLocalInput(),
            "alert_ends_at": DateTimeLocalInput(),
            "alert_volume": forms.NumberInput(attrs={"type": "range", "min": 10, "max": 100, "step": 10}),
            "screen_theme": forms.RadioSelect,
            "dark_from": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "dark_until": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }

    def __init__(self, *args, organization, limited=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.limited = limited
        if limited:
            for name in list(self.fields):
                if name not in self.EDITOR_FIELDS:
                    del self.fields[name]
        # The theme fields always arrive from the page, but older forms or API
        # clients may leave them out: keep the board's current values then.
        for name in ("screen_theme", "dark_from", "dark_until", "alert_sound", "alert_sound_repeat", "alert_volume"):
            if name in self.fields:
                self.fields[name].required = False
        playlists = organization.playlists.order_by("name")
        for i in range(4):
            self.fields[f"zone_{i}"] = forms.ModelChoiceField(
                queryset=playlists, required=False, label=_("Zone %(n)s") % {"n": chr(65 + i)},
                empty_label=_("Nothing (empty zone)"))
        if self.instance.pk:
            for zone in self.instance.zones.all():
                if zone.index < 4:
                    self.initial[f"zone_{zone.index}"] = zone.playlist_id

    def _keep_current(self, name):
        value = self.cleaned_data.get(name)
        return value if value not in (None, "") else getattr(self.instance, name)

    def clean_screen_slug(self):
        if "screen_slug" not in self.data:
            # An older form or API client did not send the field: keep the address.
            return self.instance.screen_slug or ""
        value = (self.cleaned_data.get("screen_slug") or "").strip().lower()
        if not value:
            return ""
        try:
            validate_screen_slug(value)
        except forms.ValidationError as exc:
            raise forms.ValidationError(exc.messages)
        taken = Board.objects.filter(screen_slug=value)
        if self.instance.pk:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise forms.ValidationError(_("That screen address is already taken. Choose another one."))
        return value

    def clean_screen_theme(self):
        return self._keep_current("screen_theme")

    def clean_dark_from(self):
        return self._keep_current("dark_from")

    def clean_dark_until(self):
        return self._keep_current("dark_until")

    def clean_alert_sound(self):
        return self._keep_current("alert_sound")

    def clean_alert_sound_repeat(self):
        return self._keep_current("alert_sound_repeat")

    def clean_alert_volume(self):
        return self._keep_current("alert_volume")

    def clean(self):
        data = super().clean()
        if data.get("alert_active") and not (data.get("alert_text") or "").strip():
            self.add_error("alert_text", _("Write the alert text, or switch the alert off."))
        self._clean_alert_schedule(data)
        if (data.get("screen_theme") == Board.ScreenTheme.AUTO and data.get("dark_from") is not None
                and data.get("dark_from") == data.get("dark_until")):
            self.add_error("dark_until", _("Pick a different time from \"dark from\", or choose Dark or Light."))
        return data

    def _alert_end_touched(self, end):
        if not self.instance.alert_active:
            return True
        old = self.instance.alert_ends_at
        # The form works in whole minutes, so compare at that precision.
        return old is None or old.replace(second=0, microsecond=0) != end.replace(second=0, microsecond=0)

    def _clean_alert_schedule(self, data):
        if "alert_active" not in self.fields:
            return
        if not data.get("alert_active"):
            # Switched off: forget the schedule so switching on later starts fresh.
            data["alert_starts_at"] = data["alert_ends_at"] = None
            return
        start, end = data.get("alert_starts_at"), data.get("alert_ends_at")
        if start and end and end <= start:
            self.add_error("alert_ends_at", _("Must be after the start time."))
        elif end and end <= timezone.now() and self._alert_end_touched(end):
            # Only when the alert or its end changed, so an alert that has run
            # its course doesn't block saving the rest of the board.
            self.add_error("alert_ends_at", _("This time has already passed. Pick a later end, or leave it empty."))

    def zone_fields(self):
        return [self[f"zone_{i}"] for i in range(4)]

    def save(self, commit=True):
        board = super().save(commit)
        if commit:
            zones = {z.index: z for z in board.ensure_zones()}
            for i in range(zone_count(board.layout)):
                zone = zones[i]
                zone.playlist = self.cleaned_data.get(f"zone_{i}")
                zone.save(update_fields=["playlist"])
        return board


class OrganizationForm(forms.ModelForm):
    class Meta:
        model = Organization
        fields = ["name", "alt_name", "logo", "extra_logo",
                  "header_bg", "header_fg", "headline_bg", "headline_fg",
                  "ticker_bg", "ticker_fg", "screen_bg", "screen_bg_light",
                  "alert_email_enabled", "alert_email_to", "alert_email_extra", "alert_email_language",
                  "alert_sms_enabled", "alert_sms_to", "alert_sms_extra", "alert_sms_language",
                  "alert_push_enabled", "alert_push_to"]
        widgets = {
            **{f: forms.TextInput(attrs={"type": "color"}) for f in
               ["header_bg", "header_fg", "headline_bg", "headline_fg", "ticker_bg", "ticker_fg",
                "screen_bg", "screen_bg_light"]},
            "alert_email_to": forms.RadioSelect,
            "alert_email_extra": forms.Textarea(attrs={"rows": 2, "placeholder": "security@example.com"}),
            "alert_sms_to": forms.RadioSelect,
            "alert_push_to": forms.RadioSelect,
            "alert_sms_extra": forms.Textarea(attrs={"rows": 2, "placeholder": "01711-223344"}),
        }

    # Fields older forms may not send: keep the current value then.
    OPTIONAL = ("screen_bg_light", "alert_email_to", "alert_email_language", "alert_sms_to", "alert_sms_language",
                "alert_push_to")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.OPTIONAL:
            self.fields[name].required = False

    def _keep(self, name):
        return self.cleaned_data.get(name) or getattr(self.instance, name)

    def clean_screen_bg_light(self):
        return self._keep("screen_bg_light")

    def clean_alert_email_to(self):
        return self._keep("alert_email_to")

    def clean_alert_email_language(self):
        return self._keep("alert_email_language")

    def clean_alert_sms_to(self):
        return self._keep("alert_sms_to")

    def clean_alert_push_to(self):
        return self._keep("alert_push_to")

    def clean_alert_sms_language(self):
        return self._keep("alert_sms_language")

    def clean_alert_sms_extra(self):
        if "alert_sms_extra" not in self.data:  # an older form: keep what is saved
            return self.instance.alert_sms_extra
        text = self.cleaned_data.get("alert_sms_extra", "")
        bad = sms.invalid_numbers(text)
        if bad:
            raise forms.ValidationError(_("These don't look like mobile numbers: %(list)s") % {"list": ", ".join(bad)})
        return "\n".join(dict.fromkeys(sms.normalize(n) for n in sms.split_numbers(text)))

    def clean_alert_email_extra(self):
        from .notifications import invalid_addresses, split_addresses
        text = self.cleaned_data.get("alert_email_extra", "")
        bad = invalid_addresses(text)
        if bad:
            raise forms.ValidationError(_("These don't look like email addresses: %(list)s") % {"list": ", ".join(bad)})
        return "\n".join(split_addresses(text))

    def save(self, commit=True):
        # Delete replaced or cleared logo files so they don't use up storage.
        for field in ("logo", "extra_logo"):
            if field in self.changed_data:
                old = Organization.objects.filter(pk=self.instance.pk).values_list(field, flat=True).first()
                if old:
                    self.instance._meta.get_field(field).storage.delete(old)
        return super().save(commit)


class OrganizationAdminForm(forms.ModelForm):
    """What a platform superuser controls: the tenant itself, not its branding."""

    class Meta:
        model = Organization
        fields = ["name", "alt_name", "storage_quota_mb", "is_active"]


class NewMemberForm(forms.Form):
    username = forms.CharField(label=_("Username"), max_length=150)
    first_name = forms.CharField(label=_("Full name"), max_length=150, required=False)
    email = forms.EmailField(label=_("Email"), required=False)
    phone = phone_field()
    password = forms.CharField(label=_("Password"), widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                               required=False, help_text=_("Needed for a new account. Share it with the person "
                                                           "privately; they can change it after signing in."))
    role = forms.ChoiceField(label=_("Role"), choices=Membership.Role.choices, initial=Membership.Role.EDITOR,
                             widget=forms.RadioSelect)

    def __init__(self, *args, organization, can_attach_existing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.can_attach_existing = can_attach_existing
        self.existing_user = None
        if can_attach_existing:
            self.fields["username"].help_text = _("If this username already exists, that account is added "
                                                  "to this organization and the other fields are ignored.")

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        user = get_user_model().objects.filter(username__iexact=username).first()
        if user:
            if user.memberships.filter(organization=self.organization).exists():
                raise forms.ValidationError(_("This person is already a member."))
            orphan = not user.is_superuser and not user.memberships.exists()
            if not (self.can_attach_existing or orphan):
                raise forms.ValidationError(_("This username is taken. Choose another one."))
            self.existing_user = user
        return username

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip()
        if email and users_with_email(email).exists():
            raise forms.ValidationError(_("Another account already uses this email address."))
        return email

    def clean_phone(self):
        return clean_phone_value(self.cleaned_data.get("phone"))

    def clean(self):
        data = super().clean()
        if self.existing_user:
            self.errors.pop("email", None)  # ignored for existing accounts anyway
            self.errors.pop("phone", None)
        if not self.existing_user and "username" in data:
            password = data.get("password")
            if not password:
                self.add_error("password", _("Set a password for the new account."))
            else:
                try:
                    password_validation.validate_password(password)
                except forms.ValidationError as e:
                    self.add_error("password", e)
        return data

    def save(self):
        data = self.cleaned_data
        user = self.existing_user
        if user is not None and not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
        if user is None:
            user = get_user_model().objects.create_user(
                username=data["username"], password=data["password"], email=data.get("email", ""),
                first_name=data.get("first_name", ""))
            if data.get("phone"):
                Profile.objects.update_or_create(user=user, defaults={"phone": data["phone"]})
        return Membership.objects.create(user=user, organization=self.organization, role=data["role"])


class MemberRoleForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ["role"]
        widgets = {"role": forms.RadioSelect}


class AccountDetailsForm(forms.ModelForm):
    """Name, email, photo and mobile number of an account.

    The email is where "forgot password" links go; the photo is the picture
    shown beside the person's name.
    """

    phone = phone_field()
    photo = photo_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].initial = Profile.phone_of(self.instance) if self.instance.pk else ""

    class Meta:
        model = get_user_model()
        fields = ["first_name", "email", "photo"]
        labels = {"first_name": _("Full name"), "email": _("Email")}
        help_texts = {"email": _("Used to sign in and to send a reset link if the password is forgotten.")}

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip()
        if email and users_with_email(email, exclude_pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Another account already uses this email address."))
        return email

    def clean_phone(self):
        if "phone" not in self.data:  # an older form: keep what is saved
            return self.fields["phone"].initial
        return clean_phone_value(self.cleaned_data.get("phone"))

    def clean_photo(self):
        return clean_photo(self.cleaned_data.get("photo"))

    def save(self, commit=True):
        user = super().save(commit)
        if commit:
            Profile.objects.update_or_create(user=user, defaults={"phone": self.cleaned_data.get("phone", "")})
        return user


class AllauthLoginForm(AllauthBaseLoginForm):
    """The sign-in form.

    allauth's own login form, so the credential handling is allauth's: the box
    is matched as a username or as an email address, the attempt is counted
    against allauth's rate limit, and the attempt is recorded.

    The field keeps allauth's name ("login") but is shown as
    "Username or email", which is what it accepts.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["login"]
        field.label = _("Username or email")
        field.max_length = 254
        field.widget.attrs.update({
            "placeholder": _("Username or email"),
            "autocomplete": "username",
            "maxlength": "254",
        })


def start_activation(request, user):
    """Lock a new account until its address is proved, and email the code."""
    _row, code = issue_code(user)
    request.session[ACTIVATION_SESSION_KEY] = user.email
    try:
        send_activation_email(user, code, request)
        request.session.pop(ACTIVATION_FAILED_KEY, None)
    except Exception:
        # The account and its code are kept: a mail server having a bad
        # day must not destroy an account or leave the address taken by
        # a ghost. The person is told to ask for a new code.
        logger.exception("Could not send the activation email to %s", user.email)
        request.session[ACTIVATION_FAILED_KEY] = True


class SocialSignupForm(AllauthSocialSignupForm):
    """The last step of a social sign-up, when the provider's answer falls short.

    allauth shows it when the address is already taken, or when the provider
    did not share one. The page says something different for each.
    """

    @property
    def email_taken(self):
        """Does the address the provider gave already belong to an account?"""
        email = self.initial.get("email")
        return bool(email) and users_with_email(email).exists()

    def validate_unique_email(self, value):
        """allauth's own message says to connect the provider afterwards,
        which this app has no button for."""
        if users_with_email(value).exists():
            raise forms.ValidationError(_("Another account already uses this email address."))
        return super().validate_unique_email(value)

    def custom_signup(self, request, user):
        """Ask for the six-digit code when the address was typed in here.

        The provider vouches only for the address it gave. One typed into
        this form could be anybody's.
        """
        super().custom_signup(request, user)
        given = self.initial.get("email") or ""
        if user.email.lower() != given.lower():
            start_activation(request, user)


class AllauthSignupForm(BaseSignupForm):
    """The public sign-up form.

    The same four things the app has always asked for: a name, an email
    address, a password, and the password again. The username is worked out
    from the email address, so nobody has to invent one and remember it.

    This subclasses allauth's *base* signup form rather than its `SignupForm`
    on purpose. `SignupForm` would replace these two password fields with
    allauth's own, which carry the list of password rules as help text under
    the box; the app shows that list as a strength meter instead.

    The account is created straight away, but it does not grant access: the
    person then says which organization they work for, and an admin of that
    organization decides the role before they can work.
    """

    # allauth's signup view reads this off the form.
    by_passkey = False

    first_name = forms.CharField(label=_("Full name"), max_length=150)
    email = forms.EmailField(label=_("Email"))
    password1 = forms.CharField(label=_("Password"),
                                 widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password2 = forms.CharField(label=_("Repeat password"),
                                widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def clean_email(self):
        """One address, one account. The comparison ignores the case."""
        email = self.cleaned_data["email"].strip()
        if users_with_email(email).exists():
            raise forms.ValidationError(_("Another account already uses this email address."))
        return email

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", _("The two passwords do not match."))
        elif p1:
            try:
                password_validation.validate_password(p1)
            except forms.ValidationError as e:
                self.add_error("password1", e)
        return data

    def custom_signup(self, request, user):
        """Give the new account its activation code, and email it.

        allauth calls this once the account has been saved. The code and the
        email are the app's own: the account cannot be used until the address
        has been proved.
        """
        super().custom_signup(request, user)
        start_activation(request, user)


class JoinOrganizationForm(forms.Form):
    """The second step of sign-up: which office, and what the person wants to do.

    The account already exists by now. Filling this in sends a request to an
    admin of that organization, who decides the real role.
    """

    organization = forms.ModelChoiceField(
        label=_("Organization"), queryset=Organization.objects.none(),
        help_text=_("Which office or department you work for."))
    requested_role = forms.ChoiceField(
        label=_("What would you like to do?"), choices=Membership.Role.choices, initial=Membership.Role.EDITOR,
        widget=forms.RadioSelect,
        help_text=_("An admin reviews every request and decides the final role."))

    def __init__(self, *args, organizations=None, **kwargs):
        super().__init__(*args, **kwargs)
        if organizations is not None:
            self.fields["organization"].queryset = organizations

    def save(self, user):
        """Record the request. Returns the request."""
        data = self.cleaned_data
        return RegistrationRequest.objects.create(
            user=user, organization=data["organization"], requested_role=data["requested_role"])


class ActivateForm(forms.Form):
    """The six-digit code somebody emailed us, and which account it is for.

    The address is asked for as well, so the code can be typed on a different
    device or in a different browser from the one that signed up.
    """

    email = forms.EmailField(label=_("Email"), max_length=254)
    code = forms.CharField(
        label=_("Activation code"), max_length=6, min_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code",
                                      "class": "otp-input", "maxlength": "6"}))

    def clean_code(self):
        code = re.sub(r"\D", "", self.cleaned_data["code"])  # people paste "123 456"
        if len(code) != 6:
            raise forms.ValidationError(_("The code has six digits."))
        return code


class ResendActivationForm(forms.Form):
    """Just the address, for asking for a new code."""

    email = forms.EmailField(label=_("Email"), max_length=254)


class PasswordResetRequestForm(AuthPasswordResetForm):
    """The "forgot password" form, which also helps people who signed in with Google.

    Django's own ``PasswordResetForm`` only emails an account that already has
    a usable password: ``get_users()`` skips anyone without one. An account
    created through Google / Microsoft / Facebook / GitHub has *no* password at
    all — allauth sets an unusable one — so those people never receive a reset
    email, and the page quietly says "check your email" while sending nothing.

    This form includes them. Setting a password through the emailed link is
    exactly what such a person needs: afterwards they can sign in with either
    their provider or an email-and-password, and nothing about the provider
    sign-in changes.
    """

    def get_users(self, email):
        """Every active account for this address, whether or not it has a password.

        The address comparison is case-insensitive, matching the rest of the app
        (an account can be typed in any case).
        """
        from django.contrib.auth import get_user_model

        email_field = get_user_model().get_email_field_name()
        return get_user_model()._default_manager.filter(
            **{f"{email_field}__iexact": email, "is_active": True})
