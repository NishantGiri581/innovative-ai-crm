"""Drop the showroom/coaching/agency verticals; this CRM is now Tour & Travel only."""

from django.db import migrations, models


def forwards(apps, schema_editor):
    Business = apps.get_model("organizations", "Business")
    Business.objects.exclude(vertical="travel").update(vertical="travel")


class Migration(migrations.Migration):

    dependencies = [
        ("organizations", "0002_alter_business_vertical"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="business",
            name="vertical",
            field=models.CharField(
                choices=[("travel", "Tour & travel")],
                default="travel",
                max_length=20,
            ),
        ),
    ]
