from importlib import import_module

import pytest
from django.apps import apps
from django.db import connection

from apps.leads.models import Activity, Pipeline, Stage
from conftest import make_customer, make_lead


@pytest.mark.django_db
def test_legacy_pipeline_migration_archives_without_deleting_history(org, travel_pipeline):
    existing_default = Pipeline.objects.filter(is_default=True).first()
    if existing_default is not None:
        existing_default.is_default = False
        existing_default.save(update_fields=["is_default"])
    pipeline = Pipeline.objects.create(
        name="Legacy showroom pipeline",
        preset="showroom",
        is_active=True,
        is_default=True,
    )
    stage = Stage.objects.create(pipeline=pipeline, key="new", name="New", kind="open", position=10)
    customer = make_customer(
        "Historical Customer",
        "+919900000001",
        org["branch_a"],
        org["sales_a"],
    )
    lead = make_lead(customer, pipeline, stage_key=stage.key, requirement="Historical enquiry")
    activity = Activity.objects.create(lead=lead, kind=Activity.Kind.NOTE, body="Keep this history.")
    migration = import_module("apps.leads.migrations.0007_archive_legacy_pipelines")

    migration.archive_legacy_pipelines(apps, connection)

    pipeline.refresh_from_db()
    assert pipeline.preset == Pipeline.Preset.CUSTOM
    assert pipeline.is_active is False
    assert pipeline.is_default is False
    assert pipeline.legacy_preset == "showroom"
    assert pipeline.legacy_is_active is True
    assert pipeline.legacy_is_default is True
    if existing_default is not None:
        existing_default.refresh_from_db()
        assert existing_default.is_default is True
    assert Pipeline.objects.filter(pk=pipeline.pk).exists()
    assert lead.__class__.objects.filter(pk=lead.pk, pipeline=pipeline).exists()
    assert Activity.objects.filter(pk=activity.pk, lead=lead).exists()

    migration.restore_legacy_pipelines(apps, connection)

    pipeline.refresh_from_db()
    assert pipeline.preset == "showroom"
    assert pipeline.is_active is True
    assert pipeline.is_default is True
    assert pipeline.legacy_preset == ""
    assert pipeline.legacy_is_active is None
    assert pipeline.legacy_is_default is None
    if existing_default is not None:
        existing_default.refresh_from_db()
        assert existing_default.is_default is False
