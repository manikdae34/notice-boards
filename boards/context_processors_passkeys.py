"""A context flag: is signing in with a passkey offered on this site?

The sign-in page shows the passkey button only when allauth has passkeys
switched on, so with passkeys off the page looks exactly as it did before.
This is its own tiny processor because the main one returns nothing for an
anonymous visitor, and the sign-in page is exactly where an anonymous visitor
is.
"""


def passkeys(request):
    try:
        from allauth.mfa import app_settings as mfa_settings
        enabled = "webauthn" in mfa_settings.SUPPORTED_TYPES and mfa_settings.PASSKEY_LOGIN_ENABLED
    except Exception:  # allauth.mfa is not installed: no passkeys on this site
        enabled = False
    return {"passkey_login_enabled": enabled}
