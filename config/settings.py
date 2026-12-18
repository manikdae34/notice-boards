"""Django settings for the Notice Board project.

Values that differ between machines come from environment variables, so the
same file works for development and production. They can be put in a `.env`
file next to manage.py (see .env.example); variables already set in the real
environment win over the file.
"""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def env(name, default=""):
    """An environment variable; a blank value (e.g. `NAME=` in .env) counts as not set."""
    value = os.environ.get(name, "").strip()
    return value if value else default


def env_bool(name, default=False):
    return env(name, str(default)).lower() in {"1", "true", "yes", "on"}


def env_int(name, default):
    return int(env(name, default))


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


DEV_SECRET_KEY = "dev-only-insecure-key-change-me-in-production-0123456789abcdef"
SECRET_KEY = env("DJANGO_SECRET_KEY", DEV_SECRET_KEY)
DEBUG = env_bool("DJANGO_DEBUG", True)
if not DEBUG and SECRET_KEY == DEV_SECRET_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY (in .env or the environment) before running with DJANGO_DEBUG=0.")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# --- HTTPS hardening ------------------------------------------------------
# These are off by default so that `runserver` over plain HTTP keeps working.
# Set DJANGO_HTTPS=1 in .env once the site is served over HTTPS; each of the
# settings below is safe from then on. HSTS is opt-in on purpose: it tells
# browsers to refuse plain HTTP for this site for DJANGO_HSTS_SECONDS, so it
# should only be switched on once HTTPS is known to work.
HTTPS = env_bool("DJANGO_HTTPS", False)
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", HTTPS)
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_SECURE = HTTPS
SECURE_HSTS_SECONDS = env_int("DJANGO_HSTS_SECONDS", 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = env_bool("DJANGO_HSTS_PRELOAD", False)
# Behind nginx (or another proxy) that terminates TLS, the request arrives as
# HTTP and the proxy says it was secure in a header. Without this, Django
# would think every request was insecure and redirect in a loop.
if env_bool("DJANGO_BEHIND_PROXY", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # The proxy also passes the address the browser used. Django must take the
    # host from that header, not from the proxy's own address: a passkey is
    # tied to the host the browser saw, so a wrong host here makes every
    # passkey unusable.
    USE_X_FORWARDED_HOST = True

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "boards",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    # Sign in with a passkey (WebAuthn/FIDO2): the key is checked by
    # django-allauth and the `fido2` library, so no cryptography is written
    # here. Its own migrations are used as they come.
    "allauth.mfa",
    # The social sign-in providers. Each one is listed here so that its own
    # page can be reached; a provider with no client id in the .env file is
    # simply never offered on the sign-in page.
    "allauth.socialaccount.providers.google",
    "allauth.socialaccount.providers.microsoft",
    "allauth.socialaccount.providers.facebook",
    "allauth.socialaccount.providers.github",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # allauth needs this: without it allauth refuses to start.
    "allauth.account.middleware.AccountMiddleware",
    "boards.tenancy.CurrentOrganizationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # allauth's templates are overridden from here, so they win over
        # the ones allauth ships.
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "boards.context_processors.site",
                "boards.context_processors.organization",
                "boards.context_processors_passkeys.passkeys",
            ],
        },
    },
]

# allauth's own migrations are used, with one change: the two that make the
# tables pointing at the user model wait until the app's own migration has
# created that table. Without this, a database set up before the app had its
# own user model cannot be upgraded: allauth's migrations run first and look
# for a table that is not there yet.
#
# The copies live in boards/allauth_migrations/. They are allauth's own
# files, with the one added dependency. When allauth is upgraded, the new
# migration files are copied over the same way.
MIGRATION_MODULES = {
    "account": "boards.allauth_migrations.account",
    "socialaccount": "boards.allauth_migrations.socialaccount",
}

WSGI_APPLICATION = "config.wsgi.application"

# SQLite by default. Set DJANGO_DB_ENGINE=postgresql to use PostgreSQL with
# the DJANGO_DB_* credentials below. The psycopg driver is in
# requirements.txt, so it is installed either way.
DB_ENGINE = env("DJANGO_DB_ENGINE", "sqlite3").lower()
if DB_ENGINE in {"postgres", "postgresql"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DJANGO_DB_NAME", "noticeboard"),
            "USER": env("DJANGO_DB_USER", ""),
            "PASSWORD": env("DJANGO_DB_PASSWORD", ""),
            "HOST": env("DJANGO_DB_HOST", "localhost"),
            "PORT": env("DJANGO_DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": env("DJANGO_DB_PATH", BASE_DIR / "db.sqlite3"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# The app brings its own user model so that a person can have a photo. This
# cannot be changed once the first migration has run.
AUTH_USER_MODEL = "boards.User"

LANGUAGE_CODE = "en"
LANGUAGES = [("en", _("English")), ("bn", _("Bangla"))]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = env("DJANGO_TIME_ZONE", "Asia/Dhaka")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# nginx tells browsers and Cloudflare to keep static files for 30 days. So in
# production each file's name carries a fingerprint of its contents
# (app.3f2a9c1b04de.css): a changed file has a new address, and nobody is left
# with yesterday's stylesheet under today's page. `collectstatic` writes the
# names, so development and the tests, which do not run it, use the plain ones.
if not DEBUG and "test" not in sys.argv:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
    }
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", BASE_DIR / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTHENTICATION_BACKENDS = ["boards.auth.UsernameOrEmailBackend"]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# --- django-allauth -------------------------------------------------------
# Sign in with a username or an email address. The app's own backend does
# the matching; allauth just asks it.
ACCOUNT_LOGIN_METHODS = {"username", "email"}

# The forms are the app's own, so the sign-in and sign-up pages keep the
# wording, the fields and the rules they have always had.
ACCOUNT_FORMS = {
    "login": "boards.forms.AllauthLoginForm",
    "signup": "boards.forms.AllauthSignupForm",
}

# The fields the sign-up page asks for, in order. "username" is not among
# them: it is worked out from the email address.
ACCOUNT_SIGNUP_FIELDS = ["first_name*", "email*", "password1*", "password2*"]

# The app proves email addresses with its own six-digit code, so allauth's
# verification is switched off. Turning it on would send a second email and
# keep the account locked until that one is clicked.
ACCOUNT_EMAIL_VERIFICATION = "none"

# The username comes from the email address, the way the app has always
# built it.
ACCOUNT_ADAPTER = "boards.allauth_adapter.NoticeBoardAccountAdapter"

# Keep the session expiry the app has always had.
ACCOUNT_SESSION_REMEMBER = True

# One address can only belong to one account.
ACCOUNT_UNIQUE_EMAIL = True

# allauth's own emails should look like the rest of the app's.
ACCOUNT_EMAIL_SUBJECT_PREFIX = "[Notice Board] "

# allauth counts failed sign-in attempts per address and per IP. The app's
# own limit is much higher than allauth's default, so allauth's is raised to
# match: five tries in five minutes would lock out a person who mistypes
# their password a few times, and it would also trip over the test suite,
# which makes many attempts against one address.
ACCOUNT_RATE_LIMITS = {
    "login": "60/m/ip",
    "login_failed": "20/m/ip,20/5m/key",
    "signup": "60/m/ip",
}

# --- signing in with Google, Microsoft, Facebook or GitHub -----------------
# The client id and the secret come from the .env file, so they are never
# written down in this file and never reach the database.
#
# A provider whose client id is blank is left out entirely. allauth then
# has nothing to offer for it, and its button never appears on the sign-in
# page. That is what keeps the page tidy when only one of them is set up.
SOCIALACCOUNT_PROVIDERS = {}


def _social_app(name, client_id, secret, **extra):
    """One provider's details, or nothing at all when it is not set up."""
    if not client_id or not secret:
        return None
    app = {"client_id": client_id, "secret": secret}
    app.update(extra)
    return {name: {"APP": app}}


for _provider in [
    _social_app("google",
                env("SOCIAL_GOOGLE_CLIENT_ID"),
                env("SOCIAL_GOOGLE_SECRET")),
    _social_app("microsoft",
                env("SOCIAL_MICROSOFT_CLIENT_ID"),
                env("SOCIAL_MICROSOFT_SECRET"),
                settings={"tenant": env("SOCIAL_MICROSOFT_TENANT", "common")}),
    _social_app("facebook",
                env("SOCIAL_FACEBOOK_CLIENT_ID"),
                env("SOCIAL_FACEBOOK_SECRET")),
    _social_app("github",
                env("SOCIAL_GITHUB_CLIENT_ID"),
                env("SOCIAL_GITHUB_SECRET")),
]:
    if _provider:
        SOCIALACCOUNT_PROVIDERS.update(_provider)

# A person who arrives through one of these providers has already proved
# their email address with the provider, so no six-digit code is needed.
# The exception is a provider that shares no address: the one the person
# types in instead is proved with the code.
# The account still waits for an admin to give it a role, as every other
# signup does.
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True

# A provider that is not set up has no page. allauth would answer with a
# server error; this says "not found" instead.
SOCIALACCOUNT_ADAPTER = "boards.social.NoticeBoardSocialAdapter"

# The page shown when a provider's answer is not enough to open an account.
SOCIALACCOUNT_FORMS = {"signup": "boards.forms.SocialSignupForm"}

# --- signing in with a passkey ---------------------------------------------
# A passkey is the phone's or computer's own fingerprint, face or PIN. The
# browser handles the key; allauth and `fido2` check the signature on the
# server. Only WebAuthn is turned on: the app wants a second way to sign in,
# not TOTP apps or recovery codes, so those stay off and no extra pages exist.
MFA_SUPPORTED_TYPES = ["webauthn"]
# Signing in with nothing but the passkey, from the sign-in page. This is the
# button next to the password box.
MFA_PASSKEY_LOGIN_ENABLED = True
# Creating a passkey as part of sign-up is left off: accounts must be approved
# by an admin first, so a passkey is added afterwards from My account.
MFA_PASSKEY_SIGNUP_ENABLED = False
# Ask for the fingerprint/face/PIN when signing in, not merely when one is
# available. A passkey that only proves it exists is not a second factor.
MFA_WEBAUTHN_USER_VERIFICATION = "required"
# How a passkey is labelled on the person's phone.
MFA_TOTP_ISSUER = env("NOTICEBOARD_SITE_NAME", "Notice Board")
MFA_ADAPTER = "boards.passkeys.NoticeBoardMFAAdapter"
# Adding a passkey changes how the account can be reached, so a stolen, already
# open session must not be able to do it: the person proves the password again
# first. Real play "Add a passkey" runs that check inline, so it feels like one
# step rather than being sent to a separate allauth page.
MFA_REAUTHENTICATION_REQUIRED = True

# The board editor shows a live preview of the display page in an iframe.
X_FRAME_OPTIONS = "SAMEORIGIN"

# Email, used for "forgot password" links. In development the email is printed
# to the console; set DJANGO_EMAIL_HOST (and friends) to send real mail.
EMAIL_HOST = env("DJANGO_EMAIL_HOST", "")
EMAIL_BACKEND = env(
    "DJANGO_EMAIL_BACKEND",
    # boards.mail.EmailBackend is Django's SMTP backend with an SSL context
    # built from a CA bundle we know exists. The stock backend relies on the
    # system's certificate store, which on some machines is missing, and then
    # every outgoing mail fails with CERTIFICATE_VERIFY_FAILED.
    "boards.mail.EmailBackend" if EMAIL_HOST else "django.core.mail.backends.console.EmailBackend",
)
EMAIL_PORT = env_int("DJANGO_EMAIL_PORT", 587)
EMAIL_HOST_USER = env("DJANGO_EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("DJANGO_EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("DJANGO_EMAIL_USE_TLS", EMAIL_PORT == 587)
EMAIL_USE_SSL = env_bool("DJANGO_EMAIL_USE_SSL", EMAIL_PORT == 465)
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = env("DJANGO_DEFAULT_FROM_EMAIL", "Notice Board <noreply@localhost>")

# Password reset links stop working after this many seconds (and after one use).
PASSWORD_RESET_TIMEOUT = env_int("DJANGO_PASSWORD_RESET_TIMEOUT", 2 * 3600)
# Abuse limits for the "forgot password" form, per hour.
PASSWORD_RESET_THROTTLE_WINDOW = 3600
PASSWORD_RESET_MAX_PER_IP = 10
PASSWORD_RESET_MAX_PER_EMAIL = 3

# Email activation for accounts people create for themselves. The code and the
# link both stop working after this many seconds.
ACTIVATION_TIMEOUT = env_int("DJANGO_ACTIVATION_TIMEOUT", 24 * 3600)
# How many wrong codes are allowed before the code is locked and must be re-sent.
ACTIVATION_MAX_ATTEMPTS = env_int("DJANGO_ACTIVATION_MAX_ATTEMPTS", 5)
# Abuse limits for "send a new code", per hour.
ACTIVATION_THROTTLE_WINDOW = 3600
ACTIVATION_MAX_PER_EMAIL = env_int("DJANGO_ACTIVATION_MAX_PER_EMAIL", 5)
ACTIVATION_MAX_PER_IP = env_int("DJANGO_ACTIVATION_MAX_PER_IP", 10)

# Notice board specific settings
NOTICEBOARD_MAX_UPLOAD_MB = env_int("NOTICEBOARD_MAX_UPLOAD_MB", 200)
# A screen counts as online if it polled within this many seconds.
NOTICEBOARD_ONLINE_WINDOW = 90
# How often display screens poll for changes, in seconds.
NOTICEBOARD_POLL_SECONDS = env_int("NOTICEBOARD_POLL_SECONDS", 15)
# How long a browser remembers that it unlocked a protected screen (default 30 days).
NOTICEBOARD_SCREEN_UNLOCK_SECONDS = env_int("NOTICEBOARD_SCREEN_UNLOCK_SECONDS", 30 * 24 * 3600)
# Wrong screen passwords allowed within the window, per visitor and per board.
NOTICEBOARD_SCREEN_MAX_ATTEMPTS = env_int("NOTICEBOARD_SCREEN_MAX_ATTEMPTS", 5)
NOTICEBOARD_SCREEN_BOARD_MAX_ATTEMPTS = env_int("NOTICEBOARD_SCREEN_BOARD_MAX_ATTEMPTS", 25)
NOTICEBOARD_SCREEN_ATTEMPT_WINDOW = env_int("NOTICEBOARD_SCREEN_ATTEMPT_WINDOW", 300)
# Public address of this site, e.g. https://notice.example.gov.bd. Used for
# links in alert emails sent outside a web request (the cron command).
NOTICEBOARD_SITE_URL = env("NOTICEBOARD_SITE_URL", "").rstrip("/")
# Send alert emails in a background thread so a slow mail server never holds
# up a screen or a page. Tests switch this off.
NOTICEBOARD_ALERT_EMAIL_ASYNC = env_bool("NOTICEBOARD_ALERT_EMAIL_ASYNC", True)

# SMS for emergency alerts. Backends: "console" (print to the server log),
# "twilio", "http" (any bulk SMS gateway with a simple HTTP API) or "off".
# With no backend chosen, console is used, like email.
SMS_BACKEND = env("SMS_BACKEND", "console").lower()
# Numbers written without a country code ("01711-223344") get this one.
SMS_DEFAULT_COUNTRY_CODE = env("SMS_DEFAULT_COUNTRY_CODE", "880").lstrip("+")
# A safety cap: SMS costs money, so one alert never texts more people than this.
SMS_MAX_PER_ALERT = env_int("SMS_MAX_PER_ALERT", 50)
# Alert text longer than this is cut short, to keep each SMS to a few parts.
SMS_MAX_TEXT = env_int("SMS_MAX_TEXT", 160)
SMS_TIMEOUT = 15
# Twilio
SMS_TWILIO_ACCOUNT_SID = env("SMS_TWILIO_ACCOUNT_SID", "")
SMS_TWILIO_AUTH_TOKEN = env("SMS_TWILIO_AUTH_TOKEN", "")
SMS_TWILIO_FROM = env("SMS_TWILIO_FROM", "")
# Generic HTTP gateway. {to} and {message} in the URL or body are replaced
# (URL-encoded). Example:
#   https://gateway.example.com/api/send?api_key=KEY&senderid=ID&number={to}&message={message}
SMS_HTTP_URL = env("SMS_HTTP_URL", "")
SMS_HTTP_METHOD = env("SMS_HTTP_METHOD", "GET").upper()
# Form body for POST, e.g. api_key=KEY&number={to}&message={message}
SMS_HTTP_BODY = env("SMS_HTTP_BODY", "")
# How the gateway wants numbers: "e164" (+8801711223344), "digits" (8801711223344)
# or "local" (01711223344).
SMS_HTTP_NUMBER_FORMAT = env("SMS_HTTP_NUMBER_FORMAT", "digits").lower()
# Optional: text the gateway's reply must contain to count as sent.
SMS_HTTP_SUCCESS_TEXT = env("SMS_HTTP_SUCCESS_TEXT", "")

# Browser push notifications for emergency alerts (Web Push with VAPID keys).
# Create the keys once with: python manage.py generate_vapid_keys
PUSH_VAPID_PUBLIC_KEY = env("PUSH_VAPID_PUBLIC_KEY", "")
PUSH_VAPID_PRIVATE_KEY = env("PUSH_VAPID_PRIVATE_KEY", "")
# A contact for the push services, "mailto:you@example.com" or your site's https:// address.
PUSH_VAPID_SUBJECT = env("PUSH_VAPID_SUBJECT", "")
# Only these push services are ever contacted (host or a parent domain), so a
# made-up subscription can't make the server call other addresses.
PUSH_ALLOWED_HOSTS = env_list(
    "PUSH_ALLOWED_HOSTS",
    "fcm.googleapis.com,android.googleapis.com,push.services.mozilla.com,notify.windows.com,push.apple.com",
)
# A notification nobody's device picked up within this many seconds is dropped.
PUSH_TTL = env_int("PUSH_TTL", 3600)
PUSH_TIMEOUT = 10
