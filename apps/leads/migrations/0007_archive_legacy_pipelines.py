from django.db import migrations, models

LEGACY_PRESETS = ("showroom", "coaching", "agency")


def archive_legacy_pipelines(apps, schema_editor):
    Pipeline = apps.get_model("leads", "Pipeline")
    db_alias = getattr(schema_editor, "alias", None) or getattr(schema_editor.connection, "alias", "default")
    pipelines = list(Pipeline.objects.using(db_alias).filter(preset__in=LEGACY_PRESETS))
    archived_default = any(pipeline.is_default for pipeline in pipelines)
    for pipeline in pipelines:
        pipeline.legacy_preset = pipeline.preset
        pipeline.legacy_is_active = pipeline.is_active
        pipeline.legacy_is_default = pipeline.is_default
        pipeline.preset = "custom"
        pipeline.is_active = False
        pipeline.is_default = False
    Pipeline.objects.using(db_alias).bulk_update(
        pipelines, ["legacy_preset", "legacy_is_active", "legacy_is_default", "preset", "is_active", "is_default"]
    )
    if archived_default:
        candidates = Pipeline.objects.using(db_alias).filter(is_active=True).exclude(
            pk__in=[pipeline.pk for pipeline in pipelines]
        )
        fallback = candidates.filter(preset="travel").first() or candidates.order_by("name", "pk").first()
        if fallback is not None:
            fallback.is_default = True
            fallback.save(using=db_alias, update_fields=["is_default"])


def restore_legacy_pipelines(apps, schema_editor):
    Pipeline = apps.get_model("leads", "Pipeline")
    db_alias = getattr(schema_editor, "alias", None) or getattr(schema_editor.connection, "alias", "default")
    pipelines = list(Pipeline.objects.using(db_alias).filter(legacy_preset__in=LEGACY_PRESETS))
    restore_default_ids = [pipeline.pk for pipeline in pipelines if pipeline.legacy_is_default]
    if restore_default_ids:
        (
            Pipeline.objects.using(db_alias)
            .filter(is_default=True)
            .exclude(pk__in=restore_default_ids)
            .update(is_default=False)
        )
    for pipeline in pipelines:
        pipeline.preset = pipeline.legacy_preset
        pipeline.is_active = pipeline.legacy_is_active
        pipeline.is_default = pipeline.legacy_is_default
        pipeline.legacy_preset = ""
        pipeline.legacy_is_active = None
        pipeline.legacy_is_default = None
    Pipeline.objects.using(db_alias).bulk_update(
        pipelines, ["legacy_preset", "legacy_is_active", "legacy_is_default", "preset", "is_active", "is_default"]
    )


class Migration(migrations.Migration):
    dependencies = [
        ("leads", "0006_travel_only_presets"),
    ]

    operations = [
        migrations.AddField(
            model_name="pipeline",
            name="legacy_preset",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="pipeline",
            name="legacy_is_active",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="pipeline",
            name="legacy_is_default",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.RunPython(archive_legacy_pipelines, restore_legacy_pipelines),
    ]
