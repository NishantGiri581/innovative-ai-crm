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
