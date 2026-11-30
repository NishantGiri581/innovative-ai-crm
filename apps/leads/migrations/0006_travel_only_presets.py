"""Drop the showroom/coaching/agency pipeline presets; this CRM is now Tour & Travel only.

Permanently removes any pipeline (and its leads, stages, deals, payments, follow-ups and
import batches) created under one of those three presets, then shrinks ``Pipeline.Preset``
to just travel/custom.
"""

from django.db import migrations, models

OLD_PRESETS = ["showroom", "coaching", "agency"]


def forwards(apps, schema_editor):
    Pipeline = apps.get_model("leads", "Pipeline")
    Stage = apps.get_model("leads", "Stage")
    Lead = apps.get_model("leads", "Lead")
    Deal = apps.get_model("sales", "Deal")
    Payment = apps.get_model("sales", "Payment")
    TravelBooking = apps.get_model("travel", "TravelBooking")
    ImportBatch = apps.get_model("imports", "ImportBatch")

    pipelines = Pipeline.objects.filter(preset__in=OLD_PRESETS)
    if not pipelines.exists():
        return
    leads = Lead.objects.filter(pipeline__in=pipelines)

    Payment.objects.filter(deal__lead__in=leads).delete()
    TravelBooking.objects.filter(deal__lead__in=leads).delete()
    Deal.objects.filter(lead__in=leads).delete()
    ImportBatch.objects.filter(pipeline__in=pipelines).delete()
    leads.delete()  # cascades follow-ups, activities and travel enquiries
    Stage.objects.filter(pipeline__in=pipelines).delete()
    pipelines.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("leads", "0005_alter_activity_kind"),
        ("sales", "0001_initial"),
        ("travel", "0003_travelbooking"),
        ("imports", "0002_importbatch_import_file_confirmed_once"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="pipeline",
            name="preset",
            field=models.CharField(
                choices=[("travel", "Tour & travel"), ("custom", "Custom")],
                default="custom",
                max_length=20,
            ),
        ),
    ]
