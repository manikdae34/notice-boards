import csv
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.humanize.templatetags.humanize import naturaltime
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .forms import (BoardForm, FileAssetForm, OrganizationForm, PlaylistForm, PlaylistItemFormSet,
                    ScreenPasswordForm, ScreenUnlockForm, TextAssetForm, UploadForm)
from .layouts import LAYOUTS, grid_style, layouts_for_picker, zone_count, zone_names
from .models import AlertEvent, Asset, Board, Playlist, PlaylistItem, Profile
from . import notifications, push, screen_access, sms
from .services import build_display_payload
from .tenancy import admin_required, org_required
from .views_passkeys import passkeys_of


def _safe_next(request, fallback):
    """Go back to a POSTed internal URL, never to another site."""
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return fallback


# ---------------------------------------------------------------- dashboard

@org_required
def dashboard(request):
    org = request.org
    boards = list(org.boards.prefetch_related("zones__playlist"))
    notifications.send_due_alert_emails(boards, base_url=request.build_absolute_uri("/").rstrip("/"))
    now = timezone.now()
    soon = now + timezone.timedelta(days=3)
    context = {
        "boards": boards,
        "online_count": sum(b.is_online for b in boards),
        "alert_boards": [b for b in boards if b.alert_status(now) in ("showing", "scheduled")],
        "playlist_count": org.playlists.count(),
        "asset_count": org.assets.count(),
        "recent_assets": org.assets.all()[:8],
        "expiring": PlaylistItem.objects.select_related("asset", "playlist")
        .filter(playlist__organization=org, ends_at__gt=now, ends_at__lte=soon).order_by("ends_at")[:6],
        "unused_count": org.assets.filter(playlist_items__isnull=True).count(),
        "recent_alert_events": org.alert_events.all()[:6],
        "empty_playlists": org.playlists.annotate(n=Count("items")).filter(n=0).count(),
        "push_nudge": (org.alert_push_enabled and push.is_ready()
                       and not request.user.push_subscriptions.exists()
                       and (request.role == "admin" or org.alert_push_to == org.AlertEmailTo.MEMBERS)),
        "has_passkey": passkeys_of(request.user).exists(),
    }
    return render(request, "boards/dashboard.html", context)


@org_required
@never_cache
def dashboard_status(request):
    """Small live payload for the dashboard: screen states and the online count."""
    boards = list(request.org.boards.all())
    rows = []
    for board in boards:
        if not board.is_active:
            state, label, dot = "off", _("Switched off"), False
        elif board.is_online:
            state, label, dot = "online", _("Online"), True
        else:
            state, label, dot = "offline", _("Offline"), False
        seen = (_("seen %(t)s") % {"t": naturaltime(board.last_seen)}
                if board.last_seen else _("never connected"))
        rows.append({"id": board.pk, "state": state, "label": label, "dot": dot, "seen": seen})
    return JsonResponse({
        "online_count": sum(board.is_online for board in boards),
        "total": len(boards),
        "boards": rows,
    })


@org_required
@never_cache
def search(request):
    """Type-ahead results for the Ctrl/⌘ K palette, scoped to the current organization."""
    q = request.GET.get("q", "").strip()[:80]
    groups = []

    if q:
        boards = request.org.boards.filter(
            Q(name__icontains=q) | Q(location__icontains=q)).order_by("name")[:6]
        if boards:
            groups.append({"label": _("Notice boards"), "items": [{
                "label": board.name, "meta": board.location, "icon": "monitor",
                "url": reverse("board_edit", args=[board.pk]),
            } for board in boards]})

        playlists = request.org.playlists.filter(
            Q(name__icontains=q) | Q(description__icontains=q)).order_by("name")[:6]
        if playlists:
            groups.append({"label": _("Notice sets"), "items": [{
                "label": playlist.name, "meta": playlist.description, "icon": "layers",
                "url": reverse("playlist_edit", args=[playlist.pk]),
            } for playlist in playlists]})

        assets = request.org.assets.filter(
            Q(name__icontains=q) | Q(tags__icontains=q) | Q(text__icontains=q)
        ).order_by("name")[:6]
        if assets:
            groups.append({"label": _("Contents"), "items": [{
                "label": asset.name, "meta": asset.get_kind_display(), "icon": asset.kind,
                "url": reverse("asset_edit", args=[asset.pk]),
            } for asset in assets]})

    pages = [
        ("Dashboard", "dashboard", "dashboard"),
        (_("Notice boards"), "board_list", "monitor"),
        (_("Notice sets"), "playlist_list", "layers"),
        (_("Content library"), "library", "image"),
        (_("Alert history"), "alert_history", "alert"),
    ]
    if request.role == "admin":
        pages += [(_("Members"), "member_list", "users"), (_("Branding"), "settings", "settings"),
                  (_("Sign-up requests"), "registration_list", "mail")]
    if request.user.is_superuser:
        pages.append((_("Organizations"), "organization_list", "building"))

    page_items = [{"label": label, "url": reverse(name), "icon": icon, "meta": ""}
                  for label, name, icon in pages]
    actions = [
        {"label": _("New notice set"), "url": reverse("playlist_create"), "icon": "plus", "meta": ""},
        {"label": _("Write a text notice"), "url": reverse("text_create"), "icon": "text", "meta": ""},
        {"label": _("Upload content"), "url": reverse("library"), "icon": "upload", "meta": ""},
    ]
    if request.role == "admin":
        actions.insert(0, {"label": _("New board"), "url": reverse("board_create"),
                           "icon": "plus", "meta": ""})
    if q:
        needle = q.casefold()
        page_items = [item for item in page_items + actions if needle in item["label"].casefold()]
    if page_items:
        groups.append({"label": _("Pages"), "items": page_items})

    return JsonResponse({"query": q, "groups": groups})


# ---------------------------------------------------------------- boards

def _annotate_layout(board):
    board.grid_style = grid_style(board.layout)
    board.zone_list = board.ensure_zones()
    for zone, name in zip(board.zone_list, zone_names(board.layout)):
        zone.area = name
    return board


@org_required
def board_list(request):
    boards = [_annotate_layout(b) for b in request.org.boards.all()]
    return render(request, "boards/board_list.html", {"boards": boards})


def _board_form_page(request, board):
    limited = request.role != "admin"
    before = AlertEvent.snapshot(board)  # validating the form already changes the instance
    form = BoardForm(request.POST or None, instance=board, organization=request.org, limited=limited)
    if request.method == "POST" and form.is_valid():
        board = form.save()
        AlertEvent.record_change(board, before, request.user, AlertEvent.Source.BOARD_FORM)
        _report_alert_emails(request, notifications.alert_changed(board, before, request))
        messages.success(request, _("Saved. Screens showing “%(name)s” update within a few seconds.") % {"name": board.name})
        return redirect("board_edit", board.pk)
    if board.pk:
        _annotate_layout(board)
    return render(request, "boards/board_form.html", {
        "form": form,
        "board": board,
        "screen_password_form": ScreenPasswordForm(),
        "layouts": layouts_for_picker(),
        "zone_counts": {k: zone_count(k) for k in LAYOUTS},
        "has_playlists": request.org.playlists.exists(),
        "limited": limited,
    })


def _report_alert_emails(request, result):
    """Tell the person who changed the alert what happens with emails, texts and push notifications."""
    if result["status"] not in ("showing", "scheduled"):
        return
    _report_alert_texts(request, result)
    _report_alert_pushes(request, result)
    if not request.org.alert_email_enabled:
        return
    if result["sent"]:
        messages.info(request, ngettext("An alert email is on its way to %(n)s person.",
                                        "Alert emails are on their way to %(n)s people.", result["sent"]) % {"n": result["sent"]})
    elif result["status"] == "scheduled" and result["recipients"]:
        messages.info(request, ngettext("%(n)s person will be emailed when the alert starts.",
                                        "%(n)s people will be emailed when the alert starts.",
                                        result["recipients"]) % {"n": result["recipients"]})
    elif not result["recipients"]:
        messages.warning(request, _("Alert emails are on, but nobody has an email address to send to. Check Settings."))


def _report_alert_pushes(request, result):
    if not request.org.alert_push_enabled or not push.is_ready():
        return
    if result["pushes"]:
        messages.info(request, ngettext("A push notification is on its way to %(n)s device.",
                                        "Push notifications are on their way to %(n)s devices.",
                                        result["pushes"]) % {"n": result["pushes"]})
    elif result["status"] == "scheduled" and result["push_recipients"]:
        messages.info(request, ngettext("%(n)s device will get a notification when the alert starts.",
                                        "%(n)s devices will get a notification when the alert starts.",
                                        result["push_recipients"]) % {"n": result["push_recipients"]})
    elif not result["push_recipients"]:
        messages.warning(request, _("Push notifications are on, but nobody has turned them on for a device yet. "
                                    "Each person does this under My account."))


def _report_alert_texts(request, result):
    if not request.org.alert_sms_enabled:
        return
    if result["texts"]:
        messages.info(request, ngettext("An alert text (SMS) is on its way to %(n)s number.",
                                        "Alert texts (SMS) are on their way to %(n)s numbers.",
                                        result["texts"]) % {"n": result["texts"]})
    elif result["status"] == "scheduled" and result["sms_recipients"]:
        messages.info(request, ngettext("%(n)s number will get a text when the alert starts.",
                                        "%(n)s numbers will get a text when the alert starts.",
                                        result["sms_recipients"]) % {"n": result["sms_recipients"]})
    elif not result["sms_recipients"]:
        messages.warning(request, _("Alert texts are on, but nobody has a mobile number to text. Check Settings."))


@admin_required
def board_create(request):
    return _board_form_page(request, Board(organization=request.org))


@org_required
def board_edit(request, pk):
    return _board_form_page(request, get_object_or_404(Board, pk=pk, organization=request.org))


@admin_required
@require_POST
def board_delete(request, pk):
    board = get_object_or_404(Board, pk=pk, organization=request.org)
    board.delete()
    messages.success(request, _("Deleted board “%(name)s”.") % {"name": board.name})
    return redirect("board_list")


@org_required
@require_POST
def board_alert(request, pk):
    """Quick switch for the emergency alert, used from the dashboard.

    Showing: switch it off. Scheduled: cancel it. Off or ended: show it now,
    until someone switches it off (any old schedule is dropped)."""
    board = get_object_or_404(Board, pk=pk, organization=request.org)
    before = AlertEvent.snapshot(board)
    status = before["status"]
    if status == "showing":
        board.stop_alert()
        messages.success(request, _("Alert switched off on “%(name)s”.") % {"name": board.name})
    elif status == "scheduled":
        board.stop_alert()
        messages.success(request, _("Scheduled alert on “%(name)s” cancelled.") % {"name": board.name})
    elif board.alert_text.strip():
        board.alert_active = True
        board.alert_starts_at = board.alert_ends_at = None
        messages.warning(request, _("Alert is now showing on “%(name)s”.") % {"name": board.name})
    else:
        messages.error(request, _("Write the alert text in the board settings first."))
        return redirect("board_edit", board.pk)
    board.save(update_fields=["alert_active", "alert_starts_at", "alert_ends_at", "updated_at"])
    AlertEvent.record_change(board, before, request.user, AlertEvent.Source.DASHBOARD)
    _report_alert_emails(request, notifications.alert_changed(board, before, request))
    return redirect(_safe_next(request, "dashboard"))


@admin_required
@require_POST
def board_duplicate(request, pk):
    source = get_object_or_404(Board, pk=pk, organization=request.org)
    zones = list(source.zones.all())
    copy = source
    copy.pk = None
    copy.token = uuid.uuid4()
    copy.name = _("%(name)s (copy)") % {"name": source.name}
    copy.last_seen = None
    copy.last_seen_ip = None
    # A copy gets its own address and its own access: it must never inherit
    # the original's custom URL or screen password.
    copy.screen_slug = ""
    copy.screen_password_hash = ""
    copy.screen_password_version = uuid.uuid4()
    copy.screen_password_set_at = None
    copy.stop_alert()  # a copy should never come up already showing an emergency alert
    copy.save()
    for zone in zones:
        copy.zones.create(index=zone.index, playlist_id=zone.playlist_id)
    messages.success(request, _("Board duplicated. It has its own screen link."))
    return redirect("board_edit", copy.pk)


@admin_required
@require_POST
def board_screen_password(request, pk):
    """Set, change or remove the password that opens this screen."""
    board = get_object_or_404(Board, pk=pk, organization=request.org)
    if request.POST.get("action") == "remove":
        board.clear_screen_password()
        board.save(update_fields=["screen_password_hash", "screen_password_version",
                                  "screen_password_set_at", "updated_at"])
        messages.success(request, _("Screen password removed. Anyone with the link can view this screen again."))
        return redirect("board_edit", board.pk)
    form = ScreenPasswordForm(request.POST)
    if form.is_valid():
        board.set_screen_password(form.cleaned_data["password1"])
        board.save(update_fields=["screen_password_hash", "screen_password_version",
                                  "screen_password_set_at", "updated_at"])
        messages.success(request, _("Screen password saved. Every screen already unlocked will ask for it "
                                    "on its next check."))
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect("board_edit", board.pk)


# ---------------------------------------------------------------- alert history

@org_required
def alert_history(request):
    events = request.org.alert_events.all()
    board_id = request.GET.get("board", "")
    if board_id.isdigit():
        events = events.filter(board_id=board_id)
    action = request.GET.get("action", "")
    if action in AlertEvent.Action.values:
        events = events.filter(action=action)
    if request.GET.get("format") == "csv":
        return _alert_history_csv(events)
    page = Paginator(events, 25).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "boards/alert_history.html", {
        "page": page,
        "boards": request.org.boards.order_by("name"),
        "actions": AlertEvent.Action.choices,
        "board_id": board_id,
        "action": action,
        "query": params.urlencode(),
    })


def _alert_history_csv(events):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="alert-history.csv"'
    response.write("\ufeff")  # so Excel reads Bengali text correctly
    writer = csv.writer(response)
    writer.writerow([_("When"), _("Board"), _("What happened"), _("Message"), _("Starts"), _("Ends"),
                     _("Sound"), _("By"), _("From")])
    fmt = lambda d: timezone.localtime(d).strftime("%Y-%m-%d %H:%M") if d else ""
    for e in events.iterator():
        writer.writerow([fmt(e.created_at), e.board_name, e.get_action_display(), e.text, fmt(e.starts_at),
                         fmt(e.ends_at), e.sound_label if e.sound else "", e.user_name, e.get_source_display()])
    return response


# ---------------------------------------------------------------- notice sets

@org_required
def playlist_list(request):
    q = request.GET.get("q", "").strip()
    playlists = request.org.playlists.annotate(item_count=Count("items", distinct=True),
                                          board_count=Count("zones__board", distinct=True))
    if q:
        playlists = playlists.filter(Q(name__icontains=q) | Q(description__icontains=q))
    return render(request, "boards/playlist_list.html", {"playlists": playlists, "q": q})


@org_required
def playlist_create(request):
    form = PlaylistForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        playlist = form.save(commit=False)
        playlist.organization = request.org
        playlist.save()
        messages.success(request, _("Notice set created. Now add contents to it."))
        return redirect("playlist_edit", playlist.pk)
    return render(request, "boards/playlist_create.html", {"form": form})


@org_required
def playlist_edit(request, pk):
    playlist = get_object_or_404(Playlist, pk=pk, organization=request.org)
    form = PlaylistForm(request.POST or None, instance=playlist)
    formset = PlaylistItemFormSet(request.POST or None, instance=playlist,
                                  queryset=playlist.items.select_related("asset"))
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            form.save()
            formset.save()
            # Renumber so the order stays compact after deletions.
            for i, item in enumerate(playlist.items.order_by("order", "pk")):
                if item.order != i:
                    PlaylistItem.objects.filter(pk=item.pk).update(order=i)
        messages.success(request, _("Notice set saved."))
        return redirect("playlist_edit", playlist.pk)
    now = timezone.now()
    for f in formset.forms:
        f.status = f.instance.status(now) if f.instance.pk else "live"
    boards = request.org.boards.filter(zones__playlist=playlist).distinct()
    return render(request, "boards/playlist_edit.html", {
        "playlist": playlist, "form": form, "formset": formset, "boards": boards,
        "assets": request.org.assets.all(),
    })


@org_required
@require_POST
def playlist_add_items(request, pk):
    playlist = get_object_or_404(Playlist, pk=pk, organization=request.org)
    ids = [int(i) for i in request.POST.getlist("assets") if i.isdigit()]
    assets = {a.pk: a for a in request.org.assets.filter(pk__in=ids)}
    start = (playlist.items.aggregate(m=Max("order"))["m"] or -1) + 1
    PlaylistItem.objects.bulk_create([
        PlaylistItem(playlist=playlist, asset=assets[i], order=start + n)
        for n, i in enumerate(i for i in ids if i in assets)
    ])
    playlist.save(update_fields=["updated_at"])
    if assets:
        messages.success(request, _("Added %(n)s item(s).") % {"n": len(assets)})
    return redirect("playlist_edit", playlist.pk)


@org_required
@require_POST
def playlist_delete(request, pk):
    playlist = get_object_or_404(Playlist, pk=pk, organization=request.org)
    playlist.delete()
    messages.success(request, _("Deleted notice set “%(name)s”.") % {"name": playlist.name})
    return redirect("playlist_list")


@org_required
@require_POST
def playlist_duplicate(request, pk):
    source = get_object_or_404(Playlist, pk=pk, organization=request.org)
    items = list(source.items.all())
    copy = Playlist.objects.get(pk=source.pk)
    copy.pk = None
    copy.name = _("%(name)s (copy)") % {"name": source.name}
    copy.save()
    for item in items:
        item.pk = None
        item.playlist = copy
    PlaylistItem.objects.bulk_create(items)
    messages.success(request, _("Notice set duplicated."))
    return redirect("playlist_edit", copy.pk)


# ---------------------------------------------------------------- content library

@org_required
def library(request):
    kind = request.GET.get("kind", "")
    q = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "new")
    assets = request.org.assets.annotate(use_count=Count("playlist_items__playlist", distinct=True))
    if kind in Asset.Kind.values:
        assets = assets.filter(kind=kind)
    if q:
        assets = assets.filter(Q(name__icontains=q) | Q(tags__icontains=q) | Q(text__icontains=q))
    if request.GET.get("unused"):
        assets = assets.filter(use_count=0)
    assets = assets.order_by({"old": "created_at", "name": "name", "size": "-file_size"}.get(sort, "-created_at"))
    page = Paginator(assets, 24).get_page(request.GET.get("page"))
    org = request.org
    return render(request, "boards/library.html", {
        "page": page, "kind": kind, "q": q, "sort": sort, "unused": bool(request.GET.get("unused")),
        "kinds": Asset.Kind.choices, "upload_form": UploadForm(organization=org), "org": org,
        "max_upload_mb": settings.NOTICEBOARD_MAX_UPLOAD_MB,
    })


@org_required
@require_POST
def library_upload(request):
    form = UploadForm(request.POST, request.FILES, organization=request.org)
    if form.is_valid():
        created = form.save(request.user)
        msg = _("Uploaded %(n)s file(s).") % {"n": len(created)}
        if request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"ok": True, "message": msg})
        messages.success(request, msg)
    else:
        errors = [str(e) for errs in form.errors.values() for e in errs]
        if request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"ok": False, "errors": errors}, status=400)
        for e in errors:
            messages.error(request, e)
    return redirect("library")


@org_required
def text_create(request):
    form = TextAssetForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        asset = form.save(commit=False)
        asset.kind = Asset.Kind.TEXT
        asset.organization = request.org
        asset.created_by = request.user
        asset.save()
        messages.success(request, _("Text notice created."))
        return redirect("library")
    return render(request, "boards/asset_form.html", {"form": form, "is_text": True})


@org_required
def asset_edit(request, pk):
    asset = get_object_or_404(Asset, pk=pk, organization=request.org)
    form_class = TextAssetForm if asset.kind == Asset.Kind.TEXT else FileAssetForm
    form = form_class(request.POST or None, request.FILES or None, instance=asset)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Content updated."))
        return redirect("library")
    playlists = request.org.playlists.filter(items__asset=asset).distinct()
    return render(request, "boards/asset_form.html", {
        "form": form, "asset": asset, "is_text": asset.kind == Asset.Kind.TEXT, "playlists": playlists})


@org_required
@require_POST
def asset_delete(request, pk):
    asset = get_object_or_404(Asset, pk=pk, organization=request.org)
    asset.delete()
    messages.success(request, _("Deleted “%(name)s”.") % {"name": asset.name})
    return redirect(_safe_next(request, "library"))


@org_required
@require_POST
def asset_bulk_delete(request):
    ids = [int(i) for i in request.POST.getlist("assets") if i.isdigit()]
    assets = list(request.org.assets.filter(pk__in=ids))
    for asset in assets:
        asset.delete()
    messages.success(request, _("Deleted %(n)s item(s).") % {"n": len(assets)})
    return redirect("library")


# ---------------------------------------------------------------- settings

@admin_required
def org_settings(request):
    org = request.org
    form = OrganizationForm(request.POST or None, request.FILES or None, instance=org)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Settings saved. All screens pick up the new look automatically."))
        return redirect("settings")
    return render(request, "boards/settings.html", {
        "form": form, "org": org,
        "alert_recipients": notifications.alert_recipients(org),
        "email_is_console": settings.EMAIL_BACKEND.endswith("console.EmailBackend"),
        "sms_recipients": notifications.sms_recipients(org),
        "sms_status": sms.status(),
        "sms_limit": settings.SMS_MAX_PER_ALERT,
        "my_phone": Profile.phone_of(request.user),
        "push_status": push.status(),
        "push_devices": notifications.push_recipients(org),
    })


@admin_required
@require_POST
def alert_email_test(request):
    if not request.user.email:
        messages.error(request, _("Add an email address to your account first, then send the test again."))
        return redirect("account")
    try:
        notifications.send_test_email(request.org, request.user, request)
    except Exception as exc:  # report the mail server's complaint instead of a server error page
        messages.error(request, _("The test email could not be sent: %(error)s") % {"error": exc})
    else:
        messages.success(request, _("Test email sent to %(email)s.") % {"email": request.user.email})
    return redirect("settings")


SMS_TESTS_PER_HOUR = 5


@admin_required
@require_POST
def alert_sms_test(request):
    number = sms.normalize(Profile.phone_of(request.user))
    if not number:
        messages.error(request, _("Add your mobile number to your account first, then send the test again."))
        return redirect("account")
    key = f"sms-test:{request.org.pk}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > SMS_TESTS_PER_HOUR:
        messages.error(request, _("That's enough test texts for now. Try again in an hour."))
        return redirect(reverse("settings") + "#alert-sms")
    try:
        notifications.send_test_sms(request.org, number, request)
    except Exception as exc:  # report the gateway's complaint instead of a server error page
        messages.error(request, _("The test text could not be sent: %(error)s") % {"error": exc})
    else:
        messages.success(request, _("Test text sent to %(number)s.") % {"number": number})
    return redirect(reverse("settings") + "#alert-sms")


# ---------------------------------------------------------------- public display

def _locked_page(request, board, error="", status=200):
    """The small standalone page shown while a protected screen is locked."""
    return render(request, "boards/display_locked.html", {
        "board": board,
        "error": error,
        "remember_days": max(1, settings.NOTICEBOARD_SCREEN_UNLOCK_SECONDS // 86400),
    }, status=status)


def _unlock_screen(request, board):
    ip = screen_access.client_ip(request)
    if screen_access.attempts_exceeded(board, ip):
        return _locked_page(request, board,
                            _("Too many wrong attempts. Wait a few minutes and try again."))
    form = ScreenUnlockForm(request.POST)
    if form.is_valid() and board.check_screen_password(form.cleaned_data["password"]):
        screen_access.clear_attempts(board, ip)
        response = redirect(request.get_full_path())
        return screen_access.set_unlock_cookie(response, request, board)
    screen_access.record_failed_attempt(board, ip)
    error = (_("That password is not right. Try again.") if form.is_valid()
             else _("Enter the screen password."))
    return _locked_page(request, board, error)


def _display_page(request, board, by_slug):
    if not board.has_screen_password or screen_access.is_unlocked(request, board):
        if request.method == "POST":
            return redirect(request.get_full_path())
    elif request.method == "POST":
        return _unlock_screen(request, board)
    else:
        return _locked_page(request, board)
    # The page polls the endpoint that belongs to the address it was opened
    # with. An older TV still using the private token link therefore keeps
    # working even after a custom address is set or changed.
    data_name = "display_data_slug" if by_slug else "display_data"
    data_arg = board.screen_slug if by_slug else board.token
    return render(request, "boards/display.html", {
        "board": board,
        "api_url": request.build_absolute_uri(reverse(data_name, args=[data_arg])),
        "preview": bool(request.GET.get("preview")),
        "poll_seconds": settings.NOTICEBOARD_POLL_SECONDS,
    })


def _display_data(request, board):
    # A locked screen must not receive content, count as online, or trigger
    # alert emails/texts/push notifications.
    if not screen_access.is_unlocked(request, board):
        return JsonResponse({"locked": True}, status=401)
    preview = bool(request.GET.get("preview"))
    if not preview:
        Board.objects.filter(pk=board.pk).update(last_seen=timezone.now(),
                                                 last_seen_ip=request.META.get("REMOTE_ADDR"))
        # A scheduled alert that just started emails and texts from here, since screens check in every few
        # seconds. The admin's live preview must never do this: opening the board form would otherwise send
        # real emails, texts and push notifications to everyone in the organization.
        notifications.send_if_due(board, base_url=request.build_absolute_uri("/").rstrip("/"))
    payload = build_display_payload(board, request)
    if request.GET.get("v") == payload["version"]:
        return JsonResponse({"version": payload["version"], "unchanged": True,
                             "poll_seconds": payload["poll_seconds"], "server_time": payload["server_time"]})
    return JsonResponse(payload, json_dumps_params={"ensure_ascii": False})


@never_cache
def display(request, token):
    board = get_object_or_404(Board.objects.select_related("organization"), token=token)
    return _display_page(request, board, by_slug=False)


@never_cache
def display_slug(request, slug):
    board = get_object_or_404(Board.objects.select_related("organization"), screen_slug=slug)
    return _display_page(request, board, by_slug=True)


@never_cache
def display_data(request, token):
    board = get_object_or_404(Board.objects.select_related("organization"), token=token)
    return _display_data(request, board)


@never_cache
def display_data_slug(request, slug):
    board = get_object_or_404(Board.objects.select_related("organization"), screen_slug=slug)
    return _display_data(request, board)
