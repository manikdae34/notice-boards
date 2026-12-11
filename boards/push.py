"""Browser push notifications (Web Push).

Each browser that turns notifications on gives us a subscription: an
endpoint at its push service (Google, Mozilla, Apple, Microsoft) plus keys to
encrypt for it. We sign each request with this server's VAPID key pair, set
in .env (``manage.py generate_vapid_keys`` makes one).

Only endpoints on ``PUSH_ALLOWED_HOSTS`` are accepted, so a made-up
subscription can't make the server send requests to other addresses.
"""

import base64
import json
import logging
from functools import lru_cache
from urllib.parse import urlparse

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _

log = logging.getLogger(__name__)

GONE = (404, 410)  # the browser unsubscribed or the subscription expired


class PushError(Exception):
    pass


def status():
    """(state, explanation) for the settings page. state: ready or incomplete."""
    missing = [n for n in ("PUSH_VAPID_PUBLIC_KEY", "PUSH_VAPID_PRIVATE_KEY", "PUSH_VAPID_SUBJECT")
               if not getattr(settings, n)]
    if missing:
        return "incomplete", _("Missing in .env: %(names)s.") % {"names": ", ".join(missing)}
    try:
        _vapid(settings.PUSH_VAPID_PRIVATE_KEY)
    except Exception:
        return "incomplete", _("PUSH_VAPID_PRIVATE_KEY in .env isn't a valid key.")
    return "ready", ""


def is_ready():
    return status()[0] == "ready"


@lru_cache(maxsize=4)
def _vapid(private_key):
    from py_vapid import Vapid02
    return Vapid02.from_string(private_key)


def _b64(text, size):
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        return False
    return len(raw) == size


def allowed_endpoint(url):
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        host == allowed or host.endswith("." + allowed) for allowed in settings.PUSH_ALLOWED_HOSTS)


def clean_subscription(data):
    """The endpoint and keys from a browser's PushSubscription JSON, or raise PushError."""
    if not isinstance(data, dict):
        raise PushError("Not a subscription.")
    endpoint = str(data.get("endpoint") or "")
    keys = data.get("keys") or {}
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    if len(endpoint) > 1000 or not allowed_endpoint(endpoint):
        raise PushError("This push service isn't allowed.")
    if not (_b64(p256dh, 65) and _b64(auth, 16)):
        raise PushError("The subscription keys are not valid.")
    return {"endpoint": endpoint, "p256dh": p256dh, "auth": auth}


def send(subscription, payload, topic=None):
    """Send one notification. Deletes the subscription if the browser has dropped it.

    Returns True if the push service accepted it. Raises PushError for other failures."""
    from pywebpush import WebPushException, webpush

    if not is_ready():
        raise PushError(status()[1])
    if not allowed_endpoint(subscription.endpoint):
        subscription.delete()
        raise PushError("This push service isn't allowed.")
    headers = {"Urgency": "high"}
    if topic:
        headers["Topic"] = topic  # a newer notification with the same topic replaces an undelivered one
    try:
        webpush(subscription.info(), json.dumps(payload), vapid_private_key=_vapid(settings.PUSH_VAPID_PRIVATE_KEY),
                vapid_claims={"sub": settings.PUSH_VAPID_SUBJECT}, ttl=settings.PUSH_TTL,
                headers=headers, timeout=settings.PUSH_TIMEOUT)
    except WebPushException as exc:
        code = getattr(exc.response, "status_code", None)
        if code in GONE:
            subscription.delete()
            return False
        raise PushError(f"Push service answered {code}: {exc}") from exc
    except Exception as exc:  # network trouble
        raise PushError(str(exc)) from exc
    type(subscription).objects.filter(pk=subscription.pk).update(last_sent_at=timezone.now())
    return True


def send_many(subscriptions, build_payload, topic=None):
    """Send to several browsers. build_payload(language) makes the message. Returns how many were accepted."""
    sent, cache = 0, {}
    for sub in subscriptions:
        if sub.language not in cache:
            cache[sub.language] = build_payload(sub.language)
        try:
            sent += send(sub, cache[sub.language], topic)
        except Exception:
            log.exception("Could not send a push notification to subscription %s", sub.pk)
    return sent
