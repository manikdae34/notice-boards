"""Public registration: sign yourself up, then wait for an admin to give you a role.

Filling in the form creates the account and a pending request. No access is
granted until an admin of the organization reviews it, so a signup can never
give anybody a foothold in an organization on their own.
"""

import logging

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _

from .forms import RegisterForm
from .models import Membership, Organization, RegistrationRequest

logger = logging.getLogger(__name__)


def register(request):
    """Sign up for an account.

    The form asks which organization the person wants to join and what they
    would like to do there. An admin of that organization decides the real
    role afterwards.
    """
    if request.user.is_authenticated:
        return redirect("dashboard")

    # An organization with no admin yet cannot approve anybody, so it is not offered.
    organizations = Organization.objects.filter(
        is_active=True, memberships__role=Membership.Role.ADMIN).distinct()
    form = RegisterForm(request.POST or None, organizations=organizations)

    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            reg = form.save()
        login(request, reg.user)
        messages.success(request, _("Your account is ready. An admin will review your request and set your role."))
        return redirect("registration_pending")

    return render(request, "boards/register.html", {
        "form": form,
        "no_org": not organizations.exists(),
    })


@login_required
def registration_pending(request):
    """Where a signed-in person with no role yet lands."""
    request_row = (RegistrationRequest.objects.select_related("organization")
                   .filter(user=request.user).first())
    if request_row is None:
        return redirect("dashboard")
    if request_row.status != RegistrationRequest.Status.PENDING:
        # Approved: they have a membership now, so the normal pages apply.
        return redirect("dashboard")
    return render(request, "boards/registration_pending.html", {"request": request_row})
