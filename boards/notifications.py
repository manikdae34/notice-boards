"""Emails, text messages (SMS) and push notifications sent when an emergency alert starts.

An alert "starts" either when someone switches it on, or when a scheduled
alert reaches its start time. There is no task queue, so due alerts are
picked up by whatever comes first: a screen checking in (every few seconds),
someone opening the dashboard, or the ``send_alert_emails`` cron command.

Each alert run notifies once: ``Board.alert_notified_at`` is claimed with a
single conditional UPDATE, so two screens checking in at the same moment
can't both send. It is cleared when an alert is switched on or rescheduled.
"""

import logging
from dataclasses import dataclass
import re
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db import close_old_connections
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

from django.utils.formats import date_format
from django.utils.translation import gettext as _

from . import push, sms
from .models import AlertEvent, Board, Membership, Profile, PushSubscription

log = logging.getLogger(__name__)

ON = ("showing", "scheduled")


# ---------------------------------------------------------------- recipients

def split_addresses(text):
    return [a for a in re.split(r"[\s,;]+", text or "") if a]


def invalid_addresses(text):
    bad = []
    for address in split_addresses(text):
        try:
            validate_email(address)
        except ValidationError:
            bad.append(address)
    return bad


def alert_recipients(org):
    """Addresses that get alert emails for this organization, lower-cased and de-duplicated."""
    roles = [Membership.Role.ADMIN] if org.alert_email_to == org.AlertEmailTo.ADMINS else \
        [Membership.Role.ADMIN, Membership.Role.EDITOR]
    members = (Membership.objects.filter(organization=org, role__in=roles, user__is_active=True)
               .exclude(user__email="").values_list("user__email", flat=True))
    seen, result = set(), []
    for address in [*members, *split_addresses(org.alert_email_extra)]:
        key = address.strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(address.strip())
    return result


def _roles(org, to):
    return [Membership.Role.ADMIN] if to == org.AlertEmailTo.ADMINS else [Membership.Role.ADMIN, Membership.Role.EDITOR]


def sms_recipients(org):
    """Mobile numbers (E.164) that get alert texts, de-duplicated and capped at SMS_MAX_PER_ALERT."""
    members = (Profile.objects.filter(user__memberships__organization=org,
                                      user__memberships__role__in=_roles(org, org.alert_sms_to),
                                      user__is_active=True)
               .exclude(phone="").values_list("phone", flat=True))
    seen, result = set(), []
    for raw in [*members, *sms.split_numbers(org.alert_sms_extra)]:
        number = sms.normalize(raw)
        if number and number not in seen:
            seen.add(number)
            result.append(number)
    return result


def push_recipients(org):
    """Browser subscriptions that get alert notifications: every device each chosen person turned them on for."""
    return list(PushSubscription.objects.filter(
        user__is_active=True, user__memberships__organization=org,
        user__memberships__role__in=_roles(org, org.alert_push_to)).order_by("pk"))


def _capped(numbers):
    limit = settings.SMS_MAX_PER_ALERT
    if len(numbers) > limit:
        log.warning("Alert SMS limited to %s of %s numbers (SMS_MAX_PER_ALERT)", limit, len(numbers))
    return numbers[:limit]


# ---------------------------------------------------------------- after an alert changes

def alert_changed(board, before, request=None):
    """Call after saving a board whose alert may have changed (``before`` is AlertEvent.snapshot)."""
    after = AlertEvent.snapshot(board)
    newly_on = after["status"] in ON and before["status"] not in ON
    rescheduled = after["status"] == "scheduled" and before["starts"] != after["starts"]
    if newly_on or rescheduled:
        board.alert_notified_at = None
        Board.objects.filter(pk=board.pk).update(alert_notified_at=None)
    sent = send_if_due(board, base_url=_base_url(request))
    org = board.organization
    return {"status": after["status"], "sent": sent.emails, "texts": sent.texts, "pushes": sent.pushes,
            "recipients": len(alert_recipients(org)) if org.alert_email_enabled else 0,
            "sms_recipients": len(_capped(sms_recipients(org))) if org.alert_sms_enabled else 0,
            "push_recipients": len(push_recipients(org)) if org.alert_push_enabled else 0}


@dataclass(frozen=True)
class Sent:
    """How many emails, texts and push notifications were queued."""
    emails: int = 0
    texts: int = 0
    pushes: int = 0

    def __add__(self, other):
        return Sent(self.emails + other.emails, self.texts + other.texts, self.pushes + other.pushes)

    def __bool__(self):
        return bool(self.emails or self.texts or self.pushes)


def send_if_due(board, base_url=None, now=None):
    """Email, text and push about this board's alert if it is showing and nobody has been told yet."""
    if not board.alert_active or board.alert_notified_at is not None:
        return Sent()  # the usual case, decided without touching the database
    now = now or timezone.now()
    if board.alert_status(now) != "showing":
        return Sent()
    # Claim it. Even when notifications are off, so switching them on later
    # doesn't announce an alert that started long ago.
    claimed = Board.objects.filter(pk=board.pk, alert_notified_at__isnull=True).update(alert_notified_at=now)
    board.alert_notified_at = now
    org = board.organization
    if not claimed:
        return Sent()
    base_url = base_url or settings.NOTICEBOARD_SITE_URL
    emails = alert_recipients(org) if org.alert_email_enabled else []
    numbers = _capped(sms_recipients(org)) if org.alert_sms_enabled else []
    devices = [d.pk for d in push_recipients(org)] if org.alert_push_enabled and push.is_ready() else []
    if devices:
        _dispatch(_send_alert_push, board.pk, devices)
    if emails:
        _dispatch(_send_alert_email, board.pk, emails, base_url)
    if numbers:
        _dispatch(_send_alert_sms, board.pk, numbers, base_url)
    return Sent(len(emails), len(numbers), len(devices))


def send_due_alerts(boards=None, base_url=None):
    """Check many boards at once (dashboard, cron). Returns Sent totals."""
    if boards is None:
        boards = (Board.objects.select_related("organization")
                  .filter(alert_active=True, alert_notified_at__isnull=True))
    return sum((send_if_due(b, base_url=base_url) for b in boards), Sent())


send_due_alert_emails = send_due_alerts  # older name


# ---------------------------------------------------------------- sending

def _dispatch(func, *args):
    if not settings.NOTICEBOARD_ALERT_EMAIL_ASYNC:
        func(*args)
        return

    def run():
        try:
            func(*args)
        finally:
            close_old_connections()
    threading.Thread(target=run, name="alert-notify", daemon=True).start()


def _base_url(request):
    if request is not None:
        return request.build_absolute_uri("/").rstrip("/")
    return settings.NOTICEBOARD_SITE_URL


def _context(board, base_url, test=False):
    org = board.organization
    started = timezone.localtime(board.alert_starts_at or board.alert_notified_at or timezone.now())
    event = None if test else (
        AlertEvent.objects.filter(board=board, action__in=[AlertEvent.Action.STARTED, AlertEvent.Action.SCHEDULED,
                                                            AlertEvent.Action.CHANGED])
        .order_by("-created_at", "-pk").first())
    link = f"{base_url}{reverse('dashboard')}?org={org.pk}" if base_url else ""
    return {
        "org": org, "board": board, "text": board.alert_text, "started": started,
        "ends": timezone.localtime(board.alert_ends_at) if board.alert_ends_at else None,
        "by": event.user_name if event else "", "scheduled": bool(board.alert_starts_at),
        "link": link, "test": test,
        "to_all_members": org.alert_email_to == org.AlertEmailTo.MEMBERS,
        "timezone": timezone.get_current_timezone_name(),
    }


def _build(board, recipients, base_url, test=False):
    org = board.organization
    with translation.override(org.alert_email_language):
        ctx = _context(board, base_url, test)
        subject = " ".join(render_to_string("boards/emails/alert_started_subject.txt", ctx).split())
        text = render_to_string("boards/emails/alert_started.txt", ctx)
        html = render_to_string("boards/emails/alert_started.html", ctx)
    messages = []
    for address in recipients:  # one message each, so recipients don't see each other's addresses
        msg = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, [address],
                                     headers={"X-Priority": "1", "Importance": "high"})
        msg.attach_alternative(html, "text/html")
        messages.append(msg)
    return messages


def _send_alert_email(board_id, recipients, base_url):
    board = Board.objects.select_related("organization").filter(pk=board_id).first()
    if board is None:
        return
    try:
        with get_connection() as connection:
            sent = connection.send_messages(_build(board, recipients, base_url))
        log.info("Alert email for board %s sent to %s of %s recipients", board_id, sent, len(recipients))
    except Exception:
        log.exception("Could not send the alert email for board %s", board_id)


def send_test_email(org, user, request=None):
    """Send the alert email, marked as a test, to one person. Raises on failure so the page can say so."""
    board = org.boards.order_by("name").first() or Board(organization=org, name="Lobby")
    preview = Board(pk=board.pk, organization=org, name=board.name, location=board.location,
                    alert_text=board.alert_text.strip() or "Fire drill. Please use the stairs, not the lifts.",
                    alert_active=True, alert_notified_at=timezone.now())
    messages = _build(preview, [user.email], _base_url(request), test=True)
    with get_connection(fail_silently=False) as connection:
        connection.send_messages(messages)


# ---------------------------------------------------------------- account activation

def _activation_base_url(request):
    """The address to put in an activation email.

    The configured site address is preferred: building the address from the
    request would take it from the Host header, which a stranger can set to
    their own domain and so put the activation link on their server.
    """
    if settings.NOTICEBOARD_SITE_URL:
        return settings.NOTICEBOARD_SITE_URL
    return _base_url(request)


def send_activation_email(user, code, request=None):
    """Email a new account its activation code and link.

    Raises on failure so the page can tell the person the email did not go
    out. The account and its code are kept either way, so a temporary mail
    server problem never destroys the account.
    """
    from .activation import activation_token, get_activation  # avoids an import cycle

    row = get_activation(user)
    base_url = _activation_base_url(request)
    link = f"{base_url}{reverse('activate_link', args=[activation_token(row)])}" if base_url and row else ""
    hours = max(1, round(settings.ACTIVATION_TIMEOUT / 3600))
    # The email goes in the language the person is using right now.
    ctx = {"user": user, "code": code, "link": link, "expires_in_hours": hours,
           "site_name": "Notice Board"}
    subject = " ".join(render_to_string("boards/emails/account_activation_subject.txt", ctx).split())
    text = render_to_string("boards/emails/account_activation.txt", ctx)
    html = render_to_string("boards/emails/account_activation.html", ctx)
    msg = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, [user.email])
    msg.attach_alternative(html, "text/html")
    with get_connection(fail_silently=False) as connection:
        connection.send_messages([msg])


# ---------------------------------------------------------------- SMS

def _shorten(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:max(1, limit - 1)].rstrip() + "…"


def sms_text(board, base_url, test=False):
    """The alert as one short text, in the organization's SMS language."""
    org = board.organization
    with translation.override(org.alert_sms_language):
        where = f"{board.name} ({board.location})" if board.location else board.name
        parts = ["[%s]" % _("TEST") if test else "",
                 _("EMERGENCY ALERT, %(where)s, %(org)s:") % {"where": where, "org": org.name},
                 _shorten(board.alert_text, settings.SMS_MAX_TEXT)]
        if board.alert_ends_at:
            ends = timezone.localtime(board.alert_ends_at)
            same_day = ends.date() == timezone.localdate()
            parts.append(_("Until %(time)s.") % {"time": date_format(ends, "H:i" if same_day else "j M, H:i")})
        if base_url:
            parts.append(f"{base_url}{reverse('dashboard')}?org={org.pk}")
    return sms.plain(" ".join(p for p in parts if p))


def _send_alert_sms(board_id, numbers, base_url):
    board = Board.objects.select_related("organization").filter(pk=board_id).first()
    if board is None:
        return
    try:
        sent = sms.send_many(numbers, sms_text(board, base_url))
        log.info("Alert SMS for board %s sent to %s of %s numbers", board_id, sent, len(numbers))
    except Exception:
        log.exception("Could not send the alert SMS for board %s", board_id)


def send_test_sms(org, number, request=None):
    """Send the alert text, marked as a test, to one number. Raises SmsError on failure."""
    board = org.boards.order_by("name").first() or Board(organization=org, name="Lobby")
    preview = Board(pk=board.pk, organization=org, name=board.name, location=board.location,
                    alert_text=board.alert_text.strip() or "Fire drill. Please use the stairs, not the lifts.")
    sms.send(number, sms_text(preview, _base_url(request), test=True))


# ---------------------------------------------------------------- push notifications

def push_payload(board, language, test=False):
    """What the service worker shows. The link is relative, so it works on whatever address the site has."""
    org = board.organization
    with translation.override(language):
        title = _("Emergency alert: %(board)s") % {"board": board.name}
        if test:
            title = "[%s] %s" % (_("TEST"), title)
        lines = [" ".join((board.alert_text or "").split())[:300]]
        where = " · ".join(p for p in (board.location, org.name) if p)
        if board.alert_ends_at:
            ends = timezone.localtime(board.alert_ends_at)
            same_day = ends.date() == timezone.localdate()
            where += " · " + _("Until %(time)s.") % {"time": date_format(ends, "H:i" if same_day else "j M, H:i")}
        lines.append(where)
    return {"title": title, "body": "\n".join(lines), "url": f"{reverse('dashboard')}?org={org.pk}",
            "tag": "alert-test" if test else f"alert-{board.pk or 0}"}


def _send_alert_push(board_id, subscription_ids):
    board = Board.objects.select_related("organization").filter(pk=board_id).first()
    if board is None:
        return
    subs = PushSubscription.objects.filter(pk__in=subscription_ids)
    try:
        sent = push.send_many(subs, lambda lang: push_payload(board, lang), topic=f"alert-{board.pk}")
        log.info("Alert push for board %s sent to %s of %s devices", board_id, sent, len(subscription_ids))
    except Exception:
        log.exception("Could not send the alert push for board %s", board_id)


def send_test_push(org, user):
    """Send a test notification to every device this person turned notifications on for.

    Returns (accepted, devices). Raises PushError if none could be reached."""
    board = org.boards.order_by("name").first() or Board(organization=org, name="Lobby")
    preview = Board(pk=board.pk, organization=org, name=board.name, location=board.location,
                    alert_text=board.alert_text.strip() or "Fire drill. Please use the stairs, not the lifts.")
    subs = list(user.push_subscriptions.all())
    accepted, errors = 0, []
    for sub in subs:
        try:
            accepted += push.send(sub, push_payload(preview, sub.language, test=True), topic="alert-test")
        except push.PushError as exc:
            errors.append(str(exc))
    if subs and not accepted and errors:
        raise push.PushError(errors[0])
    return accepted, len(subs)
