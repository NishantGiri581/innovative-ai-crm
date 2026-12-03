"""Stop offering the showroom/coaching/agency presets.

Legacy pipelines and their business records are retained here. The following migration archives
them without deleting their history.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("leads", "0005_alter_activity_kind"),
        ("sales", "0001_initial"),
        ("travel", "0003_travelbooking"),
        ("imports", "0002_importbatch_import_file_confirmed_once"),
    ]

    operations = [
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
