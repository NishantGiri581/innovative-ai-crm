import datetime as dt
import threading

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.imports import services
from apps.imports.models import ImportBatch
from apps.leads.models import Lead
from apps.travel.models import TravelEnquiry
from conftest import make_customer

FUTURE = (timezone.localdate() + dt.timedelta(days=20)).isoformat()
HEADER = (
    "name,phone,branch,assigned_to,source,looking_for,next_followup,"
    "destination,travel_start,travel_end,travellers,budget"
)


def _file(text, name="enquiries.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def _upload(client, pipeline, text, name="enquiries.csv"):
    return client.post(reverse("imports:upload"), {"pipeline": pipeline.pk, "file": _file(text, name)})


def _rows(*lines):
    return "\n".join([HEADER, *lines]) + "\n"


@pytest.fixture
def setup(org, showroom, travel_pipeline):
    existing = make_customer("Priya Mehta", "+919811111111", org["branch_a"], org["sales_a"])
    other = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    return {**org, "existing": existing, "other": other, "showroom": showroom, "travel": travel_pipeline}


@pytest.mark.django_db
def test_preview_validates_rows_and_flags_duplicates(client, setup):
    client.force_login(setup["manager_a"])
    text = _rows(
        f"Rahul Verma,98765 01234,andheri,salesa,WhatsApp,Goa trip,{FUTURE},Goa,{FUTURE},{FUTURE},4,50000",
        ",98765 00000,andheri,,,,,,,,,",  # missing name
        "Bad Phone,12345,andheri,,,,,,,,,",  # invalid phone
        "Priya M,9811111111,andheri,,phone,Kerala,,Kerala,,,2,",  # existing in-scope customer → attach
        "Vikram,9822222222,andheri,,,,,Dubai,,,2,",  # other branch's customer → error
        "Rahul again,+91 98765 01234,andheri,,,,,Goa,,,4,",  # same phone as row 2 → flag
        "Wrong Staff,9800000001,andheri,salesb,,,,Goa,,,1,",  # staff of other branch
        "Past FU,9800000002,andheri,,,,2020-01-01,Goa,,,1,",  # follow-up in past
        f"Bad Dates,9800000003,andheri,,,,,Goa,{FUTURE},2020-01-01,1,",  # end before start (and past)
    )
    r = _upload(client, setup["travel"], text)
    batch = ImportBatch.objects.get()
    assert r.status_code == 302 and r.url == reverse("imports:preview", args=[batch.pk])
    rows = {row["line"]: row for row in batch.rows}
    assert rows[2]["errors"] == [] and rows[2]["travel"]["destination"] == "Goa"
    assert any("name is required" in e for e in rows[3]["errors"])
    assert any(e.startswith("phone:") for e in rows[4]["errors"])
    assert rows[5]["existing_customer"] == setup["existing"].pk and rows[5]["flags"]
    assert any("outside your branches" in e for e in rows[6]["errors"])
    assert any("same phone as row 2" in f for f in rows[7]["flags"])
    assert any("not a staff username you can assign" in e for e in rows[8]["errors"])  # other branch's staff
    assert any("in the past" in e for e in rows[9]["errors"])
    assert rows[10]["errors"]
    assert batch.valid_rows == 3 and batch.total_rows == 9
    assert not Lead.objects.exists()  # preview saves nothing
    html = client.get(r.url).content.decode()
    assert "Vikram" in html  # the uploader's own data is shown back to them
    assert "outside your branches" in html


@pytest.mark.django_db
def test_confirm_imports_and_retry_creates_no_duplicates(client, setup):
    client.force_login(setup["manager_a"])
    text = _rows(
        f"Rahul Verma,98765 01234,andheri,salesa,WhatsApp,Goa trip,{FUTURE},Goa,{FUTURE},{FUTURE},4,50000",
        "Priya M,9811111111,andheri,,phone,Kerala,,Kerala,,,2,",
        "Rahul again,+91 98765 01234,andheri,,,,,Goa,,,4,",
        "Bad Phone,12345,andheri,,,,,,,,,",
    )
    _upload(client, setup["travel"], text)
    batch = ImportBatch.objects.get()
    client.post(reverse("imports:confirm", args=[batch.pk]))
    client.post(reverse("imports:confirm", args=[batch.pk]))  # retry
    batch.refresh_from_db()
    assert batch.status == "confirmed" and batch.rows == []
    assert batch.result["enquiries_created"] == 3 and batch.result["customers_created"] == 1
    assert batch.result["attached_to_existing"] == 2 and batch.result["skipped"] == 1
    assert Lead.objects.count() == 3 and Customer.objects.filter(phone="+919876501234").count() == 1
    rahul = Lead.objects.get(requirement="Goa trip")
    assert rahul.assigned_to == setup["sales_a"] and rahul.source == "whatsapp" and rahul.pipeline.is_travel
    assert TravelEnquiry.objects.get(pk=rahul.pk).travellers == 4
    assert FollowUp.objects.filter(lead=rahul, status="pending").exists()
    assert Lead.objects.filter(customer=setup["existing"]).count() == 1
    assert AuditEvent.objects.filter(action="import.confirmed").count() == 1
    # Uploading the very same file again is blocked at confirm.
    _upload(client, setup["travel"], text)
    second = ImportBatch.objects.exclude(pk=batch.pk).get()
    r = client.post(reverse("imports:confirm", args=[second.pk]))
    assert Lead.objects.count() == 3
    assert any("already imported" in str(m) for m in r.wsgi_request._messages)


@pytest.mark.django_db(transaction=True)
def test_concurrent_confirm_imports_once(org, showroom):
    from apps.leads.services import enable_preset

    enable_preset("showroom", make_default=True)
    batch = services.create_batch(
        org["manager_a"], showroom, _file("name,phone,branch\nA One,9800000011,andheri\nB Two,9800000012,andheri\n")
    )
    barrier = threading.Barrier(2)
    results = []

    def run():
        close_old_connections()
        try:
            request = RequestFactory().post("/")
            request.user = org["manager_a"]
            request.META["REMOTE_ADDR"] = "127.0.0.1"
            barrier.wait()
            results.append(services.confirm_batch(request, batch.pk)[1])
        except Exception as exc:  # noqa: BLE001
            results.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results, key=str) == [False, True], results
    assert Lead.objects.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    "content,name,message",
    [
        ("phone\n9800000001\n", "x.csv", "Missing required column"),
        ("name,phone\n", "x.csv", "no data rows"),
        ("", "x.csv", "empty"),
        ("name,phone\nA,9800000001\n", "x.txt", "Upload a .csv"),
    ],
)
def test_bad_files_rejected(client, setup, content, name, message):
    client.force_login(setup["manager_a"])
    r = _upload(client, setup["showroom"], content, name)
    assert r.status_code == 200 and message in r.content.decode()
    assert not ImportBatch.objects.exists()


@pytest.mark.django_db
def test_non_utf8_file_rejected(client, setup):
    client.force_login(setup["manager_a"])
    f = SimpleUploadedFile("x.csv", "name,phone\nJosé,9800000001\n".encode("latin-1"), content_type="text/csv")
    r = client.post(reverse("imports:upload"), {"pipeline": setup["showroom"].pk, "file": f})
    assert "UTF-8" in r.content.decode()


@pytest.mark.django_db
def test_too_many_rows_rejected(client, setup, settings):
    from apps.imports import parsing

    client.force_login(setup["manager_a"])
    body = "name,phone,branch\n" + "".join(f"P{i},98{i:08d},andheri\n" for i in range(parsing.MAX_ROWS + 1))
    r = _upload(client, setup["showroom"], body)
    assert "More than" in r.content.decode()


@pytest.mark.django_db
def test_import_permissions(client, setup):
    client.force_login(setup["sales_a"])
    assert client.get(reverse("imports:upload")).status_code == 403
    client.force_login(setup["manager_a"])
    _upload(client, setup["showroom"], "name,phone,branch\nA,9800000001,andheri\n")
    batch = ImportBatch.objects.get()
    client.force_login(setup["manager_b"])  # not the uploader
    assert client.get(reverse("imports:preview", args=[batch.pk])).status_code == 404
    assert client.post(reverse("imports:confirm", args=[batch.pk])).status_code == 404
    assert not Lead.objects.exists()


@pytest.mark.django_db
def test_branch_code_outside_scope_is_an_error(client, setup):
    client.force_login(setup["manager_a"])
    _upload(client, setup["showroom"], "name,phone,branch\nA,9800000001,borivali\n")
    assert ImportBatch.objects.get().rows[0]["errors"]


@pytest.mark.django_db
def test_template_download(client, setup):
    client.force_login(setup["owner"])
    r = client.get(reverse("imports:template"))
    assert r["Content-Type"].startswith("text/csv") and b"name,phone" in r.content


# ---------- phase 6 review fixes ----------


@pytest.mark.django_db
def test_long_fields_and_bad_email_are_row_errors(client, setup):
    client.force_login(setup["manager_a"])
    long_name = "A" * 151
    text = (
        "name,phone,branch,email,city,looking_for\n"
        f"{long_name},9800000001,andheri,,,\n"
        "Ok Name,9800000002,andheri,not-an-email,,\n"
        f"City Long,9800000003,andheri,,{'C' * 81},\n"
        f"Fine,9800000004,andheri,fine@example.com,Thane,{'x' * 250}\n"
    )
    _upload(client, setup["showroom"], text)
    rows = {r["line"]: r for r in ImportBatch.objects.get().rows}
    assert any("name: at most 150" in e for e in rows[2]["errors"])
    assert any("email:" in e for e in rows[3]["errors"])
    assert any("city: at most 80" in e for e in rows[4]["errors"])
    assert rows[5]["errors"] == [] and any("shortened" in f for f in rows[5]["flags"])
    batch = ImportBatch.objects.get()
    client.post(reverse("imports:confirm", args=[batch.pk]))  # no 500: bad rows skipped
    assert Lead.objects.count() == 1 and len(Lead.objects.get().requirement) == 200


@pytest.mark.django_db
@pytest.mark.parametrize(
    "header,message",
    [("name,phone,notes,notes", "more than once"), ("name,mobile,phone", "more than once")],
)
def test_duplicate_header_columns_rejected(client, setup, header, message):
    client.force_login(setup["manager_a"])
    r = _upload(client, setup["showroom"], f"{header}\nA,9800000001,x,y\n")
    assert message in r.content.decode() and not ImportBatch.objects.exists()


@pytest.mark.django_db
def test_blank_header_columns_do_not_shift_values(client, setup):
    client.force_login(setup["manager_a"])
    text = (
        "name,phone,,city,,notes,looking_for,branch\n"
        "Asha,9800000001,ignored,Pune,ignored2,Call evening,Pixel,andheri,EXTRA,MORE\n"
    )
    _upload(client, setup["showroom"], text)
    row = ImportBatch.objects.get().rows[0]
    assert (row["city"], row["notes"], row["looking_for"], row["branch"]) == (
        "Pune",
        "Call evening",
        "Pixel",
        "andheri",
    )


@pytest.mark.django_db
def test_discard_after_confirm_does_not_overwrite(client, setup):
    client.force_login(setup["manager_a"])
    _upload(client, setup["showroom"], "name,phone,branch\nA,9800000001,andheri\n")
    batch = ImportBatch.objects.get()
    client.post(reverse("imports:confirm", args=[batch.pk]))
    client.post(reverse("imports:discard", args=[batch.pk]))
    batch.refresh_from_db()
    assert batch.status == "confirmed"


@pytest.mark.django_db
def test_db_allows_one_confirmed_batch_per_file(setup):
    from django.db import IntegrityError

    ImportBatch.objects.create(
        uploaded_by=setup["owner"], pipeline=setup["showroom"], file_name="a", file_sha256="x", status="confirmed"
    )
    with pytest.raises(IntegrityError):
        ImportBatch.objects.create(
            uploaded_by=setup["owner"], pipeline=setup["showroom"], file_name="b", file_sha256="x", status="confirmed"
        )


@pytest.mark.django_db(transaction=True)
def test_two_batches_of_same_file_confirmed_concurrently_import_once(org, showroom):
    from apps.leads.services import enable_preset

    enable_preset("showroom", make_default=True)
    text = "name,phone,branch\nA One,9800000021,andheri\nB Two,9800000022,andheri\n"
    b1 = services.create_batch(org["manager_a"], showroom, _file(text))
    b2 = services.create_batch(org["manager_a"], showroom, _file(text))
    barrier = threading.Barrier(2)
    results = []

    def run(batch_id):
        close_old_connections()
        try:
            request = RequestFactory().post("/")
            request.user = org["manager_a"]
            request.META["REMOTE_ADDR"] = "127.0.0.1"
            barrier.wait()
            results.append(services.confirm_batch(request, batch_id)[1])
        except services.AlreadyImported:
            results.append("already")
        except Exception as exc:  # noqa: BLE001
            results.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(b,)) for b in (b1.pk, b2.pk)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results, key=str) == [True, "already"], results
    assert Lead.objects.count() == 2


@pytest.mark.django_db
def test_inactive_assignee_at_confirm_skips_row(client, setup):
    client.force_login(setup["manager_a"])
    _upload(client, setup["showroom"], "name,phone,branch,assigned_to\nA,9800000001,andheri,salesa\n")
    setup["sales_a"].is_active = False
    setup["sales_a"].save()
    batch = ImportBatch.objects.get()
    client.post(reverse("imports:confirm", args=[batch.pk]))
    batch.refresh_from_db()
    assert batch.result["skipped"] == 1 and not Lead.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("pipeline_key", ["showroom", "travel"])
def test_large_file_validation_uses_bounded_queries(setup, pipeline_key, django_assert_max_num_queries):
    from apps.imports import parsing

    rows = [{"line": i + 2, **dict.fromkeys(parsing.COLUMNS, "")} for i in range(2000)]
    for i, r in enumerate(rows):
        r.update(name=f"P{i}", phone=f"98{i:08d}", branch="andheri", destination="Goa", travellers="2")
    with django_assert_max_num_queries(15):
        out = parsing.validate(setup["manager_a"], setup[pipeline_key], rows)
    assert len(out) == 2000 and all(not r["errors"] for r in out)


@pytest.mark.django_db
def test_purge_stale_previews(setup):
    import datetime as dt

    old = ImportBatch.objects.create(
        uploaded_by=setup["owner"], pipeline=setup["showroom"], file_name="a", file_sha256="y", rows=[{"name": "x"}]
    )
    ImportBatch.objects.filter(pk=old.pk).update(created_at=timezone.now() - dt.timedelta(days=8))
    fresh = ImportBatch.objects.create(
        uploaded_by=setup["owner"], pipeline=setup["showroom"], file_name="b", file_sha256="z", rows=[{"name": "y"}]
    )
    assert services.purge_stale_previews(7) == 1
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.status == "discarded" and old.rows == [] and fresh.rows
