import django.db.models.deletion
from django.db import migrations, models
from django.db.models import F, Q
from django.db.models.functions import Upper


class Migration(migrations.Migration):

    dependencies = [
        ("travel", "0003_travelbooking"),
    ]

    operations = [
        migrations.CreateModel(
            name="Destination",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("country", models.CharField(max_length=80)),
                ("state", models.CharField(max_length=80, blank=True)),
                ("code", models.CharField(max_length=20)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["country", "state", "name"]},
        ),
        migrations.AddConstraint(
            model_name="destination",
            constraint=models.UniqueConstraint(Upper("code"), name="destination_code_unique_ci"),
        ),
        migrations.CreateModel(
            name="TravelPackage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30)),
                ("name", models.CharField(max_length=160)),
                ("duration_nights", models.PositiveSmallIntegerField()),
                ("duration_days", models.PositiveSmallIntegerField()),
                ("selling_price", models.DecimalField(decimal_places=2, max_digits=12)),
                ("currency", models.CharField(choices=[("INR", "INR ₹"), ("USD", "USD $"), ("EUR", "EUR €"), ("GBP", "GBP £"), ("AED", "AED"), ("SGD", "SGD"), ("THB", "THB")], default="INR", max_length=3)),
                ("inclusions", models.TextField(blank=True)),
                ("exclusions", models.TextField(blank=True)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("destination", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="packages", to="travel.destination")),
            ],
            options={"ordering": ["name", "code"]},
        ),
        migrations.AddConstraint(
            model_name="travelpackage",
            constraint=models.UniqueConstraint(Upper("code"), name="travelpackage_code_unique_ci"),
        ),
        migrations.AddConstraint(
            model_name="travelpackage",
            constraint=models.CheckConstraint(condition=Q(("duration_nights__gte", 0)), name="travelpackage_nights_gte_0"),
        ),
        migrations.AddConstraint(
            model_name="travelpackage",
            constraint=models.CheckConstraint(condition=Q(("duration_days__gte", 1)), name="travelpackage_days_gte_1"),
        ),
        migrations.AddConstraint(
            model_name="travelpackage",
            constraint=models.CheckConstraint(condition=Q(("duration_nights__lte", F("duration_days"))), name="travelpackage_nights_lte_days"),
        ),
        migrations.AddConstraint(
            model_name="travelpackage",
            constraint=models.CheckConstraint(condition=Q(("selling_price__gt", 0)), name="travelpackage_price_gt_0"),
        ),
        migrations.AddField(
            model_name="travelenquiry",
            name="package",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="enquiries", to="travel.travelpackage"),
        ),
    ]
