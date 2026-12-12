from django.apps import AppConfig


class BoardsConfig(AppConfig):
    name = 'boards'

    def ready(self):
        """Teach allauth's passkey check which origins the site is served from.

        allauth builds the ``fido2`` server itself and offers no way to change
        how an origin is judged. Its own rule refuses every plain-http origin
        except ``http://localhost``, which is stricter than the browsers: they
        treat ``http://127.0.0.1:8000`` as a secure origin too, so a passkey
        made there is signed without complaint and then thrown away by the
        server with a bare "Incorrect code."

        The server is therefore replaced with one that judges origins by this
        app's rule (see ``boards.passkeys.origin_checker``). Only the origin
        check changes: the signature, the challenge and the credential id are
        still checked by ``fido2`` itself.
        """
        from allauth.mfa.webauthn.internal import auth as webauthn_auth

        from .passkeys import origin_checker

        def get_server():
            from fido2.server import Fido2Server
            from fido2.webauthn import PublicKeyCredentialRpEntity

            from allauth.mfa.adapter import get_adapter

            rp = PublicKeyCredentialRpEntity(
                **get_adapter().get_public_key_credential_rp_entity())
            return Fido2Server(rp, verify_origin=origin_checker(rp.id))

        webauthn_auth.get_server = get_server
