"""Browser push notifications: the service worker, and turning them on or off for this device."""

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.contrib.staticfiles import finders
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language, gettext as _
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_POST

from . import notifications, push
from .models import PushSubscription
from .tenancy import org_required

MAX_DEVICES = 20  # per person; the oldest is dropped beyond this


@cache_control(max_age=0, no_cache=True)
def service_worker(request):
    """Served from the site root so it may show notifications for every page."""
    with open(finders.find("boards/js/sw.js"), encoding="utf-8") as f:
        response = HttpResponse(f.read(), content_type="application/javascript; charset=utf-8")
    response["Service-Worker-Allowed"] = "/"
    return response


def _device_name(request):
    ua = request.META.get("HTTP_USER_AGENT", "")
    browser = next((name for key, name in [("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                           ("SamsungBrowser", "Samsung Internet"), ("Chrome/", "Chrome"),
                                           ("Safari/", "Safari")] if key in ua), _("Browser"))
    system = next((name for key, name in [("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                          ("Windows", "Windows"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"),
                                          ("Linux", "Linux")] if key in ua), "")
    return f"{browser} · {system}" if system else browser


@login_required
@require_POST
def subscribe(request):
    if not push.is_ready():
        return JsonResponse({"error": _("Push notifications aren't set up on this server.")}, status=503)
    try:
        data = push.clean_subscription(json.loads(request.body or b"{}"))
    except (ValueError, push.PushError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    # The same browser may have been used by someone else before: it now belongs to whoever is signed in.
    sub, _created = PushSubscription.objects.update_or_create(
        endpoint=data["endpoint"],
        defaults={"user": request.user, "p256dh": data["p256dh"], "auth": data["auth"],
                  "device": _device_name(request), "language": (get_language() or "en")[:5]})
    extra = request.user.push_subscriptions.values_list("pk", flat=True)[MAX_DEVICES:]
    PushSubscription.objects.filter(pk__in=list(extra)).delete()
    return JsonResponse({"ok": True, "id": sub.pk, "devices": request.user.push_subscriptions.count()})


@login_required
@require_POST
def unsubscribe(request):
    """From this browser's script (JSON with the endpoint) or the device list (a form with an id)."""
    if request.content_type == "application/json":
        try:
            endpoint = str(json.loads(request.body or b"{}").get("endpoint", ""))
        except (ValueError, AttributeError):
            return JsonResponse({"error": "bad request"}, status=400)
        request.user.push_subscriptions.filter(endpoint=endpoint).delete()
        return JsonResponse({"ok": True, "devices": request.user.push_subscriptions.count()})
    get_object_or_404(PushSubscription, pk=request.POST.get("id"), user=request.user).delete()
    messages.success(request, _("That device won't get alert notifications any more."))
    return redirect("/account/#push")


@org_required
@require_POST
def test(request):
    try:
        accepted, devices = notifications.send_test_push(request.org, request.user)
    except push.PushError as exc:
        messages.error(request, _("The test notification could not be sent: %(error)s") % {"error": exc})
    else:
        if not devices:
            messages.error(request, _("Turn on notifications for this device first, then send the test again."))
        else:
            messages.success(request, _("Test notification sent to %(n)s of your devices.") % {"n": accepted}
                             if devices > 1 else _("Test notification sent."))
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        target = "/account/#push"
    return redirect(target)
