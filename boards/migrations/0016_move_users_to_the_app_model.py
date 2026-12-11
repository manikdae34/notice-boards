"""Move the accounts over to the app's own user model.

The app used to use Django's built-in user, which has no photo. Now that
people can have a picture, the app carries its own user model.

The existing accounts are copied over with the same ids, so everything that
points at a user — memberships, alert history, sign-up requests — still points
at the right person. The foreign keys are then moved across to the new table.
"""

from django.db import migrations, models
from django.db import connection

from boards import foreign_keys


def _old_links(table, user_column, other_column):
    """The rows of one of the old many-to-many tables, as plain pairs.

    The links are read with plain SQL so that no model has to be made for a
    table that only exists on older databases.
    """
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {user_column}, {other_column} FROM {table}")
        return cursor.fetchall()


def _old_user_model():
    """Django's built-in user, read straight from its own table.

    ``apps.get_model("auth", "User")`` hands back the swapped model now that
    the app has its own, so the old table is read through a model built here
    from the same fields Django's own user has. On a brand new database the
    old table was never made, and there is nothing to copy.
    """
    if "auth_user" not in connection.introspection.table_names():
        return None

    class OldUser(models.Model):
        password = models.CharField(max_length=128)
        last_login = models.DateTimeField(blank=True, null=True)
        is_superuser = models.BooleanField(default=False)
        username = models.CharField(max_length=150, unique=True)
        first_name = models.CharField(max_length=150, blank=True)
        last_name = models.CharField(max_length=150, blank=True)
        email = models.EmailField(max_length=254, blank=True)
        is_staff = models.BooleanField(default=False)
        is_active = models.BooleanField(default=True)
        date_joined = models.DateTimeField()

        class Meta:
            db_table = "auth_user"
            managed = False

    return OldUser


def _copy_users(apps, schema_editor):
    """Copy the accounts across, keeping their ids."""
    OldUser = _old_user_model()
    NewUser = apps.get_model("boards", "User")
    if OldUser is None:
        # A brand new database has never had the old user table.
        return

    for old in OldUser.objects.all():
        if NewUser.objects.filter(pk=old.pk).exists():
            continue
        NewUser.objects.create(
            pk=old.pk,
            password=old.password,
            last_login=old.last_login,
            is_superuser=old.is_superuser,
            username=old.username,
            first_name=old.first_name,
            last_name=old.last_name,
            email=old.email,
            is_staff=old.is_staff,
            is_active=old.is_active,
            date_joined=old.date_joined,
        )

    # The ids are the same on both sides, so the group and permission links
    # can be copied across by hand; only the through table's name changes.
    tables = connection.introspection.table_names()
    if "auth_user_groups" in tables:
        for user_id, group_id in _old_links("auth_user_groups", "user_id", "group_id"):
            if NewUser.objects.filter(pk=user_id).exists():
                NewUser.objects.get(pk=user_id).groups.add(group_id)
    if "auth_user_user_permissions" in tables:
        for user_id, permission_id in _old_links("auth_user_user_permissions", "user_id", "permission_id"):
            if NewUser.objects.filter(pk=user_id).exists():
                NewUser.objects.get(pk=user_id).user_permissions.add(permission_id)


def _restore_users(apps, schema_editor):
    """Put the accounts back on Django's own user model."""
    OldUser = _old_user_model()
    NewUser = apps.get_model("boards", "User")
    if OldUser is None:
        return
    for new in NewUser.objects.all():
        if OldUser.objects.filter(pk=new.pk).exists():
            continue
        OldUser.objects.create(
            pk=new.pk,
            password=new.password,
            last_login=new.last_login,
            is_superuser=new.is_superuser,
            username=new.username,
            first_name=new.first_name,
            last_name=new.last_name,
            email=new.email,
            is_staff=new.is_staff,
            is_active=new.is_active,
            date_joined=new.date_joined,
        )


def _point_keys_at_the_new_table(apps, schema_editor):
    """Make the stored constraints name the new user table.

    The migrations that came before this one already had the foreign keys
    pointing at ``settings.AUTH_USER_MODEL``, so Django saw no change to
    make and left the stored definitions alone. On SQLite the constraint is
    kept with the table itself, so it still names Django's old ``auth_user``
    table. The rows are all correct — it is only the stored definition that
    is stale — so only the definition is rewritten here, and every row is
    kept.
    """
    app_tables = {m._meta.db_table for m in apps.get_app_config("boards").get_models()}
    stale = foreign_keys.stale_tables(app_tables)
    if not stale:
        return
    foreign_keys.repair(stale, "boards_user")


def _drop_user_tables(apps, schema_editor):
    """Take the new table away again when the migration is rolled back."""
    OldUser = _old_user_model()
    NewUser = apps.get_model("boards", "User")
    tables = connection.introspection.table_names()
    if "boards_user" not in tables:
        return

    if OldUser is None:
        # A brand new database never had the old user table, so there is
        # nothing to put the accounts back on.
        schema_editor.delete_model(NewUser)
        return

    for new in NewUser.objects.all():
        if OldUser.objects.filter(pk=new.pk).exists():
            continue
        OldUser.objects.create(
            pk=new.pk,
            password=new.password,
            last_login=new.last_login,
            is_superuser=new.is_superuser,
            username=new.username,
            first_name=new.first_name,
            last_name=new.last_name,
            email=new.email,
            is_staff=new.is_staff,
            is_active=new.is_active,
            date_joined=new.date_joined,
        )

    schema_editor.delete_model(NewUser)


class Migration(migrations.Migration):

    # The step that rewrites the stored constraints runs a VACUUM, which
    # SQLite will not do inside a transaction. The migration therefore is
    # not atomic: if it fails half way, running it again picks up where it
    # left off, because every step of it can be run twice safely.
    atomic = False

    dependencies = [
        ("boards", "0015_user_photo_no_null"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(_copy_users, _restore_users),
        migrations.RunPython(_point_keys_at_the_new_table, migrations.RunPython.noop),
    ]
