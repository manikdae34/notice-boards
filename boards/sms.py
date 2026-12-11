"""Sending text messages (SMS).

Like Django's email backends, the gateway is chosen in settings
(``SMS_BACKEND``): ``console`` prints texts to the server log, ``twilio``
uses Twilio's REST API, ``http`` calls any bulk SMS gateway with a simple
HTTP API (most Bangladeshi providers work this way), ``locmem`` keeps them in
``sms.outbox`` for tests, and ``off`` sends nothing.

Phone numbers are stored in E.164 form (``+8801711223344``). ``normalize``
turns what people type ("01711-223344", "+880 1711 223344") into that.
"""

import base64
import json
import logging
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.utils.translation import gettext as _

log = logging.getLogger(__name__)

outbox = []  # filled by the locmem backend
_print_lock = threading.Lock()


class SmsError(Exception):
    pass


# ---------------------------------------------------------------- phone numbers

def normalize(raw, country_code=None):
    """The number in E.164 form, or None if it doesn't look like a phone number."""
    cc = (country_code if country_code is not None else settings.SMS_DEFAULT_COUNTRY_CODE).lstrip("+")
    text = re.sub(r"[\s\-().]", "", raw or "")
    if not text:
        return None
    if text.startswith("+"):
        digits = text[1:]
    elif text.startswith("00"):
        digits = text[2:]
    elif text.startswith("0"):
        digits = cc + text[1:] if len(text) >= 8 else ""  # a national number: 01711223344
    elif len(text) <= 10:
        digits = cc + text if len(text) >= 7 else ""  # national number without the leading 0
    else:
        digits = text  # already has a country code
    if not digits.isdigit() or not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    return "+" + digits


def split_numbers(text):
    return [n for n in (part.strip() for part in re.split(r"[\n,;]+", text or "")) if n]


def invalid_numbers(text):
    return [n for n in split_numbers(text) if normalize(n) is None]


def gateway_format(number, style):
    digits = number.lstrip("+")
    if style == "e164":
        return number
    cc = settings.SMS_DEFAULT_COUNTRY_CODE
    if style == "local" and cc and digits.startswith(cc):
        return "0" + digits[len(cc):]
    return digits


_PLAIN = str.maketrans({"—": "-", "–": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "…": "...", "\u00a0": " "})


def plain(message):
    """Swap typographic punctuation for plain ASCII. One curly quote or dash would otherwise
    switch the whole text to Unicode SMS, which fits less than half as many letters per part."""
    return message.translate(_PLAIN)


def parts(message):
    """How many SMS parts a message takes: Bangla and other non-GSM text fits fewer letters per part."""
    gsm = all(ord(c) < 128 for c in message)
    single, multi = (160, 153) if gsm else (70, 67)
    n = len(message)
    return 1 if n <= single else -(-n // multi)


# ---------------------------------------------------------------- status

def status():
    """(state, explanation) for the settings page. state: ready, console, off or incomplete."""
    backend = settings.SMS_BACKEND
    if backend in ("console", "locmem"):
        return backend, ""
    if backend == "off":
        return "off", ""
    if backend == "twilio":
        missing = [n for n in ("SMS_TWILIO_ACCOUNT_SID", "SMS_TWILIO_AUTH_TOKEN", "SMS_TWILIO_FROM")
                   if not getattr(settings, n)]
    elif backend == "http":
        missing = [] if settings.SMS_HTTP_URL else ["SMS_HTTP_URL"]
    else:
        return "incomplete", _("Unknown SMS_BACKEND “%(name)s”.") % {"name": backend}
    if missing:
        return "incomplete", _("Missing in .env: %(names)s.") % {"names": ", ".join(missing)}
    return "ready", ""


# ---------------------------------------------------------------- sending

def send(number, message):
    """Send one text. Raises SmsError if the gateway refuses or can't be reached."""
    backend = settings.SMS_BACKEND
    if backend == "off":
        raise SmsError(_("SMS is switched off on this server."))
    if backend == "locmem":
        outbox.append({"to": number, "body": message})
    elif backend == "console":
        with _print_lock:
            sys.stdout.write(f"{'-' * 30} SMS to {number} ({parts(message)} part(s))\n{message}\n{'-' * 30}\n")
            sys.stdout.flush()
    elif backend == "twilio":
        _send_twilio(number, message)
    elif backend == "http":
        _send_http(number, message)
    else:
        raise SmsError(f"Unknown SMS_BACKEND {backend!r}")


def send_many(numbers, message):
    """Send the same text to several numbers. Returns how many went out; failures are logged."""
    sent = 0
    for number in numbers:
        try:
            send(number, message)
            sent += 1
        except Exception:
            log.exception("Could not send SMS to %s", _mask(number))
    return sent


def _mask(number):
    return number[:-4] + "****" if len(number) > 6 else "****"


def _request(req):
    try:
        with urllib.request.urlopen(req, timeout=settings.SMS_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise SmsError(f"HTTP {exc.code}: {body[:200]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SmsError(str(getattr(exc, "reason", exc))) from exc


def _send_twilio(number, message):
    sid, token = settings.SMS_TWILIO_ACCOUNT_SID, settings.SMS_TWILIO_AUTH_TOKEN
    if not (sid and token and settings.SMS_TWILIO_FROM):
        raise SmsError("Twilio is not fully set up (SMS_TWILIO_* in .env).")
    data = urllib.parse.urlencode({"To": number, "From": settings.SMS_TWILIO_FROM, "Body": message}).encode()
    req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", data=data)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    _, body = _request(req)
    try:
        if json.loads(body).get("error_code"):
            raise SmsError(body[:200])
    except ValueError:
        pass


def _fill(template, number, message):
    to = urllib.parse.quote_plus(gateway_format(number, settings.SMS_HTTP_NUMBER_FORMAT))
    return template.replace("{to}", to).replace("{message}", urllib.parse.quote_plus(message))


def _send_http(number, message):
    if not settings.SMS_HTTP_URL:
        raise SmsError("SMS_HTTP_URL is not set in .env.")
    url = _fill(settings.SMS_HTTP_URL, number, message)
    if settings.SMS_HTTP_METHOD == "POST":
        req = urllib.request.Request(url, data=_fill(settings.SMS_HTTP_BODY, number, message).encode(), method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    else:
        req = urllib.request.Request(url)
    _, body = _request(req)
    expected = settings.SMS_HTTP_SUCCESS_TEXT
    if expected and expected.lower() not in body.lower():
        raise SmsError(f"Gateway reply: {body[:200]}")
