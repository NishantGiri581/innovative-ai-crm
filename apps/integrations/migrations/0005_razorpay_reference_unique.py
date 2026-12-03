from django.db import migrations, models
from django.db.models import Count


def verify_no_duplicate_razorpay_references(apps, schema_editor):
    OutboundTask = apps.get_model("integrations", "OutboundTask")
    db_alias = schema_editor.connection.alias
    duplicate = (
        OutboundTask.objects.using(db_alias)
        .exclude(provider_reference="")
        .filter(provider="razorpay")
        .values("provider_reference")
        .annotate(count=Count("id"))
        .filter(count__gt=1)
        .order_by("provider_reference")
        .first()
    )
    if duplicate is not None:
        raise RuntimeError(
            "Cannot add the Razorpay provider-reference uniqueness constraint because duplicate "
            "references exist. Resolve them manually before retrying the migration."
        )


class Migration(migrations.Migration):

    dependencies = [
        ("integrations", "0004_outboundtask_result"),
    ]

    operations = [
        migrations.RunPython(verify_no_duplicate_razorpay_references, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="outboundtask",
            constraint=models.UniqueConstraint(
                condition=~models.Q(("provider_reference", "")) & models.Q(("provider", "razorpay")),
                fields=("provider_reference",),
                name="razorpay_provider_reference_unique",
            ),
        ),
    ]
