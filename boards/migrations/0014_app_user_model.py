"""Make the table for the app's own user model.

Django's own user model has no photo, and the photo is the one thing a
person wants to make their own, so the app carries its own user model
rather than bolting the picture onto a side table.

The model itself is written into the very first migration's *state*, so
that everything that points at a person has something to point at. This
migration makes the *table*, on top of the one Django already made, and
the existing accounts are copied across with the same ids. Everything that
points at a person — memberships, alert history, sign-up requests — keeps
pointing at the right person, because the ids did not change. The foreign
keys are then moved across to the new table in the next migration.

A brand new database gets the same table either way.
"""

from django.db import connection
from django.db import migrations


def _create_user_tables(apps, schema_editor):
    """Make the new user table for a database that was set up before it.

    A brand new database already has this, because the first migration
    creates it. An older one does not: the table used to belong to Django's
    own user model. Django's own table builder is used here so that the
    columns and the link tables come out right on every database.
    """
    tables = connection.introspection.table_names()
    if "boards_user" in tables:
        return

    NewUser = apps.get_model("boards", "User")
    # Creating the model also makes the two link tables it needs.
    schema_editor.create_model(NewUser)


def _drop_user_tables(apps, schema_editor):
    """Take the new tables away again when the migration is rolled back."""
    tables = connection.introspection.table_names()
    if "boards_user" not in tables:
        return

    NewUser = apps.get_model("boards", "User")
    schema_editor.delete_model(NewUser)


class Migration(migrations.Migration):

    dependencies = [
        ("boards", "0013_account_activation"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(_create_user_tables, _drop_user_tables),
    ]
