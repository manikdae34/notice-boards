"""Print a new VAPID key pair for browser push notifications, ready for .env.

    python manage.py generate_vapid_keys

Generate once per site and keep the private key secret. Changing the keys
later means everyone has to turn notifications on again in their browser.
"""

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.core.management.base import BaseCommand


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Command(BaseCommand):
    help = "Print a new VAPID key pair for push notifications, to paste into .env."

    def handle(self, *args, **options):
        key = ec.generate_private_key(ec.SECP256R1())
        private = key.private_numbers().private_value.to_bytes(32, "big")
        public = key.public_key().public_bytes(serialization.Encoding.X962,
                                               serialization.PublicFormat.UncompressedPoint)
        self.stdout.write(f"PUSH_VAPID_PUBLIC_KEY={b64(public)}")
        self.stdout.write(f"PUSH_VAPID_PRIVATE_KEY={b64(private)}")
