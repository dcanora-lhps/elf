from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class AddIndexConcurrentlyOnPostgres(AddIndexConcurrently):
    """CREATE INDEX CONCURRENTLY on Postgres, a plain AddIndex elsewhere.

    SyncSession holds millions of rows, and a plain CREATE INDEX blocks writes
    to the table for the whole build, so every preflight would stall until it
    finished. CONCURRENTLY builds without that lock. SQLite (local dev) has no
    such option and its tables are small, so it gets the ordinary operation.
    """

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)
        else:
            migrations.AddIndex.database_forwards(
                self, app_label, schema_editor, from_state, to_state
            )

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)
        else:
            migrations.AddIndex.database_backwards(
                self, app_label, schema_editor, from_state, to_state
            )


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run inside a transaction.
    atomic = False

    dependencies = [
        ("app", "0021_sixth_grade_audience"),
    ]

    operations = [
        AddIndexConcurrentlyOnPostgres(
            model_name="syncsession",
            index=models.Index(
                fields=["machine_id", "-started_at"],
                name="syncsession_machine_recent_idx",
            ),
        ),
    ]
