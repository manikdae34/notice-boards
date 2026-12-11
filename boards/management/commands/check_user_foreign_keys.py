"""Check that the database's foreign keys point at the app's own user table.

    python manage.py check_user_foreign_keys

A database that was made before the app had its own user model can keep its
foreign keys pointing at Django's old ``auth_user`` table. The rows are all
there and correct, but any insert that points at a person is then refused
with "FOREIGN KEY constraint failed" — so signing up is impossible.

This looks at the database as it really is, not at a copy of it, which is
why it is a command rather than a test: a test runs against a database made
for the test, which is always free of the fault.

Pass ``--repair`` to fix it. Every row is kept: only the stored definition of
the constraint is changed.
"""

from django.apps import apps
from django.core.management.base import BaseCommand

from boards import foreign_keys


class Command(BaseCommand):
    help = "Check (and optionally repair) the foreign keys that point at a person."

    def add_arguments(self, parser):
        parser.add_argument(
            "--repair", action="store_true",
            help="Point the foreign keys at the app's own user table.")

    def handle(self, *args, **options):
        user_table = apps.get_model("boards", "User")._meta.db_table
        app_tables = {m._meta.db_table for m in apps.get_app_config("boards").get_models()}

        stale = foreign_keys.stale_tables(app_tables)
        if not stale:
            self.stdout.write(self.style.SUCCESS(
                f"Every foreign key points at {user_table}. Nothing to do."))
            return

        for name in stale:
            self.stdout.write(f"{name}: the foreign key names the old user table.")

        if not options["repair"]:
            self.stderr.write(self.style.ERROR(
                "Some foreign keys point at the old user table. "
                "Run this command again with --repair to fix them."))
            return

        foreign_keys.repair(stale, user_table)
        self.stdout.write(self.style.SUCCESS("Repaired. Checking that nothing is broken."))
        broken = foreign_keys.broken_rows()
        if broken:
            self.stderr.write(self.style.ERROR(f"Foreign keys are broken: {broken}"))
            return
        self.stdout.write(self.style.SUCCESS("Every foreign key is sound."))
