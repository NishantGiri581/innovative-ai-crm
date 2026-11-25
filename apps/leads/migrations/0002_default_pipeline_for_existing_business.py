"""Give existing installations a default pipeline matching their business vertical."""

from django.db import migrations

# Frozen copy of apps/leads/presets.py as of this migration. Do not import the live module:
# later preset edits must not change what this historical migration creates.
PRESETS = {
    "showroom": {
        "name": "Showroom sales",
        "stages": [("new", "New Enquiry", "open"), ("demo", "Product Demo", "open"),
                   ("negotiation", "Negotiation", "open"), ("follow_up", "Follow-up", "open"),
                   ("won", "Sale Closed", "won"), ("lost", "Lost", "lost")],
    },
    "coaching": {
        "name": "Admissions",
        "stages": [("new", "New Enquiry", "open"), ("counselling", "Counselling Done", "open"),
                   ("demo_class", "Demo Class", "open"), ("follow_up", "Follow-up", "open"),
                   ("won", "Admission Confirmed", "won"), ("lost", "Lost", "lost")],
    },
    "agency": {
        "name": "Client projects",
        "stages": [("new", "New Enquiry", "open"), ("requirement", "Requirement Discussion", "open"),
                   ("proposal", "Proposal Sent", "open"), ("negotiation", "Negotiation", "open"),
                   ("won", "Deal Won", "won"), ("lost", "Lost", "lost")],
    },
    "travel": {
        "name": "Tour & Travel",
        "stages": [("new", "New Enquiry", "open"), ("requirements", "Requirements Collected", "open"),
                   ("quote_shared", "Quote Shared", "open"), ("follow_up", "Follow-up", "open"),
                   ("booking_confirmed", "Booking Confirmed", "won"), ("trip_completed", "Trip Completed", "won"),
                   ("lost", "Lost", "lost")],
    },
}


def forwards(apps, schema_editor):
    Business = apps.get_model("organizations", "Business")
    Pipeline = apps.get_model("leads", "Pipeline")
    Stage = apps.get_model("leads", "Stage")
    business = Business.objects.filter(pk=1).first()
    if business is None or Pipeline.objects.exists():
        return
    preset = business.vertical if business.vertical in PRESETS else "showroom"
    data = PRESETS[preset]
    pipeline = Pipeline.objects.create(name=data["name"], preset=preset, is_default=True, is_active=True)
    Stage.objects.bulk_create(
        Stage(pipeline=pipeline, key=key, name=name, kind=kind, position=(i + 1) * 10)
        for i, (key, name, kind) in enumerate(data["stages"])
    )


class Migration(migrations.Migration):
    dependencies = [
        ("leads", "0001_initial"),
        ("organizations", "0002_alter_business_vertical"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
