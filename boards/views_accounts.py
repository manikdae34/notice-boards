"""Organizations, members and roles."""

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .forms import AccountDetailsForm, MemberRoleForm, NewMemberForm, OrganizationAdminForm
from .inbox import notify_request_reviewed
from .models import Membership, Organization, RegistrationRequest
from .tenancy import admin_required, available_organizations, set_current_org, superuser_required


@login_required
@require_POST
def switch_organization(request):
    wanted = request.POST.get("organization")
    for org, _role in available_organizations(request.user):
        if str(org.pk) == wanted:
            set_current_org(request, org)
            messages.success(request, _("You are now working in “%(name)s”.") % {"name": org.name})
            break
    nxt = request.POST.get("next")
    # Object pages of the old organization would 404, so only keep list-level pages.
    if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}) and nxt.rstrip("/").count("/") <= 1:
        return redirect(nxt)
    return redirect("dashboard")


@login_required
def no_organization(request):
    if request.org is not None:
        return redirect("dashboard")
    if not getattr(request, "account_activated", True):
        # The address has not been proved yet: that comes first.
        return redirect("activate")
    if getattr(request, "registration", None) is not None:
        return redirect("registration_pending")
    return render(request, "boards/no_organization.html")


@login_required
def account(request):
    """The signed-in person's own name, email and password."""
    # The photo arrives as a file, so the form needs request.FILES as well as
    # request.POST; without it the picture is silently dropped.
    details = AccountDetailsForm(
        request.POST if "save_details" in request.POST else None,
        request.FILES if "save_details" in request.POST else None,
        instance=request.user)
    form = PasswordChangeForm(request.user, request.POST if "save_password" in request.POST else None)
    if "save_details" in request.POST and details.is_valid():
        details.save()
        messages.success(request, _("Your details have been saved."))
        return redirect("account")
    if "save_password" in request.POST and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, _("Your password has been changed."))
        return redirect("account")
    org = getattr(request, "org", None)
    return render(request, "boards/account.html", {
        "details": details, "form": form,
        "push_devices": request.user.push_subscriptions.all(),
        "push_org_on": bool(org and org.alert_push_enabled),
    })


# ---------------------------------------------------------------- members (org admins)

def _can_manage_account(request, user):
    """Only reset passwords of people who belong to no other organization, so an
    admin of one office cannot take over an account used elsewhere."""
    if request.user.is_superuser:
        return not user.is_superuser or user == request.user
    if user.is_superuser:
        return False
    return not user.memberships.exclude(organization=request.org).exists()


@admin_required
def member_list(request):
    members = (request.org.memberships.select_related("user", "user__profile", "user__activation")
               .order_by("-role", "user__first_name", "user__username"))
    form = NewMemberForm(request.POST or None, organization=request.org,
                         can_attach_existing=request.user.is_superuser)
    if request.method == "POST" and form.is_valid():
        membership = form.save()
        messages.success(request, _("%(user)s can now sign in as %(role)s.") % {
            "user": membership.user.get_username(), "role": membership.get_role_display().lower()})
        return redirect("member_list")
    return render(request, "boards/members.html", {
        "members": members, "form": form, "open_form": request.method == "POST",
        "admin_count": request.org.memberships.filter(role=Membership.Role.ADMIN).count(),
    })


@admin_required
def member_edit(request, pk):
    membership = get_object_or_404(Membership.objects.select_related("user"), pk=pk, organization=request.org)
    user = membership.user
    is_self = user == request.user
    role_form = MemberRoleForm(request.POST if "save_role" in request.POST else None, instance=membership)
    can_reset = _can_manage_account(request, user) and not is_self
    pw_form = SetPasswordForm(user, request.POST if "save_password" in request.POST else None)
    details = AccountDetailsForm(
        request.POST if "save_details" in request.POST else None,
        request.FILES if "save_details" in request.POST else None,
        instance=user)

    if "save_role" in request.POST and role_form.is_valid():
        if is_self:
            messages.error(request, _("You cannot change your own role. Ask another admin."))
        else:
            role_form.save()
            messages.success(request, _("Role updated."))
        return redirect("member_list")
    if "save_details" in request.POST and can_reset and details.is_valid():
        details.save()
        messages.success(request, _("Account details saved."))
        return redirect("member_edit", membership.pk)
    if "save_password" in request.POST and can_reset and pw_form.is_valid():
        pw_form.save()
        messages.success(request, _("New password set for %(user)s.") % {"user": user.get_username()})
        return redirect("member_list")
    return render(request, "boards/member_edit.html", {
        "membership": membership, "member": user, "role_form": role_form, "pw_form": pw_form,
        "details": details,
        "is_self": is_self, "can_reset": can_reset,
        "other_orgs": user.memberships.exclude(organization=request.org).count(),
    })


@admin_required
@require_POST
def member_remove(request, pk):
    membership = get_object_or_404(Membership.objects.select_related("user"), pk=pk, organization=request.org)
    if membership.user == request.user:
        messages.error(request, _("You cannot remove yourself. Ask another admin."))
        return redirect("member_list")
    user = membership.user
    membership.delete()
    # An account that no longer belongs anywhere is switched off so it cannot sign in.
    if not user.is_superuser and not user.memberships.exists():
        user.is_active = False
        user.save(update_fields=["is_active"])
    messages.success(request, _("%(user)s no longer has access to this organization.") % {"user": user.get_username()})
    return redirect("member_list")


# ---------------------------------------------------------------- registration requests (org admins)

@admin_required
def registration_list(request):
    """People who asked to join, waiting for an admin to give them a role."""
    status = request.GET.get("status", RegistrationRequest.Status.PENDING)
    if status not in RegistrationRequest.Status.values:
        status = RegistrationRequest.Status.PENDING
    requests_qs = (request.org.registration_requests.select_related("user", "user__profile", "reviewed_by")
                   .order_by("-created_at"))
    counts = {row["status"]: row["n"] for row in
              request.org.registration_requests.values("status").annotate(n=Count("id"))}
    return render(request, "boards/registration_requests.html", {
        "requests": requests_qs.filter(status=status),
        "status": status,
        "counts": counts,
        "pending_count": counts.get(RegistrationRequest.Status.PENDING, 0),
    })


@admin_required
@require_POST
def registration_approve(request, pk):
    """Give the person a role. They can work in the organization from now on."""
    reg = get_object_or_404(RegistrationRequest, pk=pk, organization=request.org)
    role = request.POST.get("role") or reg.requested_role
    if role not in Membership.Role.values:
        role = Membership.Role.EDITOR
    reg.note = request.POST.get("note", "").strip()[:300]
    reg.save(update_fields=["note"])
    granted = reg.approve(request.user, role)
    notify_request_reviewed(reg)
    messages.success(request, _("%(user)s can now sign in as %(role)s.") % {
        "user": reg.user.get_username(), "role": dict(Membership.Role.choices)[granted].lower()})
    return redirect("registration_list")


@admin_required
@require_POST
def registration_reject(request, pk):
    """Turn the request down. The account stays, but it gets no access."""
    reg = get_object_or_404(RegistrationRequest, pk=pk, organization=request.org)
    reg.status = RegistrationRequest.Status.REJECTED
    reg.note = request.POST.get("note", "").strip()[:300]
    reg.reviewed_by = request.user
    reg.reviewed_at = timezone.now()
    reg.save(update_fields=["status", "note", "reviewed_by", "reviewed_at"])
    notify_request_reviewed(reg)
    messages.success(request, _("Request from %(user)s was turned down.") % {"user": reg.user.get_username()})
    return redirect("registration_list")


# ---------------------------------------------------------------- organizations (platform superusers)

@superuser_required
def organization_list(request):
    orgs = (Organization.objects.annotate(board_count=Count("boards", distinct=True),
                                          member_count=Count("memberships", distinct=True))
            .order_by("name"))
    used = dict(Organization.objects.annotate(u=Sum("assets__file_size")).values_list("pk", "u"))
    for org in orgs:
        org.used_bytes = used.get(org.pk) or 0
    return render(request, "boards/organizations.html", {"organizations": orgs})


def _organization_form_page(request, org):
    form = OrganizationAdminForm(request.POST or None, instance=org)
    if request.method == "POST" and form.is_valid():
        created = org.pk is None
        org = form.save()
        if created:
            set_current_org(request, org)
            messages.success(request, _("Organization created. You are now working in it: add its admins under Members."))
            return redirect("member_list")
        messages.success(request, _("Organization saved."))
        return redirect("organization_list")
    return render(request, "boards/organization_form.html", {"form": form, "organization_obj": org})


@superuser_required
def organization_create(request):
    return _organization_form_page(request, Organization(name=""))


@superuser_required
def organization_edit(request, pk):
    return _organization_form_page(request, get_object_or_404(Organization, pk=pk))


@superuser_required
@require_POST
def organization_delete(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    if request.POST.get("confirm_name", "").strip() != org.name:
        messages.error(request, _("Type the organization's name exactly to delete it."))
        return redirect("organization_edit", org.pk)
    for asset in org.assets.all():
        asset.delete()  # one by one so files are removed from disk
    name = org.name
    org.delete()
    messages.success(request, _("Deleted organization “%(name)s” and all its boards and contents.") % {"name": name})
    return redirect("organization_list")
