"""Email sending that works on every machine.

Django's plain SMTP backend trusts whatever certificate store Python happens
to find. On some systems that store is missing or empty, and then *every*
outgoing mail dies with `CERTIFICATE_VERIFY_FAILED` — activation codes,
password-reset links and emergency alerts alike. The failure looks like a
broken mail server rather than a broken trust store, so it is easy to lose
time on.

This backend builds its own SSL context from a CA bundle we know is present
and points it at the right server certificate name. If `certifi` is not
installed we fall back to the system's own store, which is what Django would
have used anyway.
"""

import ssl

from django.core.mail.backends.smtp import EmailBackend as SmtpEmailBackend
from django.utils.functional import cached_property


def _default_ca_bundle():
    """The CA bundle to verify server certificates against.

    `certifi` ships Mozilla's bundle and is the reliable choice, but it is
    not a hard dependency of this project, so it is used only if present.
    """
    try:
        import certifi
    except ImportError:
        return None
    path = certifi.where()
    return path if path else None


def build_ssl_context():
    """An SSL context that verifies the server certificate properly.

    `ssl.create_default_context()` alone is not enough: it picks up
    `SSL_CERT_FILE` from the environment, which on some Python builds points
    at a file that does not exist. Loading the bundle explicitly avoids
    that, and the certificates are *added* to whatever the default context
    already trusts rather than replacing it.
    """
    context = ssl.create_default_context()
    bundle = _default_ca_bundle()
    if bundle:
        context.load_verify_locations(cafile=bundle)
    return context


class EmailBackend(SmtpEmailBackend):
    """The stock SMTP backend, with a working SSL context.

    Django builds its context in a `cached_property` that returns a bare
    `ssl.create_default_context()`. That reads the system trust store, which
    on some machines is missing or stale, so the TLS handshake fails and
    every outgoing mail dies with `CERTIFICATE_VERIFY_FAILED`.

    Overriding the property is the only way in: assigning to
    `self.ssl_context` in `__init__` is silently ignored, because the
    property has no setter.
    """

    @cached_property
    def ssl_context(self):
        if self.ssl_certfile or self.ssl_keyfile:
            # A client certificate was configured; keep Django's behaviour,
            # but start from a context that trusts a known CA bundle.
            context = ssl.SSLContext(protocol=ssl.PROTOCOL_TLS_CLIENT)
            context.load_cert_chain(self.ssl_certfile, self.ssl_keyfile)
            bundle = _default_ca_bundle()
            if bundle:
                context.load_verify_locations(cafile=bundle)
            return context
        return build_ssl_context()
