import csv
import io

from django import forms
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import manager_or_owner_required
from apps.leads.models import Pipeline
from apps.leads.services import LeadActionError

from . import parsing, services
from .models import ImportBatch


class UploadForm(forms.Form):
    pipeline = forms.ModelChoiceField(queryset=Pipeline.objects.none(), empty_label=None, label="Import into pipeline")
    file = forms.FileField(label="CSV file", help_text="UTF-8 CSV, up to 1 MB / 2,000 rows.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["pipeline"].queryset = Pipeline.objects.filter(is_active=True).order_by("-is_default", "name")
        self.fields["file"].widget.attrs["accept"] = ".csv,text/csv"

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith(".csv"):
            raise forms.ValidationError("Upload a .csv file.")
        if f.size > parsing.MAX_BYTES:
            raise forms.ValidationError("The file is larger than 1 MB.")
        return f


@manager_or_owner_required
@require_http_methods(["GET", "POST"])
def upload(request):
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            batch = services.create_batch(request.user, form.cleaned_data["pipeline"], form.cleaned_data["file"])
        except parsing.FileError as exc:
            form.add_error("file", str(exc))
        else:
            return redirect("imports:preview", pk=batch.pk)
    recent = ImportBatch.objects.filter(uploaded_by=request.user)[:10]
    return render(request, "imports/upload.html", {"form": form, "recent": recent, "columns": parsing.COLUMNS})


@manager_or_owner_required
def preview(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk, uploaded_by=request.user)
    return render(request, "imports/preview.html", {"batch": batch, "previous": services.previous_import(batch)})


@manager_or_owner_required
@require_POST
def confirm(request, pk):
    get_object_or_404(ImportBatch, pk=pk, uploaded_by=request.user)
    try:
        batch, now = services.confirm_batch(request, pk)
    except LeadActionError as exc:
        messages.error(request, str(exc))
        return redirect("imports:preview", pk=pk)
    r = batch.result
    if now:
        messages.success(
            request,
            f"Imported {r['enquiries_created']} enquiries ({r['customers_created']} new customers, "
            f"{r['attached_to_existing']} added to existing). Skipped {r['skipped']} rows with errors.",
        )
    else:
        messages.info(request, "This import was already confirmed. Nothing was imported again.")
    return redirect("imports:preview", pk=pk)


@manager_or_owner_required
@require_POST
def discard(request, pk):
    get_object_or_404(ImportBatch, pk=pk, uploaded_by=request.user)
    if services.discard_batch(request, pk):
        messages.info(request, "Import discarded.")
        return redirect("imports:upload")
    messages.info(request, "This import is no longer waiting for review.")
    return redirect("imports:preview", pk=pk)


@manager_or_owner_required
def template_csv(request):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(parsing.COLUMNS)
    writer.writerows(parsing.SAMPLE)
    response = HttpResponse("﻿" + buf.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="enquiries-template.csv"'
    return response
