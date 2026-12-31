from django.db import migrations, models


CACHE_TABLE = 'django_cache'


def create_cache_table(apps, schema_editor):
    """Use createcachetable-equivalent SQL on SQLite and PostgreSQL."""
    connection = schema_editor.connection
    if CACHE_TABLE in connection.introspection.table_names():
        return

    # These are fields only, not a registered temporary model (which would
    # confuse a later makemigrations autodetector run).
    fields = (
        models.CharField(name='cache_key', max_length=255, primary_key=True),
        models.TextField(name='value'),
        models.DateTimeField(name='expires', db_index=True),
    )
    quote = connection.ops.quote_name
    columns = []
    indexes = []
    for field in fields:
        column = [
            quote(field.name),
            field.db_type(connection=connection),
            'NOT NULL',
        ]
        if field.primary_key:
            column.append('PRIMARY KEY')
        columns.append(' '.join(column))
        if field.db_index:
            indexes.append(
                f'CREATE INDEX {quote(f"{CACHE_TABLE}_{field.name}")} '
                f'ON {quote(CACHE_TABLE)} ({quote(field.name)});'
            )

    column_sql = ',\n    '.join(columns)
    schema_editor.execute(
        f'CREATE TABLE {quote(CACHE_TABLE)} (\n    {column_sql}\n);'
    )
    for statement in indexes:
        schema_editor.execute(statement)


def drop_cache_table(apps, schema_editor):
    connection = schema_editor.connection
    if CACHE_TABLE in connection.introspection.table_names():
        schema_editor.execute(
            f'DROP TABLE {connection.ops.quote_name(CACHE_TABLE)};'
        )


class Migration(migrations.Migration):
    dependencies = [
        ('news', '0027_storybrief_storybrieflink'),
    ]

    operations = [
        migrations.AddField(
            model_name='analyticsevent',
            name='js_confirmed',
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.RunPython(create_cache_table, drop_cache_table),
    ]
