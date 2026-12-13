def site(request):
    """The site's own address, for the tags that must carry a full one (see _og.html).

    The configured address is preferred: the one in the request comes from the
    Host header, which the visitor chooses.
    """
    from django.conf import settings
    return {"site_origin": settings.NOTICEBOARD_SITE_URL or f"{request.scheme}://{request.get_host()}"}


def organization(request):
    """Current organization, role and switcher options for every admin page."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    role = getattr(request, "role", None)
    org = getattr(request, "org", None)
    pending = 0
    if org is not None and role == "admin":
        from .models import RegistrationRequest
        pending = org.registration_requests.filter(status=RegistrationRequest.Status.PENDING).count()
    # The bell's badge is right on first paint, then kept live by js/notif.js.
    # Computed for everyone signed in, not just people in an organization: a
    # person waiting for approval gets their answered-request bell here too.
    from . import inbox
    unread = inbox.unread_count(request.user)
    return {
        "organization": org,
        "role": role,
        "is_org_admin": role == "admin",
        "switch_options": getattr(request, "memberships", []),
        "pending_registrations": pending,
        "unread_notifications": unread,
        "push_public_key": _push_key(),
    }


def _push_key():
    from . import push
    from django.conf import settings
    return settings.PUSH_VAPID_PUBLIC_KEY if push.is_ready() else ""
