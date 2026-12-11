from django.conf import settings
from django.db import migrations
from django.db.models.functions import Lower

from allauth.account import app_settings


def forwards(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    EmailAddress = apps.get_model("account.EmailAddress")
    User = apps.get_model(settings.AUTH_USER_MODEL)
    EmailAddress.objects.using(db_alias).exclude(email=Lower("email")).update(
        email=Lower("email")
    )
    email_field = app_settings.USER_MODEL_EMAIL_FIELD
    if email_field:
        User.objects.using(db_alias).exclude(
            **{email_field: Lower(email_field)}
        ).update(**{email_field: Lower(email_field)})


class Migration(migrations.Migration):
    dependencies = [
        ("account", "0005_emailaddress_idx_upper_email"),
        # This migration reads the app's own user table, which is made by
        # one of the app's migrations. On a database set up before the app
        # had its own user model, that table is created later than this
        # migration would otherwise run, so it has to wait for it.
        ("boards", "0016_move_users_to_the_app_model"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
