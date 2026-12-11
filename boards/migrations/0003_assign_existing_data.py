"""Move data from the single-organization version into a real tenant.

Everything that exists is given to the first organization (created if
needed), and every existing user becomes an admin of it, because before
roles existed every signed-in user could do everything.
"""

from django.conf import settings
from django.db import migrations


def forwards(apps, schema_editor):
    Organization = apps.get_model("boards", "Organization")
    Membership = apps.get_model("boards", "Membership")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    models = [apps.get_model("boards", n) for n in ("Asset", "Playlist", "Board")]

    has_data = any(m.objects.exists() for m in models)
    org = Organization.objects.order_by("pk").first()
    if org is None and not has_data:
        return
    if org is None:
        org = Organization.objects.create(name="My Organization")
    for m in models:
        m.objects.filter(organization__isnull=True).update(organization=org)
    for user in User.objects.all():
        Membership.objects.get_or_create(user=user, organization=org, defaults={"role": "admin"})


class Migration(migrations.Migration):
    dependencies = [
        ("boards", "0002_multi_org"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
