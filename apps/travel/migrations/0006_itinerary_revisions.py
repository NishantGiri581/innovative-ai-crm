import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("travel", "0005_fixed_departures_group_tours"),
    ]

    operations = [
        migrations.CreateModel(
            name="ItineraryRevision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField()),
                ("title", models.CharField(max_length=160)),
                ("notes", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("draft", "Draft"), ("shared", "Shared with customer"), ("final", "Final")], default="draft", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("shared_at", models.DateTimeField(null=True, blank=True)),
                ("finalized_at", models.DateTimeField(null=True, blank=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("lead", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="itinerary_revisions", to="leads.lead")),
            ],
            options={"ordering": ["lead", "-version"]},
        ),
        migrations.AddConstraint(
            model_name="itineraryrevision",
            constraint=models.UniqueConstraint(fields=("lead", "version"), name="itinerary_revision_unique"),
        ),
        migrations.AddConstraint(
            model_name="itineraryrevision",
            constraint=models.CheckConstraint(condition=models.Q(("version__gte", 1)), name="itinerary_version_gte_1"),
        ),
        migrations.CreateModel(
            name="ItineraryDay",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("day_number", models.PositiveSmallIntegerField()),
                ("date", models.DateField(blank=True, null=True)),
                ("title", models.CharField(max_length=160)),
                ("destination", models.CharField(blank=True, max_length=120)),
                ("activities", models.TextField(blank=True)),
                ("hotel", models.CharField(blank=True, max_length=160)),
                ("meals", models.CharField(blank=True, max_length=200)),
                ("transfer", models.CharField(blank=True, max_length=200)),
                ("notes", models.TextField(blank=True)),
                ("position", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("revision", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="days", to="travel.itineraryrevision")),
            ],
            options={"ordering": ["position", "day_number", "pk"]},
        ),
        migrations.AddConstraint(
            model_name="itineraryday",
            constraint=models.UniqueConstraint(fields=("revision", "day_number"), name="itinerary_day_unique"),
        ),
        migrations.AddConstraint(
            model_name="itineraryday",
            constraint=models.CheckConstraint(condition=models.Q(("day_number__gte", 1)), name="itinerary_day_gte_1"),
        ),
    ]
