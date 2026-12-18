import hashlib
import json
import os
import re
import uuid
import datetime
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .avatars import colour_for, ring_for
from .layouts import LAYOUT_CHOICES, zone_count

hex_color = RegexValidator(r"^#[0-9a-fA-F]{6}$", _("Use a colour like #1f3a5f."))

SCREEN_SLUG_MIN = 3
SCREEN_SLUG_MAX = 60
SCREEN_SLUG_RESERVED = {
    "admin", "api", "data", "display", "edit", "login", "logout", "media",
    "new", "preview", "settings", "static",
}
_SCREEN_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_UUID_SHAPE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def validate_screen_slug(value):
    """A custom screen address: lowercase letters, digits and single hyphens."""
    if not value:
        return
    if len(value) < SCREEN_SLUG_MIN:
        raise ValidationError(
            _("Use at least %(n)s characters for the screen address.") % {"n": SCREEN_SLUG_MIN})
    if len(value) > SCREEN_SLUG_MAX:
        raise ValidationError(
            _("Keep the screen address to %(n)s characters or fewer.") % {"n": SCREEN_SLUG_MAX})
    if not _SCREEN_SLUG_RE.match(value):
        raise ValidationError(
            _("Use lowercase letters, numbers and single hyphens only, with no hyphen at either end."))
    if value in SCREEN_SLUG_RESERVED:
        raise ValidationError(_("That screen address is reserved. Choose another one."))
    if value.isdigit() or _UUID_SHAPE_RE.match(value):
        raise ValidationError(_("That screen address is reserved. Choose another one."))


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogg", ".mov"}


def _org_folder(instance, folder):
    org_id = instance.pk if isinstance(instance, Organization) else instance.organization_id
    return f"org_{org_id or 'new'}/{folder}"


def branding_upload_to(instance, filename):
    return f"{_org_folder(instance, 'branding')}/{filename}"


def library_upload_to(instance, filename):
    return f"{_org_folder(instance, 'library')}/{timezone.now():%Y/%m}/{filename}"


def avatar_upload_to(instance, filename):
    """Photos live under the person's own folder, named after them."""
    return f"avatars/{instance.pk or 'new'}/{filename}"


def _remove_stored_file(storage, name):
    """Take a file off the disk, if it is there."""
    if name:
        try:
            storage.delete(name)
        except OSError:
            pass


class User(AbstractUser):
    """A person who can use the app.

    Django's own user model has no photo, and the photo is the one thing a
    person wants to make their own, so the app carries its own user model
    rather than bolting the picture onto a side table.
    """

    photo = models.ImageField(_("profile photo"), upload_to=avatar_upload_to, blank=True)
    # Left empty unless somebody picks a colour of their own; otherwise it is
    # worked out from the name, so it never needs tidying up.
    avatar_color = models.CharField(_("avatar colour"), max_length=7, blank=True)

    def __str__(self):
        return self.get_full_name() or self.get_username()

    @property
    def initials(self):
        """The letters shown when there is no photo: first of the first name and
        first of the last name, so "Abdul Karim" reads as "AK"."""
        first = (self.first_name or "").strip()
        last = (self.last_name or "").strip()
        if first and last:
            return (first[0] + last[0]).upper()
        name = (first or last or self.get_username()).strip()
        return name[:1].upper() if name else "?"

    @property
    def avatar_bg(self):
        """The colour of the circle behind the initials."""
        return self.avatar_color or colour_for(self.get_username())

    @property
    def avatar_ring(self):
        """The slightly darker ring that goes around the circle."""
        if self.avatar_color:
            return self.avatar_color
        return ring_for(self.get_username())

    @property
    def has_photo(self):
        return bool(self.photo)

    def save(self, *args, **kwargs):
        # A replaced or removed photo leaves the old file behind on disk, so
        # it is cleaned up here rather than filling the media folder up.
        # The old file is only removed once the new one is safely stored: the
        # two can end up with the same name, and deleting first would take
        # the new picture away with it.
        previous = ""
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).values_list("photo", flat=True).first() or ""
        super().save(*args, **kwargs)
        current = self.photo.name if self.photo else ""
        if previous and previous != current:
            _remove_stored_file(self.photo.storage, previous)



class Organization(models.Model):
    """A tenant: one office or department with its own boards, contents, branding and people."""

    name = models.CharField(_("organization name"), max_length=200, default="My Organization")
    alt_name = models.CharField(_("alternate name"), max_length=200, blank=True,
                                help_text=_("Shown under the name, for example in a second language."))
    logo = models.ImageField(_("logo"), upload_to=branding_upload_to, blank=True)
    extra_logo = models.ImageField(_("second logo"), upload_to=branding_upload_to, blank=True)

    header_bg = models.CharField(_("header background"), max_length=7, default="#14532d", validators=[hex_color])
    header_fg = models.CharField(_("header text"), max_length=7, default="#ffffff", validators=[hex_color])
    headline_bg = models.CharField(_("headline background"), max_length=7, default="#166534", validators=[hex_color])
    headline_fg = models.CharField(_("headline text"), max_length=7, default="#ffffff", validators=[hex_color])
    ticker_bg = models.CharField(_("ticker background"), max_length=7, default="#b91c1c", validators=[hex_color])
    ticker_fg = models.CharField(_("ticker text"), max_length=7, default="#ffffff", validators=[hex_color])
    screen_bg = models.CharField(_("screen background (dark theme)"), max_length=7, default="#0f172a",
                                 validators=[hex_color])
    screen_bg_light = models.CharField(_("screen background (light theme)"), max_length=7, default="#f1f5f9",
                                       validators=[hex_color])

    class AlertEmailTo(models.TextChoices):
        ADMINS = "admins", _("All admins")
        MEMBERS = "members", _("All members (admins and editors)")

    alert_email_enabled = models.BooleanField(_("email when an emergency alert starts"), default=False)
    alert_email_to = models.CharField(_("send to"), max_length=10, choices=AlertEmailTo.choices,
                                      default=AlertEmailTo.ADMINS)
    alert_email_extra = models.TextField(
        _("also send to"), blank=True,
        help_text=_("Other addresses, such as a security desk. One per line or separated by commas."))
    alert_email_language = models.CharField(_("email language"), max_length=5, choices=settings.LANGUAGES,
                                            default="en")

    alert_sms_enabled = models.BooleanField(_("text (SMS) when an emergency alert starts"), default=False)
    alert_sms_to = models.CharField(_("send to"), max_length=10, choices=AlertEmailTo.choices,
                                    default=AlertEmailTo.ADMINS)
    alert_sms_extra = models.TextField(
        _("also text"), blank=True,
        help_text=_("Other mobile numbers, such as a security desk. One per line or separated by commas."))
    alert_sms_language = models.CharField(_("SMS language"), max_length=5, choices=settings.LANGUAGES, default="en",
                                          help_text=_("Bangla texts fit fewer letters in each SMS, so they cost more."))

    alert_push_enabled = models.BooleanField(_("push notification when an emergency alert starts"), default=False)
    alert_push_to = models.CharField(_("send to"), max_length=10, choices=AlertEmailTo.choices,
                                     default=AlertEmailTo.MEMBERS)

    storage_quota_mb = models.PositiveIntegerField(_("storage quota (MB)"), default=2048)
    is_active = models.BooleanField(_("active"), default=True,
                                    help_text=_("Inactive organizations cannot sign in and their screens go blank."))
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("organization")
        verbose_name_plural = _("organizations")

    def __str__(self):
        return self.name

    def storage_used_bytes(self):
        return self.assets.aggregate(total=Sum("file_size"))["total"] or 0

    def storage_percent(self):
        quota = self.storage_quota_mb * 1024 * 1024
        return min(100, round(self.storage_used_bytes() * 100 / quota, 1)) if quota else 0


class Membership(models.Model):
    """Gives a user a role in one organization."""

    class Role(models.TextChoices):
        ADMIN = "admin", _("Admin")
        EDITOR = "editor", _("Editor")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(_("role"), max_length=10, choices=Role.choices, default=Role.EDITOR)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["organization__name"]
        constraints = [models.UniqueConstraint(fields=["user", "organization"], name="one_membership_per_org")]

    def __str__(self):
        return f"{self.user} @ {self.organization} ({self.role})"

    @property
    def is_admin(self):
        return self.role == self.Role.ADMIN


class PushSubscription(models.Model):
    """One browser on one device that agreed to show this person's alert notifications."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    device = models.CharField(_("device"), max_length=120, blank=True)
    language = models.CharField(max_length=5, default="en")
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} on {self.device or 'a browser'}"

    def info(self):
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}


class Profile(models.Model):
    """Extra details about a person that Django's user model doesn't have."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    phone = models.CharField(_("mobile number"), max_length=20, blank=True,
                             help_text=_("For emergency alert texts (SMS), if your organization uses them."))

    def __str__(self):
        return f"{self.user} profile"

    @classmethod
    def phone_of(cls, user):
        return cls.objects.filter(user=user).values_list("phone", flat=True).first() or ""


class AccountActivation(models.Model):
    """Email activation for an account somebody created for themselves.

    One row per self-registered account. ``User.is_active`` means something
    else entirely: it is the switch an organization admin uses to turn an
    account off. Both conditions can hold at once, and neither replaces the
    other. An account with no row at all needs no activation: either it was
    activated already, or an admin created it.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="activation")
    code_hash = models.CharField(_("activation code"), max_length=128, blank=True)
    link_nonce = models.CharField(_("link nonce"), max_length=64, blank=True)
    attempts_used = models.PositiveSmallIntegerField(_("wrong codes tried"), default=0)
    expires_at = models.DateTimeField(_("expires"), null=True, blank=True)
    sent_at = models.DateTimeField(_("sent at"), null=True, blank=True)
    activated_at = models.DateTimeField(_("activated at"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("account activation")
        verbose_name_plural = _("account activations")

    def __str__(self):
        return f"{self.user} activation"

    @property
    def is_activated(self):
        return self.activated_at is not None

    @property
    def is_expired(self):
        return bool(self.expires_at and self.expires_at <= timezone.now())

    @property
    def is_locked(self):
        return self.attempts_used >= settings.ACTIVATION_MAX_ATTEMPTS


class RegistrationRequest(models.Model):
    """A person asking to join an organization.

    Anyone can fill in the registration form, but nobody gains access on their
    own: an admin of the organization reviews the request and decides the role.
    The account is created straight away, so the person can sign in and see
    "waiting for approval"; the membership only appears when it is approved.
    """

    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting for review")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="registration_requests")
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="registration_request")
    status = models.CharField(_("status"), max_length=10, choices=Status.choices, default=Status.PENDING,
                              db_index=True)
    requested_role = models.CharField(_("role asked for"), max_length=10, choices=Membership.Role.choices,
                                       default=Membership.Role.EDITOR,
                                       help_text=_("What the person would like to do. An admin decides the final role."))
    # What the admin granted, which may differ from what was asked for.
    granted_role = models.CharField(_("role given"), max_length=10, choices=Membership.Role.choices, blank=True)
    note = models.CharField(_("note"), max_length=300, blank=True,
                             help_text=_("A short reason, shown to the person who asked."))
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="reviewed_registrations")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("registration request")
        verbose_name_plural = _("registration requests")
        indexes = [models.Index(fields=["organization", "status", "-created_at"])]

    def __str__(self):
        return f"{self.user} @ {self.organization} ({self.get_status_display()})"

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    def approve(self, reviewer, role):
        """Give the person the role and let them into the organization."""
        role = role or self.requested_role
        Membership.objects.update_or_create(
            user=self.user, organization=self.organization, defaults={"role": role})
        self.status = self.Status.APPROVED
        self.granted_role = role
        self.reviewed_by = reviewer
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "granted_role", "reviewed_by", "reviewed_at"])
        return role


class Notification(models.Model):
    """One in-app notification for one person.

    Delivered through the dashboard bell. A row belongs to exactly one recipient,
    so isolation is structural: a person can only ever query their own rows. The
    text is composed from ``kind`` and ``payload`` at read time (see
    :meth:`title_for` / :meth:`body_for`), so it is shown in whatever language the
    reader is using rather than frozen in the language of whoever triggered it.

    ``dedupe_key`` is unique per recipient: creating the same notification twice
    (a resubmitted request, a double click, a status "changed" back to the same
    value) updates nothing and never adds a second row.
    """

    class Kind(models.TextChoices):
        SIGNUP_REQUEST = "signup_request", _("New sign-up request")
        REQUEST_APPROVED = "request_approved", _("Request approved")
        REQUEST_REJECTED = "request_rejected", _("Request rejected")

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                  related_name="notifications")
    organization = models.ForeignKey("Organization", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="notifications")
    kind = models.CharField(_("kind"), max_length=20, choices=Kind.choices, db_index=True)
    # A stable per-recipient identity for the event, so it can only be created once.
    dedupe_key = models.CharField(max_length=120, blank=True)
    # The details behind the message, e.g. {"person": "Rina", "org": "Map Office",
    # "role": "editor", "note": "Wrong office"}. Composed into text at read time.
    payload = models.JSONField(default=dict, blank=True)
    # Where clicking the notification takes this recipient.
    url = models.CharField(max_length=500, blank=True)
    # The request this is about, when there is one (kept if the request is deleted).
    registration = models.ForeignKey("RegistrationRequest", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="notifications")
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(_("read at"), null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("notification")
        verbose_name_plural = _("notifications")
        indexes = [models.Index(fields=["recipient", "read_at"])]
        constraints = [
            models.UniqueConstraint(fields=["recipient", "dedupe_key"],
                                    condition=~Q(dedupe_key=""),
                                    name="uniq_notification_dedupe"),
        ]

    def __str__(self):
        return f"{self.recipient} · {self.get_kind_display()}"

    @property
    def is_read(self):
        return self.read_at is not None

    def mark_read(self):
        """Mark as read, once. Returns True if this call changed anything."""
        if self.read_at is not None:
            return False
        self.read_at = timezone.now()
        self.save(update_fields=["read_at"])
        return True

    def target_url(self):
        """Where clicking this notification should go.

        Computed from the notification's own organization rather than trusting a
        stored string, so a link is always correct even for rows created before
        the organization was pinned into the URL. An admin may belong to more
        than one organization; the request list shows one at a time, so the
        organization is carried as ``?org=`` — otherwise the link can open a
        different (empty) organization and read "Nobody is waiting".
        """
        from django.urls import reverse

        if self.kind == self.Kind.SIGNUP_REQUEST and self.organization_id:
            return reverse("registration_list") + f"?org={self.organization_id}"
        if self.kind == self.Kind.REQUEST_APPROVED:
            return reverse("dashboard") + (f"?org={self.organization_id}" if self.organization_id else "")
        if self.kind == self.Kind.REQUEST_REJECTED:
            return reverse("no_organization")
        return self.url or ""

    # -- display text, composed in the reader's language ---------------------
    def title_for(self):
        from django.utils.translation import gettext
        if self.kind == self.Kind.SIGNUP_REQUEST:
            return gettext("New sign-up request")
        if self.kind == self.Kind.REQUEST_APPROVED:
            return gettext("Request approved")
        return gettext("Request rejected")

    def body_for(self):
        from django.utils.translation import gettext
        data = self.payload or {}
        person = data.get("person") or gettext("Someone")
        org = data.get("org") or gettext("your organization")
        if self.kind == self.Kind.SIGNUP_REQUEST:
            role = data.get("role")
            asked = _role_phrase(role) if role else gettext("a role")
            return gettext("%(person)s asked to join %(org)s as %(role)s.") % {
                "person": person, "org": org, "role": asked}
        if self.kind == self.Kind.REQUEST_APPROVED:
            role = data.get("role")
            granted = _role_phrase(role) if role else gettext("a member")
            return gettext("You can now work in %(org)s as %(role)s.") % {"org": org, "role": granted}
        note = (data.get("note") or "").strip()
        if note:
            return gettext("Your request to join %(org)s was turned down: %(note)s") % {
                "org": org, "note": note}
        return gettext("Your request to join %(org)s was turned down.") % {"org": org}


def _role_phrase(role):
    """'admin'/'editor' as it reads inside a sentence, in the current language."""
    from django.utils.translation import gettext
    return {"admin": gettext("an admin"), "editor": gettext("an editor")}.get(role, gettext("a member"))


class Asset(models.Model):
    """One piece of content in the library: a text notice, an image or a video."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="assets")

    class Kind(models.TextChoices):
        TEXT = "text", _("Text")
        IMAGE = "image", _("Image")
        VIDEO = "video", _("Video")

    class Align(models.TextChoices):
        LEFT = "left", _("Left")
        CENTER = "center", _("Centre")

    name = models.CharField(_("name"), max_length=200)
    kind = models.CharField(_("type"), max_length=10, choices=Kind.choices)
    text = models.TextField(_("text"), blank=True)
    text_align = models.CharField(_("text alignment"), max_length=10, choices=Align.choices, default=Align.CENTER)
    text_size = models.PositiveSmallIntegerField(
        _("text size"), default=100, help_text=_("Percent of the normal size, 50 to 300."))
    file = models.FileField(_("file"), upload_to=library_upload_to, blank=True)
    file_size = models.PositiveBigIntegerField(default=0, editable=False)
    tags = models.CharField(_("tags"), max_length=200, blank=True, help_text=_("Comma separated, for searching."))
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("content")
        verbose_name_plural = _("contents")

    def __str__(self):
        return self.name

    @staticmethod
    def kind_for_filename(filename):
        ext = os.path.splitext(filename)[1].lower()
        if ext in IMAGE_EXTENSIONS:
            return Asset.Kind.IMAGE
        if ext in VIDEO_EXTENSIONS:
            return Asset.Kind.VIDEO
        return None

    def save(self, *args, **kwargs):
        if self.file:
            try:
                self.file_size = self.file.size
            except (FileNotFoundError, OSError):
                pass
        else:
            self.file_size = len(self.text.encode())
        super().save(*args, **kwargs)

    @property
    def url(self):
        return self.file.url if self.file else ""

    @property
    def tag_list(self):
        return [t.strip() for t in self.tags.split(",") if t.strip()]


class Playlist(models.Model):
    """A notice set: an ordered list of contents shown in one zone of a board."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="playlists")

    class Mode(models.TextChoices):
        SLIDESHOW = "slideshow", _("Slideshow: one at a time")
        SCROLL = "scroll", _("Scroll: continuous vertical scroll")
        SINGLE = "single", _("Single: first item only")

    class Transition(models.TextChoices):
        FADE = "fade", _("Fade")
        SLIDE = "slide", _("Slide")
        ZOOM = "zoom", _("Zoom")
        NONE = "none", _("None")

    class Fit(models.TextChoices):
        CONTAIN = "contain", _("Fit whole picture")
        COVER = "cover", _("Fill the zone (may crop)")

    name = models.CharField(_("name"), max_length=200)
    description = models.CharField(_("description"), max_length=300, blank=True)
    mode = models.CharField(_("display mode"), max_length=12, choices=Mode.choices, default=Mode.SLIDESHOW)
    transition = models.CharField(_("transition"), max_length=10, choices=Transition.choices, default=Transition.FADE)
    default_duration = models.PositiveSmallIntegerField(_("seconds per item"), default=10)
    scroll_speed = models.PositiveSmallIntegerField(
        _("scroll speed"), default=40, help_text=_("Pixels per second in scroll mode."))
    fit = models.CharField(_("picture fit"), max_length=10, choices=Fit.choices, default=Fit.CONTAIN)
    show_captions = models.BooleanField(_("show captions"), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = _("notice set")
        verbose_name_plural = _("notice sets")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("playlist_edit", args=[self.pk])

    def live_items(self, now=None):
        now = now or timezone.now()
        return (
            self.items.select_related("asset")
            .filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now))
            .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        )


class PlaylistItem(models.Model):
    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE, related_name="items")
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="playlist_items")
    order = models.PositiveIntegerField(default=0)
    duration = models.PositiveSmallIntegerField(_("seconds"), null=True, blank=True,
                                                help_text=_("Leave empty to use the notice set default."))
    caption = models.CharField(_("caption"), max_length=300, blank=True)
    starts_at = models.DateTimeField(_("show from"), null=True, blank=True)
    ends_at = models.DateTimeField(_("show until"), null=True, blank=True)

    class Meta:
        ordering = ["order", "pk"]

    def __str__(self):
        return f"{self.playlist} / {self.asset}"

    def status(self, now=None):
        now = now or timezone.now()
        if self.starts_at and self.starts_at > now:
            return "scheduled"
        if self.ends_at and self.ends_at <= now:
            return "expired"
        return "live"


class Board(models.Model):
    """A physical screen. Its display page is opened at /display/<token>/."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="boards")

    class Orientation(models.TextChoices):
        LANDSCAPE = "landscape", _("Landscape")
        PORTRAIT = "portrait", _("Portrait")

    class TickerSpeed(models.IntegerChoices):
        SLOW = 40, _("Slow")
        NORMAL = 80, _("Normal")
        FAST = 140, _("Fast")

    name = models.CharField(_("name"), max_length=200)
    location = models.CharField(_("location"), max_length=200, blank=True)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    screen_slug = models.SlugField(
        _("custom screen address"), max_length=SCREEN_SLUG_MAX, blank=True, default="",
        validators=[validate_screen_slug],
        help_text=_("Optional. Use lowercase letters, numbers and hyphens, for example lobby-tv. "
                    "Leave empty to keep the private default link."))
    screen_password_hash = models.CharField(_("screen password hash"), max_length=256, blank=True, editable=False)
    screen_password_version = models.UUIDField(default=uuid.uuid4, editable=False)
    screen_password_set_at = models.DateTimeField(_("screen password changed"), null=True, blank=True, editable=False)
    layout = models.CharField(_("layout"), max_length=20, choices=LAYOUT_CHOICES, default="full")
    orientation = models.CharField(_("orientation"), max_length=10, choices=Orientation.choices,
                                   default=Orientation.LANDSCAPE)

    show_header = models.BooleanField(_("show header with logos"), default=True)
    title = models.CharField(_("header title"), max_length=200, blank=True,
                             help_text=_("Leave empty to show the organization name."))
    show_headline = models.BooleanField(_("show headline"), default=False)
    headline = models.TextField(_("headline"), blank=True)
    show_ticker = models.BooleanField(_("show scrolling ticker"), default=False)
    ticker_text = models.TextField(_("ticker text"), blank=True,
                                   help_text=_("One message per line; they scroll one after another."))
    ticker_speed = models.PositiveSmallIntegerField(_("ticker speed"), choices=TickerSpeed.choices,
                                                    default=TickerSpeed.NORMAL)
    show_clock = models.BooleanField(_("show clock"), default=True)
    show_date = models.BooleanField(_("show date"), default=True)
    clock_locale = models.CharField(_("clock and date language"), max_length=10,
                                    choices=[("en-GB", "English"), ("bn-BD", "বাংলা")], default="en-GB")

    class ScreenTheme(models.TextChoices):
        DARK = "dark", _("Dark")
        LIGHT = "light", _("Light")
        AUTO = "auto", _("Automatic")

    screen_theme = models.CharField(
        _("screen theme"), max_length=10, choices=ScreenTheme.choices, default=ScreenTheme.DARK,
        help_text=_("Automatic is light during the day and dark at night, by the screen's own clock."))
    dark_from = models.TimeField(_("dark from"), default=datetime.time(18, 0))
    dark_until = models.TimeField(_("dark until"), default=datetime.time(6, 0))

    alert_active = models.BooleanField(_("emergency alert on"), default=False)
    alert_text = models.TextField(_("emergency alert text"), blank=True)
    alert_starts_at = models.DateTimeField(_("alert starts"), null=True, blank=True,
                                           help_text=_("Leave empty to start straight away."))
    alert_ends_at = models.DateTimeField(_("alert ends"), null=True, blank=True,
                                         help_text=_("Leave empty to keep it on until you switch it off."))

    class AlertSound(models.TextChoices):
        NONE = "none", _("No sound")
        CHIME = "chime", _("Chime")
        BEEPS = "beeps", _("Beeps")
        SIREN = "siren", _("Siren")

    class AlertSoundRepeat(models.TextChoices):
        SHORT = "short", _("About 10 seconds when it starts")
        MINUTE = "minute", _("A short burst every minute")
        CONTINUOUS = "continuous", _("Nonstop while it shows")

    alert_sound = models.CharField(_("alert sound"), max_length=10, choices=AlertSound.choices,
                                   default=AlertSound.NONE)
    alert_sound_repeat = models.CharField(_("play the sound"), max_length=12, choices=AlertSoundRepeat.choices,
                                          default=AlertSoundRepeat.SHORT)
    # When the "alert started" email went out for the current alert. Cleared
    # whenever an alert is switched on or rescheduled, so each run emails once.
    alert_notified_at = models.DateTimeField(null=True, blank=True, editable=False)
    alert_volume = models.PositiveSmallIntegerField(_("volume"), default=80,
                                                    validators=[MinValueValidator(10), MaxValueValidator(100)])

    is_active = models.BooleanField(_("active"), default=True)
    last_seen = models.DateTimeField(null=True, blank=True, editable=False)
    last_seen_ip = models.GenericIPAddressField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("notice board")
        verbose_name_plural = _("notice boards")
        constraints = [
            models.UniqueConstraint(fields=["screen_slug"], condition=~Q(screen_slug=""),
                                    name="uniq_board_screen_slug"),
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("board_edit", args=[self.pk])

    def get_display_url(self):
        """The public link people should use: the custom address when there is one."""
        if self.screen_slug:
            return reverse("display_slug", args=[self.screen_slug])
        return reverse("display", args=[self.token])

    def get_display_data_url(self):
        """The polling URL that goes with get_display_url(), for links and tests."""
        if self.screen_slug:
            return reverse("display_data_slug", args=[self.screen_slug])
        return reverse("display_data", args=[self.token])

    @property
    def has_screen_password(self):
        return bool(self.screen_password_hash)

    def set_screen_password(self, raw_password):
        """Keep only a slow hash, and make every screen that was unlocked ask again."""
        self.screen_password_hash = make_password(raw_password)
        self.screen_password_version = uuid.uuid4()
        self.screen_password_set_at = timezone.now()

    def clear_screen_password(self):
        """Make the link public again, and revoke every screen that was unlocked."""
        self.screen_password_hash = ""
        self.screen_password_version = uuid.uuid4()
        self.screen_password_set_at = None

    def check_screen_password(self, raw_password):
        return bool(self.screen_password_hash) and check_password(raw_password, self.screen_password_hash)

    @property
    def is_online(self):
        if not self.last_seen:
            return False
        return timezone.now() - self.last_seen < timedelta(seconds=settings.NOTICEBOARD_ONLINE_WINDOW)

    def alert_status(self, now=None):
        """off, scheduled (switched on, start time ahead), showing, or ended (end time passed)."""
        if not self.alert_active or not self.alert_text.strip():
            return "off"
        now = now or timezone.now()
        if self.alert_ends_at and self.alert_ends_at <= now:
            return "ended"
        if self.alert_starts_at and self.alert_starts_at > now:
            return "scheduled"
        return "showing"

    @property
    def alert_state(self):
        """alert_status() for templates."""
        return self.alert_status()

    def stop_alert(self):
        self.alert_active = False
        self.alert_starts_at = self.alert_ends_at = None

    def ensure_zones(self):
        """Create zone rows so there is one per area of the current layout."""
        needed = zone_count(self.layout)
        existing = set(self.zones.values_list("index", flat=True))
        Zone.objects.bulk_create([Zone(board=self, index=i) for i in range(needed) if i not in existing])
        return list(self.zones.select_related("playlist").filter(index__lt=needed).order_by("index"))


class Zone(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="zones")
    index = models.PositiveSmallIntegerField()
    playlist = models.ForeignKey(Playlist, null=True, blank=True, on_delete=models.SET_NULL, related_name="zones")

    class Meta:
        ordering = ["index"]
        constraints = [models.UniqueConstraint(fields=["board", "index"], name="unique_zone_per_board")]

    def __str__(self):
        return f"{self.board} zone {self.index + 1}"


class AlertEvent(models.Model):
    """One change to a board's emergency alert, kept as an audit trail.

    Names and the message are copied in, so the history still reads correctly
    after the board or the person is deleted or renamed."""

    class Action(models.TextChoices):
        STARTED = "started", _("Switched on")
        SCHEDULED = "scheduled", _("Scheduled")
        CHANGED = "changed", _("Changed")
        STOPPED = "stopped", _("Switched off")
        CANCELLED = "cancelled", _("Cancelled")

    class Source(models.TextChoices):
        DASHBOARD = "dashboard", _("Dashboard button")
        BOARD_FORM = "board_form", _("Board settings")

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="alert_events")
    board = models.ForeignKey(Board, null=True, blank=True, on_delete=models.SET_NULL, related_name="alert_events")
    board_name = models.CharField(max_length=200)
    action = models.CharField(max_length=10, choices=Action.choices)
    source = models.CharField(max_length=12, choices=Source.choices)
    text = models.TextField(blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    sound = models.CharField(max_length=10, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    user_name = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("alert event")
        verbose_name_plural = _("alert history")
        indexes = [models.Index(fields=["organization", "-created_at"])]

    def __str__(self):
        return f"{self.board_name}: {self.get_action_display()}"

    @property
    def is_on(self):
        return self.action in (self.Action.STARTED, self.Action.SCHEDULED, self.Action.CHANGED)

    @property
    def sound_label(self):
        return Board.AlertSound(self.sound).label if self.sound in Board.AlertSound.values else self.sound

    @classmethod
    def snapshot(cls, board):
        """What matters about a board's alert, taken before a change."""
        return {"status": board.alert_status() if board.pk else "off", "text": board.alert_text.strip(),
                "starts": board.alert_starts_at, "ends": board.alert_ends_at, "sound": board.alert_sound}

    @classmethod
    def record_change(cls, board, before, user, source):
        """Log the change from `before` (a snapshot) to the board's state now, if it is one worth logging."""
        after = cls.snapshot(board)
        was_on = before["status"] in ("showing", "scheduled")
        now_on = after["status"] in ("showing", "scheduled")
        if now_on and not was_on:
            action = cls.Action.SCHEDULED if after["status"] == "scheduled" else cls.Action.STARTED
        elif was_on and not now_on:
            action = cls.Action.CANCELLED if before["status"] == "scheduled" else cls.Action.STOPPED
        elif now_on and any(before[k] != after[k] for k in ("text", "starts", "ends", "sound")):
            action = cls.Action.CHANGED
        else:
            return None  # nothing an auditor would care about (e.g. tidying an alert that already ended)
        shown = after if now_on else before
        return cls.objects.create(
            organization=board.organization, board=board, board_name=board.name, action=action, source=source,
            text=shown["text"], starts_at=shown["starts"], ends_at=shown["ends"],
            sound=shown["sound"] if shown["sound"] != "none" else "",
            user=user if user and user.is_authenticated else None,
            user_name=(user.get_full_name() or user.get_username()) if user and user.is_authenticated else "",
        )


def payload_version(payload):
    """Short hash of a display payload; screens re-render only when it changes."""
    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha1(raw).hexdigest()[:12]


def _delete_file(field_file):
    if field_file and field_file.name:
        field_file.storage.delete(field_file.name)


def _remove_files_on_delete(sender, instance, **kwargs):
    """Free disk space when content or a logo record is deleted."""
    if sender is Asset:
        _delete_file(instance.file)
    elif sender is Organization:
        _delete_file(instance.logo)
        _delete_file(instance.extra_logo)
    elif sender is User:
        _delete_file(instance.photo)


# The signal is connected by hand rather than with the decorator, because the
# decorator form replaces the function with the return value of ``connect()``,
# which is None — leaving the function itself referenced only by the signal's
# weak reference. It is then collected, the weak reference dies, and the
# handler quietly stops running: uploaded files are no longer taken off the
# disk when a person, a logo or a piece of content is deleted.
#
# ``weak=False`` makes the signal hold the function strongly, so it stays for
# as long as the app does.
models.signals.post_delete.connect(_remove_files_on_delete, weak=False)
