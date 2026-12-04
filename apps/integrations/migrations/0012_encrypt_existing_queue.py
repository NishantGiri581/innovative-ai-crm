import json

from django.db import migrations

from apps.integrations.queue_crypto import seal, unseal


def _converted(cursor, table, columns, *, decrypt):
    columns_sql = ", ".join(f"{column}::text" for column in columns)
    last_id = 0
    while True:
        cursor.execute(
            f"SELECT id, {columns_sql} FROM {table} WHERE id > %s ORDER BY id LIMIT 500",
            [last_id],
        )
        rows = cursor.fetchall()
        if not rows:
            return
        for row in rows:
            item_id, *values = row
            updated = []
            for value, domain in zip(values, columns.values(), strict=True):
                decoded = json.loads(value)
                result = unseal(decoded, domain) if decrypt else seal(decoded, domain)
                updated.append(json.dumps(result))
            assignments = ", ".join(f"{column} = %s::jsonb" for column in columns)
            cursor.execute(f"UPDATE {table} SET {assignments} WHERE id = %s", [*updated, item_id])
        last_id = rows[-1][0]


def _convert(schema_editor, *, decrypt):
    with schema_editor.connection.cursor() as cursor:
        if not decrypt:
            cursor.execute(
                """
                UPDATE integrations_inboundevent
                SET payment_reference = LEFT(COALESCE(payload->>'payment_id', ''), 120)
                WHERE provider = 'razorpay'
                """
            )
        _converted(cursor, "integrations_inboundevent", {"payload": "inbox-body"}, decrypt=decrypt)
        _converted(
            cursor,
            "integrations_outboundtask",
            {"payload": "outbox-body", "result": "outbox-result"},
            decrypt=decrypt,
        )


def forward(apps, schema_editor):
    _convert(schema_editor, decrypt=False)


def backward(apps, schema_editor):
    _convert(schema_editor, decrypt=True)


class Migration(migrations.Migration):
    dependencies = [("integrations", "0011_queue_security")]
    operations = [migrations.RunPython(forward, backward)]
