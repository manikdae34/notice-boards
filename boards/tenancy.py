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

from .activation import get_activation, is_activated
from .models import AccountActivation, Membership, Organization, RegistrationRequest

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
        request.activation = None
        request.account_activated = True
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            request.activation = get_activation(user)
            request.account_activated = is_activated(user)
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
                if request.registration is None and self._signed_up(user):
                    # Signed up, but have not yet said which organization they
                    # work for: send them back to that step.
                    request.registration = True
        return self.get_response(request)

    @staticmethod
    def _signed_up(user):
        """True when this person created their own account and has not yet
        said where they work.

        Only they need to say which organization they work for. Somebody an
        admin added already has a membership, so they never get here, and
        somebody whose request was turned down has already said it.

        Two kinds of self-created account exist, and both count:
          * one made on the sign-up form, which leaves an ``AccountActivation``
            row behind (whether or not the address was later proved);
          * one made through Google / Microsoft / Facebook / GitHub, which
            leaves a ``SocialAccount`` row instead. A social account has no
            activation row — the provider has already proved the address — so
            it has to be recognised here too, or the person is sent to "no
            organization" with no way to ask for a role.
        """
        if RegistrationRequest.objects.filter(user=user).exists():
            return False
        if AccountActivation.objects.filter(user=user).exists():
            return True
        return user.socialaccount_set.exists()


def org_required(view):
    """Signed in and working in an organization (any role)."""
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.org is None:
            if request.user.is_superuser:
                return redirect("organization_list")
            if not getattr(request, "account_activated", True):
                # The address has not been proved yet: send them there,
                # whatever their organization situation is.
                return redirect("activate")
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
