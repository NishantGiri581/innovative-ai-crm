from functools import wraps

from cryptography.fernet import InvalidToken
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.permissions import is_manager, is_owner
from apps.audit.services import record_event
from apps.customers.selectors import customers_owned_by

from .models import CustomerTravelDocument, TravelConsent, TravelInsurance, VisaApplication
from .tracking_forms import ConsentForm, DocumentForm, InsuranceForm, VisaForm
from .tracking_models import APPOINTMENT_WINDOW, EXPIRY_WINDOW
from .tracking_security import TravelDataUnavailable, can_access_documents, travel_cipher


def tracking_view(view):
    @never_cache
    @login_required
    @sensitive_post_parameters()
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            with transaction.atomic():
                return view(request, *args, **kwargs)
        except (TravelDataUnavailable, InvalidToken):
            return HttpResponse("Encrypted travel data is unavailable. Contact your administrator.", status=503)

    guarded.travel_tracking = True
    return guarded


def scoped_customer(request, pk):
    # Serialize changes, downloads and consent changes with customer edits and merges.
    return get_object_or_404(customers_owned_by(request.user).select_for_update(), pk=pk)


def require_consent(customer):
    if not TravelConsent.objects.filter(customer=customer, granted=True).exists():
        raise PermissionDenied


def require_documents(user):
    if not can_access_documents(user):
        raise PermissionDenied


def audit(request, action, target, customer, changes=None):
    record_event(request, f"travel.{action}", target=target, branch=customer.branch, changes=changes)


@tracking_view
@require_GET
def index(request, pk):
    customer = scoped_customer(request, pk)
    consent = TravelConsent.objects.filter(customer=customer).first()
    access = can_access_documents(request.user)
    context = {
        "customer": customer,
        "consent": consent,
        "can_manage_consent": is_owner(request.user) or is_manager(request.user),
        "can_access_documents": access,
    }
    if consent and consent.granted:
        context["visas"] = VisaApplication.objects.filter(customer=customer).defer("passport_ciphertext")
        context["policies"] = TravelInsurance.objects.filter(customer=customer).defer("policy_ciphertext")
        if access:
            context["documents"] = CustomerTravelDocument.objects.filter(customer=customer).defer(
                "file_ciphertext", "reference_ciphertext"
            )
    return render(request, "travel/tracking_index.html", context)


@tracking_view
@require_POST
def consent(request, pk):
    customer = scoped_customer(request, pk)
    if not (is_owner(request.user) or is_manager(request.user)):
        raise PermissionDenied
    form = ConsentForm(request.POST)
    if not form.is_valid():
        return render_form(request, customer, "Travel consent", form, status=400)
    granted = form.cleaned_data["action"] == "grant"
    current = TravelConsent.objects.filter(customer=customer).first()
    if current is None or current.granted != granted:
        current, _ = TravelConsent.objects.update_or_create(
            customer=customer, defaults={"granted": granted, "recorded_by": request.user}
        )
        audit(request, "consent_granted" if granted else "consent_revoked", current, customer)
    return redirect("travel:tracking_index", pk=pk)


def render_form(request, customer, title, form, *, status=200, upload=False, identifier=None):
    return render(
        request,
        "travel/tracking_form.html",
        {"customer": customer, "title": title, "form": form, "upload": upload, "identifier": identifier},
        status=status,
    )


@sensitive_variables()
def record_form(request, pk, record_id, form_class, title, encrypted_field):
    customer = scoped_customer(request, pk)
    require_consent(customer)
    model = form_class.Meta.model
    record = get_object_or_404(model, customer=customer, pk=record_id) if record_id else model(customer=customer)
    if record_id and request.method == "POST" and request.POST.get("version") != record.updated_at.isoformat():
        return render_form(request, customer, title, None, status=409)
    form = form_class(request.POST if request.method == "POST" else None, instance=record)
    old_status = record.status if record_id else None
    if request.method == "POST" and form.is_valid():
        cipher = travel_cipher()
        number = form.cleaned_data[form.identifier_field]
        if number:
            setattr(record, encrypted_field, cipher.encrypt(number.encode()))
        if record_id is None:
            record.created_by = request.user
        form.save()
        audit(
            request,
            "tracking_updated" if record_id else "tracking_created",
            record,
            customer,
            {"status": [old_status, record.status]} if old_status != record.status else None,
        )
        return redirect("travel:tracking_index", pk=pk)
    masked = None
    if record_id and request.method == "GET" and can_access_documents(request.user):
        number = travel_cipher().decrypt(bytes(getattr(record, encrypted_field))).decode()
        masked = "••••" + number[-4:] if len(number) > 4 else "••••"
    return render_form(request, customer, title, form, identifier=masked)


@tracking_view
@require_http_methods(["GET", "POST"])
def visa(request, pk, record_id=None):
    return record_form(request, pk, record_id, VisaForm, "Visa application", "passport_ciphertext")


@tracking_view
@require_http_methods(["GET", "POST"])
def insurance(request, pk, record_id=None):
    return record_form(request, pk, record_id, InsuranceForm, "Travel insurance", "policy_ciphertext")


@tracking_view
@require_http_methods(["GET", "POST"])
@sensitive_variables()
def document(request, pk):
    customer = scoped_customer(request, pk)
    require_documents(request.user)
    require_consent(customer)
    form = DocumentForm(request.POST, request.FILES) if request.method == "POST" else DocumentForm()
    if request.method == "POST" and form.is_valid():
        cipher = travel_cipher()
        record = form.save(commit=False)
        record.customer = customer
        record.created_by = request.user
        reference, upload = form.cleaned_data["reference"], form.cleaned_data["file"]
        if reference:
            record.reference_ciphertext = cipher.encrypt(reference.encode())
        if upload:
            record.file_ciphertext = cipher.encrypt(upload.read())
        record.save()
        audit(request, "document_created", record, customer)
        return redirect("travel:tracking_index", pk=pk)
    return render_form(request, customer, "Add customer document", form, upload=True)


@tracking_view
@require_GET
@sensitive_variables()
def document_detail(request, pk, record_id):
    customer = scoped_customer(request, pk)
    require_documents(request.user)
    require_consent(customer)
    record = get_object_or_404(CustomerTravelDocument.objects.defer("file_ciphertext"), customer=customer, pk=record_id)
    reference = (
        travel_cipher().decrypt(bytes(record.reference_ciphertext)).decode() if record.reference_ciphertext else ""
    )
    audit(request, "document_viewed", record, customer)
    return render(
        request,
        "travel/tracking_document.html",
        {
            "customer": customer,
            "record": record,
            "reference": reference,
            "can_delete": is_owner(request.user) or is_manager(request.user),
        },
    )


@tracking_view
@require_GET
@sensitive_variables()
def download(request, pk, record_id):
    customer = scoped_customer(request, pk)
    require_documents(request.user)
    require_consent(customer)
    docs = CustomerTravelDocument.objects.filter(file_extension__in=["pdf", "png", "jpg"])
    record = get_object_or_404(docs.defer("reference_ciphertext"), customer=customer, pk=record_id)
    content = travel_cipher().decrypt(bytes(record.file_ciphertext))
    audit(request, "document_downloaded", record, customer)
    response = HttpResponse(content, content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="document-{record.pk}.{record.file_extension}"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@tracking_view
@require_POST
def delete_document(request, pk, record_id):
    customer = scoped_customer(request, pk)
    if not (is_owner(request.user) or is_manager(request.user)):
        raise PermissionDenied
    require_documents(request.user)
    if request.POST.get("confirmed") != "on":
        return HttpResponse("Confirm removal before deleting this document.", status=400)
    record = get_object_or_404(
        CustomerTravelDocument.objects.defer("file_ciphertext", "reference_ciphertext"), customer=customer, pk=record_id
    )
    audit(request, "document_deleted", record, customer)
    record.delete()
    return redirect("travel:tracking_index", pk=pk)


@tracking_view
@require_GET
def reminders(request):
    today = timezone.localdate()
    customers = customers_owned_by(request.user).filter(travel_consent__granted=True)
    visas = (
        VisaApplication.objects.filter(customer__in=customers).select_related("customer").defer("passport_ciphertext")
    )
    policies = (
        TravelInsurance.objects.filter(customer__in=customers).select_related("customer").defer("policy_ciphertext")
    )
    expiry_cutoff = today + EXPIRY_WINDOW
    groups = {
        "Visa appointments": visas.filter(
            status__in=[VisaApplication.Status.DRAFT, VisaApplication.Status.SUBMITTED],
            appointment_on__lte=today + APPOINTMENT_WINDOW,
            appointment_completed=False,
        ).order_by("appointment_on", "pk"),
        "Visa expiry": visas.filter(status=VisaApplication.Status.ISSUED, expires_on__lte=expiry_cutoff).order_by(
            "expires_on", "pk"
        ),
        "Insurance expiry": policies.filter(
            status=TravelInsurance.Status.ACTIVE, expires_on__lte=expiry_cutoff
        ).order_by("expires_on", "pk"),
    }
    if can_access_documents(request.user):
        groups["Document expiry"] = (
            CustomerTravelDocument.objects.filter(
                customer__in=customers,
                expires_on__lte=expiry_cutoff,
            )
            .select_related("customer")
            .defer("file_ciphertext", "reference_ciphertext")
            .order_by("expires_on", "pk")
        )
    group = request.GET.get("group") or next(iter(groups))
    if group not in groups:
        group = next(iter(groups))
    return render(
        request,
        "travel/tracking_reminders.html",
        {
            "groups": groups.keys(),
            "group": group,
            "show_appointment": group == "Visa appointments",
            "page_obj": Paginator(groups[group], 50).get_page(request.GET.get("page")),
        },
    )
