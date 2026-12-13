"""The dashboard bell: the JSON feed it polls, and marking things as read.

Kept beside the other small JSON endpoints (see ``views.dashboard_status``).
Both the feed and the read calls are scoped to the signed-in person, so a
notification can only ever be seen or changed by its recipient.
"""

import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from . import inbox


@login_required
@require_GET
def notifications_feed(request):
    """The bell's data: how many are unread, and the newest ones.

    Carries an ETag so an unchanged poll costs almost nothing: the browser sends
    the tag back and gets a 304 with no body. The count and the newest item's id
    together change whenever anything relevant changes, which is all the tag
    needs to capture.
    """
    data = inbox.feed(request.user)
    # The ETag must change when the list *or* the read state changes. The
    # per-item read flag plus the unread count covers both.
    signature = "|".join(
        [str(data["unread"]),
         ",".join(f"{item['id']}:{int(item['read'])}" for item in data["items"])])
    etag = '"nb-notif-%s"' % abs(hash(signature))

    if request.headers.get("If-None-Match") == etag:
        response = JsonResponse({}, status=304)
        response["ETag"] = etag
        return response

    response = JsonResponse(data)
    response["ETag"] = etag
    # Never let a cached feed hide a new notification.
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
def notifications_mark_read(request):
    """Mark one or more of the signed-in person's notifications as read.

    Body is JSON: ``{"ids": [1, 2, 3]}`` or ``{"all": true}``. Returns the new
    unread count so the badge can be updated without a second request.
    """
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        body = {}
    if body.get("all"):
        inbox.mark_read(request.user, everything=True)
    else:
        ids = body.get("ids")
        if isinstance(ids, (int, str)):
            ids = [ids]
        inbox.mark_read(request.user, ids=ids)
    return JsonResponse({"unread": inbox.unread_count(request.user)})
