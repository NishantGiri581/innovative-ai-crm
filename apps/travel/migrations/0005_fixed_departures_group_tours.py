import django.db.models.deletion
from django.db import migrations, models
from django.db.models import F, Q
from django.db.models.functions import Upper


class Migration(migrations.Migration):

    dependencies = [
        ("travel", "0004_destination_package_catalog"),
    ]

    operations = [
        migrations.CreateModel(
            name="FixedDeparture",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30)),
                ("departure_date", models.DateField()),
                ("return_date", models.DateField()),
                ("total_seats", models.PositiveSmallIntegerField()),
                ("booked_seats", models.PositiveSmallIntegerField(default=0)),
                ("selling_price", models.DecimalField(decimal_places=2, max_digits=12)),
                ("currency", models.CharField(choices=[("INR", "INR ₹"), ("USD", "USD $"), ("EUR", "EUR €"), ("GBP", "GBP £"), ("AED", "AED"), ("SGD", "SGD"), ("THB", "THB")], default="INR", max_length=3)),
                ("status", models.CharField(choices=[("open", "Open"), ("closed", "Closed"), ("cancelled", "Cancelled")], default="open", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("package", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="fixed_departures", to="travel.travelpackage")),
            ],
            options={"ordering": ["departure_date", "code"]},
        ),
        migrations.AddConstraint(
            model_name="fixeddeparture",
            constraint=models.UniqueConstraint(Upper("code"), name="fixeddeparture_code_unique_ci"),
        ),
        migrations.AddConstraint(
            model_name="fixeddeparture",
            constraint=models.CheckConstraint(condition=Q(("return_date__gte", F("departure_date"))), name="fixeddeparture_dates_valid"),
        ),
        migrations.AddConstraint(
            model_name="fixeddeparture",
            constraint=models.CheckConstraint(condition=Q(("total_seats__gte", 1)), name="fixeddeparture_total_seats_gte_1"),
        ),
        migrations.AddConstraint(
            model_name="fixeddeparture",
            constraint=models.CheckConstraint(condition=Q(("booked_seats__lte", F("total_seats"))), name="fixeddeparture_booked_lte_total"),
        ),
        migrations.AddConstraint(
            model_name="fixeddeparture",
            constraint=models.CheckConstraint(condition=Q(("selling_price__gt", 0)), name="fixeddeparture_price_gt_0"),
        ),
        migrations.CreateModel(
            name="GroupTour",
            fields=[
                ("reference", models.CharField(max_length=40)),
                ("tour_leader", models.CharField(blank=True, max_length=120)),
                ("notes", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("planning", "Planning"), ("confirmed", "Confirmed"), ("completed", "Completed"), ("cancelled", "Cancelled")], default="planning", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("fixed_departure", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, related_name="group_tour", serialize=False, to="travel.fixeddeparture")),
            ],
            options={"ordering": ["fixed_departure__departure_date", "reference"]},
        ),
        migrations.AddConstraint(
            model_name="grouptour",
            constraint=models.UniqueConstraint(Upper("reference"), name="grouptour_reference_unique_ci"),
        ),
    ]
