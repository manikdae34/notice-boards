"""The second step of sign-up: say which organization you work for, and wait
for an admin to give you a role.

The sign-up itself is done by django-allauth (see `boards/allauth_adapter.py`
and `boards/forms.py`). The account it creates cannot be used until the email
address is proved with the six-digit code, so this page comes after that.

No access is granted until an admin of the organization reviews the request,
so a signup can never give anybody a foothold in an organization on their own.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _

from .activation import is_activated
from .forms import JoinOrganizationForm
from .inbox import notify_signup_request
from .models import Membership, Organization, RegistrationRequest


def offering_organizations():
    """Organizations a new person can ask to join.

    An organization is offered when somebody can answer the request: an admin
    of its own, or a platform admin, who acts as an admin in every organization
    and whose bell rings for every request (see ``inbox.admins_of``).
    """
    organizations = Organization.objects.filter(is_active=True)
    if get_user_model().objects.filter(is_superuser=True, is_active=True).exists():
        return organizations
    return organizations.filter(memberships__role=Membership.Role.ADMIN).distinct()


@login_required
def registration_pending(request):
    """Where a signed-in person with no role yet lands.

    Before an admin has reviewed the request, this page asks which organization
    the person works for and what they would like to do there.
    """
    if not is_activated(request.user):
        return redirect("activate")

    request_row = (RegistrationRequest.objects.select_related("organization")
                   .filter(user=request.user).first())
    if request_row is not None and request_row.status != RegistrationRequest.Status.PENDING:
        # Approved or turned down: the normal pages apply.
        return redirect("dashboard")

    organizations = offering_organizations()
    form = JoinOrganizationForm(request.POST or None, organizations=organizations)

    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if request_row is None:
                request_row = form.save(request.user)
            else:
                request_row.organization = form.cleaned_data["organization"]
                request_row.requested_role = form.cleaned_data["requested_role"]
                request_row.save(update_fields=["organization", "requested_role"])
            # Ring the admins' bell. Idempotent, so resubmitting — or switching
            # office — never produces a second notification for the same admin.
            notify_signup_request(request_row)
        messages.success(request, _("Your request is sent. An admin will review it and set your role."))
        return redirect("registration_pending")

    return render(request, "boards/registration_pending.html", {
        "request": request_row,
        "form": form,
        "no_org": not organizations.exists(),
    })
