"""Which organization a request works in, and what the user may do there.

``CurrentOrganizationMiddleware`` sets on every request:

* ``request.org``         the organization being worked on, or None
* ``request.role``        "admin" or "editor" (None without an organization)
* ``request.memberships`` organizations the user can switch to

The choice is kept in the session. Superusers may enter any organization and
always act as admin there. Views must filter every query by ``request.org``.
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from .models import Membership, Organization, RegistrationRequest

SESSION_KEY = "nb_org_id"


def available_organizations(user):
    """(organization, role) pairs the user can work in, active ones only (all for superusers)."""
    if user.is_superuser:
        roles = dict(Membership.objects.filter(user=user).values_list("organization_id", "role"))
        orgs = sorted(Organization.objects.all(), key=lambda o: (o.pk not in roles, o.name.lower()))
        return [(org, roles.get(org.pk, Membership.Role.ADMIN)) for org in orgs]
    return [(m.organization, m.role) for m in
            Membership.objects.filter(user=user, organization__is_active=True)
            .select_related("organization").order_by("organization__name")]


def set_current_org(request, org):
    request.session[SESSION_KEY] = org.pk


class CurrentOrganizationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.org = None
        request.role = None
        request.memberships = []
        request.registration = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            options = available_organizations(user)
            request.memberships = options
            wanted = request.session.get(SESSION_KEY)
            # Links in emails carry ?org=<id> so they open in the right organization.
            # Only organizations the user can already work in are honoured.
            linked = request.GET.get("org", "")
            if request.method == "GET" and linked.isdigit() and any(o.pk == int(linked) for o, _ in options):
                wanted = int(linked)
            chosen = next(((o, r) for o, r in options if o.pk == wanted), None) or (options[0] if options else None)
            if chosen:
                request.org, request.role = chosen
                if user.is_superuser:
                    request.role = Membership.Role.ADMIN
                if request.session.get(SESSION_KEY) != request.org.pk:
                    request.session[SESSION_KEY] = request.org.pk
            elif not options:
                # No membership yet: they may still be waiting for a role.
                request.registration = (RegistrationRequest.objects.select_related("organization")
                                        .filter(user=user, status=RegistrationRequest.Status.PENDING).first())
        return self.get_response(request)


def org_required(view):
    """Signed in and working in an organization (any role)."""
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.org is None:
            if request.user.is_superuser:
                return redirect("organization_list")
            if getattr(request, "registration", None) is not None:
                # Signed up, but no admin has given them a role yet.
                return redirect("registration_pending")
            return redirect("no_organization")
        return view(request, *args, **kwargs)
    return wrapper


def admin_required(view):
    """Signed in as an admin of the current organization."""
    @org_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.role != Membership.Role.ADMIN:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


def superuser_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper
