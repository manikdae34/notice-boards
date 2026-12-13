"""In-app notifications: the rows behind the dashboard bell.

This is deliberately separate from :mod:`boards.notifications`, which sends
emergency-alert email, text and push messages. Those leave the building; these
stay on the site, in a ``Notification`` row addressed to one person, and are
read back through the bell.

The bell is fed by a small JSON endpoint the browser polls while the tab is
visible (see ``views_notifications`` and ``js/notif.js``). Polling — rather than
a WebSocket — is the right fit for how this project is deployed: gunicorn runs a
single synchronous worker (see ``deploy/noticeboard.service``), so a long-lived
connection per open dashboard would tie that one worker up. A short poll is the
same pattern the dashboard already uses for live screen status.
"""

from .models import Membership, Notification


def admins_of(organization):
    """The people who review sign-ups for this organization.

    That is the organization's own admins, plus every platform superuser. A
    superuser can act as an admin in *every* organization (see
    ``available_organizations``), so they are a reviewer of every request too —
    even when their own membership is in a different office, or they have no
    membership at all. Notifying only the membership admins would leave a
    superuser working in another office's dashboard with an empty bell.
    """
    if organization is None:
        return Notification.objects.none().values_list("recipient_id", flat=True)
    from django.contrib.auth import get_user_model

    member_admins = Membership.objects.filter(
        organization=organization, role=Membership.Role.ADMIN).values_list("user_id", flat=True)
    superusers = get_user_model().objects.filter(is_superuser=True, is_active=True)\
        .values_list("id", flat=True)
    # A superuser who is also a member-admin of this office is one person, once.
    return sorted(set(member_admins) | set(superusers))


def _display_name(user):
    return user.get_full_name() or user.get_username()


def notify_signup_request(reg):
    """Tell every admin of the organization that somebody asked to join.

    Idempotent: a resubmitted request (the person changing their office or the
    role they asked for) does not ring the bell twice for the same admins.
    """
    from django.urls import reverse

    org = reg.organization
    payload = {
        "person": _display_name(reg.user),
        "org": org.name if org else "",
        "role": reg.requested_role,
    }
    # Pin the organization in the link. An admin may belong to more than one
    # organization (a superuser always can), and the request list shows one
    # organization at a time — whichever the session last used. Without ?org=,
    # clicking the notification could open a different organization's empty
    # list and say "Nobody is waiting" while the request sat in the other one.
    # The middleware honours ?org= for organizations the admin can already use.
    # (Notification.target_url() derives the same thing at read time, so this is
    # a stored fallback and older rows are fixed too.)
    if org:
        url = f"{reverse('registration_list')}?org={org.pk}"
    else:
        url = reverse("registration_list")
    key = f"signup:{reg.pk}"
    created = []
    for admin_id in admins_of(org):
        notification, was_created = Notification.objects.get_or_create(
            recipient_id=admin_id, dedupe_key=key,
            defaults={
                "organization": org,
                "kind": Notification.Kind.SIGNUP_REQUEST,
                "payload": payload,
                "url": url,
                "registration": reg,
            })
        if was_created:
            created.append(notification)
    return created


def notify_request_reviewed(reg):
    """Tell the person who asked whether they were approved or turned down.

    The note an admin typed (a reason for turning somebody down, or a word of
    welcome) is carried in the notification, so it reaches them even if they
    never open the request page. Idempotent per outcome: approving, then
    approving again, does not ring twice.
    """
    from django.urls import reverse

    approved = reg.status == reg.Status.APPROVED
    kind = Notification.Kind.REQUEST_APPROVED if approved else Notification.Kind.REQUEST_REJECTED
    org = reg.organization
    payload = {
        "person": _display_name(reg.user),
        "org": org.name if org else "",
        "role": reg.granted_role or reg.requested_role,
        "note": reg.note or "",
    }
    url = reverse("dashboard") if approved else reverse("no_organization")
    Notification.objects.get_or_create(
        recipient_id=reg.user_id, dedupe_key=f"review:{reg.pk}:{reg.status}",
        defaults={
            "organization": org,
            "kind": kind,
            "payload": payload,
            "url": url,
            "registration": reg,
        })


# -- reading -----------------------------------------------------------------

def unread_count(user):
    if not getattr(user, "is_authenticated", False):
        return 0
    return Notification.objects.filter(recipient=user, read_at__isnull=True).count()


def recent(user, limit=20):
    """The newest notifications for this person, across every organization."""
    if not getattr(user, "is_authenticated", False):
        return Notification.objects.none()
    return Notification.objects.filter(recipient=user)[:limit]


def for_json(notification):
    """One notification as the browser needs it (already translated)."""
    return {
        "id": notification.pk,
        "kind": notification.kind,
        "title": notification.title_for(),
        "body": notification.body_for(),
        "url": notification.target_url(),
        "read": notification.is_read,
        "created": notification.created_at.isoformat(),
    }


def feed(user, limit=20):
    """The payload the bell's JSON endpoint returns."""
    items = list(recent(user, limit=limit))
    return {
        "unread": unread_count(user),
        "items": [for_json(n) for n in items],
    }


# -- marking -----------------------------------------------------------------

def mark_read(user, ids=None, everything=False):
    """Mark this person's own notifications as read.

    ``everything=True`` clears the whole list; otherwise only the given ids are
    touched. The filter is always scoped to ``recipient=user``, so one person can
    never mark another's notifications read.
    """
    from django.utils import timezone

    if not getattr(user, "is_authenticated", False):
        return 0
    qs = Notification.objects.filter(recipient=user, read_at__isnull=True)
    if not everything:
        ids = [int(i) for i in (ids or []) if str(i).isdigit()]
        if not ids:
            return 0
        qs = qs.filter(pk__in=ids)
    return qs.update(read_at=timezone.now())
