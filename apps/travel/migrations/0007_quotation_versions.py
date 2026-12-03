import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def install_quotation_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(
        """
        CREATE FUNCTION travel_guard_quotation_update() RETURNS trigger AS $$
        BEGIN
            IF ROW(NEW.lead_id, NEW.version, NEW.created_by_id, NEW.created_at)
               IS DISTINCT FROM
               ROW(OLD.lead_id, OLD.version, OLD.created_by_id, OLD.created_at) THEN
                RAISE EXCEPTION 'Quotation identity is immutable';
            END IF;

            IF OLD.status IN ('accepted', 'rejected', 'expired') THEN
                RAISE EXCEPTION 'Terminal quotations are immutable';
            END IF;

            IF OLD.status = 'draft' THEN
                IF NEW.status NOT IN ('draft', 'shared', 'expired') THEN
                    RAISE EXCEPTION 'Invalid quotation status transition';
                END IF;
                IF NEW.status IN ('shared', 'expired') AND ROW(
                    NEW.currency, NEW.valid_until, NEW.subtotal, NEW.discount, NEW.tax,
                    NEW.grand_total, NEW.inclusions, NEW.exclusions, NEW.terms
                ) IS DISTINCT FROM ROW(
                    OLD.currency, OLD.valid_until, OLD.subtotal, OLD.discount, OLD.tax,
                    OLD.grand_total, OLD.inclusions, OLD.exclusions, OLD.terms
                ) THEN
                    RAISE EXCEPTION 'Shared quotation snapshot is immutable';
                END IF;
            ELSIF OLD.status = 'shared' THEN
                IF ROW(
                    NEW.currency, NEW.valid_until, NEW.subtotal, NEW.discount, NEW.tax,
                    NEW.grand_total, NEW.inclusions, NEW.exclusions, NEW.terms
                ) IS DISTINCT FROM ROW(
                    OLD.currency, OLD.valid_until, OLD.subtotal, OLD.discount, OLD.tax,
                    OLD.grand_total, OLD.inclusions, OLD.exclusions, OLD.terms
                ) THEN
                    RAISE EXCEPTION 'Shared quotation snapshot is immutable';
                END IF;
                IF NEW.status NOT IN ('shared', 'accepted', 'rejected', 'expired') THEN
                    RAISE EXCEPTION 'Invalid quotation status transition';
                END IF;
                IF NEW.status = 'shared' AND ROW(
                    NEW.approved_by_name, NEW.approved_at, NEW.rejection_reason
                ) IS DISTINCT FROM ROW(
                    OLD.approved_by_name, OLD.approved_at, OLD.rejection_reason
                ) THEN
                    RAISE EXCEPTION 'Shared quotation approval metadata is immutable';
                END IF;
                IF NEW.status = 'accepted' AND (
                    NEW.approved_by_name !~ '[^[:space:]]' OR NEW.approved_at IS NULL
                ) THEN
                    RAISE EXCEPTION 'Accepted quotation requires customer approval';
                END IF;
                IF NEW.status = 'rejected' AND NEW.rejection_reason !~ '[^[:space:]]' THEN
                    RAISE EXCEPTION 'Rejected quotation requires a reason';
                END IF;
            ELSE
                RAISE EXCEPTION 'Invalid quotation status';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    schema_editor.execute(
        """
        CREATE TRIGGER travel_quotation_update_guard
        BEFORE UPDATE ON travel_quotation
        FOR EACH ROW EXECUTE FUNCTION travel_guard_quotation_update()
        """
    )
    schema_editor.execute(
        """
        CREATE FUNCTION travel_reject_quotation_delete() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'Quotation versions cannot be deleted';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    schema_editor.execute(
        """
        CREATE TRIGGER travel_quotation_delete_guard
        BEFORE DELETE ON travel_quotation
        FOR EACH ROW EXECUTE FUNCTION travel_reject_quotation_delete()
        """
    )


def uninstall_quotation_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("DROP TRIGGER IF EXISTS travel_quotation_delete_guard ON travel_quotation")
    schema_editor.execute("DROP TRIGGER IF EXISTS travel_quotation_update_guard ON travel_quotation")
    schema_editor.execute("DROP FUNCTION IF EXISTS travel_reject_quotation_delete()")
    schema_editor.execute("DROP FUNCTION IF EXISTS travel_guard_quotation_update()")


class Migration(migrations.Migration):

    dependencies = [
        ("travel", "0006_itinerary_revisions"),
    ]

    operations = [
        migrations.CreateModel(
            name="Quotation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField()),
                ("currency", models.CharField(choices=[("INR", "INR ₹"), ("USD", "USD $"), ("EUR", "EUR €"), ("GBP", "GBP £"), ("AED", "AED"), ("SGD", "SGD"), ("THB", "THB")], default="INR", max_length=3)),
                ("valid_until", models.DateField()),
                ("subtotal", models.DecimalField(decimal_places=2, max_digits=12)),
                ("discount", models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ("tax", models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ("grand_total", models.DecimalField(decimal_places=2, max_digits=12)),
                ("inclusions", models.TextField(blank=True)),
                ("exclusions", models.TextField(blank=True)),
                ("terms", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("draft", "Draft"), ("shared", "Shared with customer"), ("accepted", "Accepted"), ("rejected", "Rejected"), ("expired", "Expired")], default="draft", max_length=10)),
                ("approved_by_name", models.CharField(blank=True, max_length=160)),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("rejection_reason", models.CharField(blank=True, max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("lead", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="quotations", to="leads.lead")),
            ],
            options={"ordering": ["lead", "-version"]},
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.UniqueConstraint(fields=("lead", "version"), name="quotation_lead_version_unique"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(condition=models.Q(("version__gte", 1)), name="quotation_version_gte_1"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(condition=models.Q(("subtotal__gte", 0)), name="quotation_subtotal_gte_0"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(condition=models.Q(("discount__gte", 0)), name="quotation_discount_gte_0"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(condition=models.Q(("tax__gte", 0)), name="quotation_tax_gte_0"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(condition=models.Q(("grand_total__gte", 0)), name="quotation_grand_total_gte_0"),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(
                condition=models.Q(("discount__lte", models.F("subtotal"))),
                name="quotation_discount_lte_subtotal",
            ),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    grand_total=models.F("subtotal") - models.F("discount") + models.F("tax")
                ),
                name="quotation_grand_total_formula",
            ),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(
                condition=models.Q(status__in=["draft", "shared", "accepted", "rejected", "expired"]),
                name="quotation_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="quotation",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        status="accepted",
                        approved_by_name__regex=r"\S",
                        approved_at__isnull=False,
                        rejection_reason="",
                    )
                    | models.Q(
                        status="rejected",
                        approved_by_name="",
                        approved_at__isnull=True,
                        rejection_reason__regex=r"\S",
                    )
                    | models.Q(
                        status__in=["draft", "shared", "expired"],
                        approved_by_name="",
                        approved_at__isnull=True,
                        rejection_reason="",
                    )
                ),
                name="quotation_status_metadata_valid",
            ),
        ),
        migrations.RunPython(install_quotation_guard, uninstall_quotation_guard),
    ]
