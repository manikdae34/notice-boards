"""Point the app's foreign keys at the app's own user table.

A database made before the app had its own user model keeps its foreign
keys naming Django's old ``auth_user`` table. The rows are all there and
correct, but any insert that points at a person is then refused with
"FOREIGN KEY constraint failed" — so signing up is impossible.

SQLite keeps the constraint with the table itself, so the stored definition
has to be rewritten. On every other database the constraint follows the
model, so there is nothing to do.

This is here, rather than in the migration, so that the migration and the
``check_user_foreign_keys`` command do the same thing in the same way.
"""

from django.db import connection

OLD_USER_TABLE = "auth_user"


def stale_tables(app_tables, old_table=OLD_USER_TABLE):
    """The app's own tables whose foreign key still names the old table."""
    if connection.vendor != "sqlite":
        # On every other database the constraint is kept with the table
        # itself, so it cannot name a table that is not there.
        return []
    with connection.cursor() as cursor:
        # The pattern is written into the statement rather than passed as a
        # parameter: it contains a percent sign, which Django's query log
        # would try to fill in.
        cursor.execute(
            "SELECT name FROM sqlite_master "
            f"WHERE type='table' AND sql LIKE '%REFERENCES \"{old_table}\"%'")
        return [name for (name,) in cursor.fetchall() if name in app_tables]


def repair(stale, user_table, old_table=OLD_USER_TABLE):
    """Change the stored definition of the constraint, keeping every row."""
    # The raw connection is used rather than Django's cursor: the statement
    # writes to sqlite_master itself, which Django's query wrapper does not
    # know how to log.
    raw = connection.connection
    raw.execute("PRAGMA writable_schema=ON")
    try:
        cursor = raw.cursor()
        placeholders = ", ".join(["?"] * len(stale))
        cursor.execute(
            f"SELECT name, sql FROM sqlite_master "
            f"WHERE type='table' AND name IN ({placeholders})", stale)
        for name, sql in cursor.fetchall():
            cursor.execute(
                "UPDATE sqlite_master SET sql=? WHERE type='table' AND name=?",
                (sql.replace(f'REFERENCES "{old_table}"', f'REFERENCES "{user_table}"'), name))
    finally:
        raw.execute("PRAGMA writable_schema=OFF")
    raw.execute("VACUUM")


def broken_rows():
    """Rows that break a foreign key, if there are any."""
    if connection.vendor != "sqlite":
        return []
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA foreign_key_check")
        return cursor.fetchall()
