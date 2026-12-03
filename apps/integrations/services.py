"""Business logic for the integrations app: durable outbox/inbox processing, public website
enquiry intake and provider reconciliation. Website intake reuses the same services as the rest
of the app (``apps.customers.services``, ``apps.leads.services``) by building a synthetic request
for the staff member the lead is routed to, so it gets the same validation, duplicate handling
and audit trail as a lead typed in by hand.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.utils import timezone

from apps.audit.services import record_event
from apps.customers import services as customer_services
from apps.customers.forms import CustomerForm
from apps.customers.selectors import phone_matches
from apps.followups.forms import DT_FORMAT, OptionalScheduleForm, default_due
from apps.leads import services as lead_services
from apps.leads.forms import LeadForm
from apps.leads.models import Lead
from apps.leads.selectors import active_pipelines, default_pipeline
from apps.travel.forms import TravelEnquiryForm

from .models import InboundEvent, IntegrationSettings, OutboundTask, PublicIntakeAttempt

MAX_RAZORPAY_AMOUNT = Decimal("9999999999.99")


class WebsiteIntakeError(Exception):
    """Raised for anything that stops a website submission short of a validation error
    (the view shows a generic message either way — see its docstring for why)."""


class RazorpayReconciliationError(Exception):
    """A verified payment cannot be safely matched to the local balance ledger."""


class QuotationDeliveryError(Exception):
    """A quotation is not in a state that permits external delivery."""


# ------------------------------------------------------------------ rate limiting


def is_rate_limited(ip: str | None) -> bool:
    if not ip:
        return False
    window = timedelta(seconds=settings.CRM_PUBLIC_INTAKE_WINDOW_SECONDS)
    since = timezone.now() - window
    count = PublicIntakeAttempt.objects.filter(ip_address=ip, created_at__gte=since).count()
    return count >= settings.CRM_PUBLIC_INTAKE_MAX_PER_IP


def record_attempt(ip: str | None) -> None:
    PublicIntakeAttempt.objects.create(ip_address=ip)


# ------------------------------------------------------------------ routing


def _fake_request(user):
    request = RequestFactory().post("/")
    request.user = user
    request.META["REMOTE_ADDR"] = "127.0.0.1"
    return request


def pick_assignee(branch):
    """Round robin over the branch's active sales staff; a manager, then the owner, if none."""
    from apps.accounts.models import User

    candidates = list(
        User.objects.filter(branches=branch, role=User.Role.SALES, is_active=True)
        .order_by("id")
        .values_list("id", flat=True)
    )
    if not candidates:
        candidates = list(
            User.objects.filter(branches=branch, role=User.Role.MANAGER, is_active=True)
            .order_by("id")
            .values_list("id", flat=True)
        )
    if not candidates:
        candidates = list(
            User.objects.filter(role=User.Role.OWNER, is_active=True).order_by("id").values_list("id", flat=True)
        )
    if not candidates:
        return None

    settings_row = IntegrationSettings.current()
    index = settings_row.website_round_robin_cursor % len(candidates)
    IntegrationSettings.objects.filter(pk=settings_row.pk).update(
        website_round_robin_cursor=(index + 1) % len(candidates)
    )
    return User.objects.get(pk=candidates[index])


# ------------------------------------------------------------------ website enquiry intake


def intake_website_enquiry(data: dict, ip: str | None) -> Lead:
    """``data`` is ``WebsiteEnquiryForm.cleaned_data``. Raises ``WebsiteIntakeError`` for anything
    that is this installation's fault (disabled, unconfigured, no staff) rather than the
    submitter's; the view turns every error, of either kind, into the same generic reply so a
    prospective customer (or a bot probing the endpoint) can't tell the two apart."""
    intake_settings = IntegrationSettings.current()
    if not intake_settings.website_enabled:
        raise WebsiteIntakeError("The website enquiry form is turned off for this installation.")
    branch = intake_settings.website_intake_branch
    if branch is None:
        raise WebsiteIntakeError("No intake branch is configured (Integrations settings).")
    return _intake_lead(data, branch, source=Lead.Source.WEBSITE, followup_purpose="Call back on website enquiry")


def _intake_lead(data: dict, branch, *, source: str, followup_purpose: str) -> Lead:
    """Shared core for every "no logged-in human" lead intake (the website form, Facebook/Instagram
    Lead Ads, ...): find-or-create the customer, route to a staff member, create the enquiry —
    through the same forms/services a human's browser submission goes through, just with
    ``source`` and the follow-up's wording supplied by the caller instead of a visible form."""
    existing = phone_matches([data["phone"]]).first()
    if existing and existing.assigned_to.is_active:
        customer, assignee, customer_branch = existing, existing.assigned_to, existing.branch
    elif existing:
        # Their usual salesperson has left; route to the intake branch instead of failing.
        assignee = pick_assignee(branch)
        if assignee is None:
            raise WebsiteIntakeError("No active staff in the intake branch to assign this enquiry to.")
        customer, customer_branch = existing, branch
    else:
        assignee = pick_assignee(branch)
        if assignee is None:
            raise WebsiteIntakeError("No active staff in the intake branch to assign this enquiry to.")
        customer, assignee, customer_branch = None, assignee, branch

    request = _fake_request(assignee)
    token = uuid.uuid4()
    if customer is None:
        form = CustomerForm(
            {
                "name": data["name"],
                "phone": data["phone"],
                "email": data.get("email", ""),
                "city": "",
                "branch": customer_branch.pk,
                "creation_token": token,
                "confirm_duplicate": True,  # we already checked for a phone match ourselves
            },
            user=assignee,
        )
        if not form.is_valid():
            raise WebsiteIntakeError(f"Could not file the new customer record: {form.errors.as_text()}")
        customer, _created = customer_services.create_customer(request, form)

    pipeline = None
    if data.get("destination"):
        pipeline = active_pipelines().filter(preset="travel").first()
    if pipeline is None:
        pipeline = default_pipeline()
    if pipeline is None:
        raise WebsiteIntakeError("No active pipeline is set up (ask the owner to enable one).")

    requirement = data.get("destination") or (data.get("message") or source.title())[:200]
    lead_post = {
        "source": source,
        "requirement": requirement,
        "expected_value": data.get("budget") or "",
        "branch": customer_branch.pk,
        "creation_token": token,
    }
    form = LeadForm(lead_post, user=assignee, customer=customer)
    travel_form = None
    if pipeline.is_travel:
        travel_post = {
            # TravelEnquiry.destination can't be blank; a channel that doesn't collect one
            # (e.g. a Facebook lead form that just asks "interested?") still files a real
            # enquiry — staff fill this in on the first follow-up call, same as any vague walk-in.
            "travel-destination": data.get("destination") or "Not specified yet",
            "travel-travellers": data.get("travellers") or 1,
            "travel-budget": data.get("budget") or "",
            "travel-package_requirements": data.get("message", ""),
        }
        if data.get("travel_start"):
            travel_post["travel-travel_start"] = data["travel_start"].isoformat()
        if data.get("travel_end"):
            travel_post["travel-travel_end"] = data["travel_end"].isoformat()
        travel_form = TravelEnquiryForm(travel_post, prefix="travel")
    due = default_due()
    followup_form = OptionalScheduleForm(
        {"fu-due_at": due.strftime(DT_FORMAT), "fu-channel": "call", "fu-purpose": followup_purpose},
        prefix="fu",
    )
    travel_ok = travel_form is None or travel_form.is_valid()
    if not form.is_valid() or not travel_ok or not followup_form.is_valid():
        errors = (
            form.errors.as_text()
            + (travel_form.errors.as_text() if travel_form else "")
            + followup_form.errors.as_text()
        )
        raise WebsiteIntakeError(f"Could not file the enquiry: {errors}")

    lead, _created = lead_services.create_lead(
        request,
        form,
        customer=customer,
        pipeline=pipeline,
        travel_form=travel_form,
        followup=followup_form.cleaned_data,
    )
    return lead


def intake_facebook_lead(leadgen_id: str) -> Lead:
    """Fetch a Facebook/Instagram Lead Ads submission by id and file it the same way a website
    enquiry is filed. Raises ``WebsiteIntakeError`` if the integration isn't fully turned on, or if
    Meta's answers don't include enough to validate (most commonly: the form didn't collect a
    phone number)."""
    from .forms import WebsiteEnquiryForm
    from .providers import facebook_leads

    intake_settings = IntegrationSettings.current()
    if not intake_settings.facebook_leads_enabled:
        raise WebsiteIntakeError("Facebook/Instagram Lead Ads is turned off for this installation.")
    branch = intake_settings.website_intake_branch
    if branch is None:
        raise WebsiteIntakeError("No intake branch is configured (Integrations settings).")

    raw = facebook_leads.fetch_lead(leadgen_id)
    mapped = facebook_leads.parse_lead_fields(raw)
    form = WebsiteEnquiryForm(mapped)
    if not form.is_valid():
        raise WebsiteIntakeError(f"Lead {leadgen_id} could not be validated: {form.errors.as_text()}")
    return _intake_lead(
        form.cleaned_data, branch, source=Lead.Source.SOCIAL, followup_purpose="Call back on Facebook/Instagram lead"
    )


# ------------------------------------------------------------------ outbound queue (durable outbox)


def enqueue_outbound(provider: str, kind: str, payload: dict, *, idempotency_key: str, related=None) -> OutboundTask:
    """Queue outbound work. Safe to call more than once with the same ``idempotency_key`` (e.g. a
    retried request, or replaying an event) — only the first call creates a task."""
    defaults = {"kind": kind, "payload": payload}
    if related is not None:
        defaults["content_type"] = ContentType.objects.get_for_model(related)
        defaults["object_id"] = related.pk
    task, _created = OutboundTask.objects.get_or_create(
        provider=provider, idempotency_key=idempotency_key, defaults=defaults
    )
    return task


def claim_due_tasks(limit: int = 50):
    """Tasks a worker should attempt now, oldest first. Does not lock rows: ``process_outbox``
    runs as a single periodic job (see docs/installation.md), so there is only ever one worker."""
    return OutboundTask.objects.filter(
        status__in=[OutboundTask.Status.QUEUED], next_attempt_at__lte=timezone.now()
    ).order_by("next_attempt_at", "id")[:limit]


# ------------------------------------------------------------------ inbound queue (durable inbox)


def record_inbound(provider: str, external_event_id: str, payload: dict) -> tuple[InboundEvent, bool]:
    """Record a provider event exactly once. Returns ``(event, is_new)`` — a caller that gets
    ``is_new=False`` back has seen this exact event before and should not act on it again."""
    try:
        with transaction.atomic():
            event = InboundEvent.objects.create(provider=provider, external_event_id=external_event_id, payload=payload)
        return event, True
    except IntegrityError:
        return InboundEvent.objects.get(provider=provider, external_event_id=external_event_id), False


# ------------------------------------------------------------------ quotation email


def enqueue_quotation_email(lead, quotation_id: int) -> OutboundTask:
    """Queue the explicitly selected, deliverable quotation version."""
    customer = lead.customer
    destination = getattr(getattr(lead, "travel", None), "destination", None)
    subject = f"Your quotation{f' — {destination}' if destination else ''}"
    body = f"Dear {customer.name},\n\nPlease find your quotation attached.\n\nRegards,\n{lead.assigned_to}"
    from apps.travel.models import Quotation

    with transaction.atomic():
        quotation = Quotation.objects.select_for_update().filter(pk=quotation_id, lead=lead).first()
        if quotation is None:
            raise QuotationDeliveryError("Select a quotation version belonging to this enquiry.")
        if quotation.status not in {Quotation.Status.SHARED, Quotation.Status.ACCEPTED}:
            raise QuotationDeliveryError("Only a shared or accepted quotation can be emailed.")
        if quotation.status == Quotation.Status.SHARED and quotation.valid_until < timezone.localdate():
            raise QuotationDeliveryError("This quotation has expired and cannot be emailed.")
        key = f"lead:{lead.pk}:email:quote:{quotation.pk}:{quotation.updated_at.isoformat()}"
        return enqueue_outbound(
            "email",
            "send_quotation",
            {
                "to": [customer.email],
                "subject": subject,
                "body": body,
                "lead_id": lead.pk,
                "quotation_id": quotation.pk,
                "quotation_version": quotation.version,
            },
            idempotency_key=key,
            related=lead,
        )


# ------------------------------------------------------------------ Google Calendar sync


def _last_calendar_event_id(related) -> str:
    """The Google event id from the most recent successful sync of this CRM object, if any —
    so an edit PATCHes the same event instead of creating a duplicate."""
    content_type = ContentType.objects.get_for_model(related)
    task = (
        OutboundTask.objects.filter(
            provider="google_calendar",
            content_type=content_type,
            object_id=related.pk,
            status=OutboundTask.Status.SENT,
        )
        .exclude(provider_reference="")
        .order_by("-updated_at")
        .first()
    )
    return task.provider_reference if task else ""


def enqueue_calendar_sync(related, *, summary: str, start, end, description: str = "", version=None) -> OutboundTask:
    """Create or update a calendar event for ``related`` (a FollowUp, a TravelBooking departure,
    ...). Idempotent per (object, ``version``) — queuing the same unchanged object twice is a
    no-op; a later edit (a different ``version``) queues a new sync that reuses the same Google
    event. ``version`` defaults to the object's own ``updated_at`` where it has one; callers whose
    model doesn't (e.g. ``FollowUp``) must pass a value that changes exactly when the synced
    fields do."""
    if version is None:
        version = getattr(related, "updated_at", None)
        if version is None:
            raise ValueError(f"{related._meta.label} has no updated_at — pass version= explicitly.")
    existing_event_id = _last_calendar_event_id(related)
    key = f"calendar:{related._meta.label_lower}:{related.pk}:{version}"
    return enqueue_outbound(
        "google_calendar",
        "sync_event",
        {
            "summary": summary,
            "description": description,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "existing_event_id": existing_event_id,
        },
        idempotency_key=key,
        related=related,
    )


def enqueue_calendar_delete(related) -> OutboundTask | None:
    """Remove ``related``'s calendar event (a cancelled follow-up/booking). No-op if it was never
    synced in the first place."""
    existing_event_id = _last_calendar_event_id(related)
    if not existing_event_id:
        return None
    key = f"calendar:{related._meta.label_lower}:{related.pk}:delete:{timezone.now().isoformat()}"
    return enqueue_outbound(
        "google_calendar",
        "delete_event",
        {"delete": True, "existing_event_id": existing_event_id},
        idempotency_key=key,
        related=related,
    )


# ------------------------------------------------------------------ Razorpay


def enqueue_razorpay_payment_link(deal, *, amount) -> OutboundTask:
    """Queue a link within the locked balance remaining after existing link reservations."""
    from apps.leads.models import Lead
    from apps.sales.models import Deal
    from apps.sales.selectors import balance_of

    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RazorpayReconciliationError("Enter a valid payment amount.") from exc
    try:
        has_valid_precision = amount == amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        has_valid_precision = False
    if not amount.is_finite() or amount <= 0 or amount > MAX_RAZORPAY_AMOUNT or not has_valid_precision:
        raise RazorpayReconciliationError("Payment link amount must be positive with at most two decimal places.")
    amount = amount.quantize(Decimal("0.01"))

    with transaction.atomic():
        lead = Lead.objects.select_for_update().get(pk=deal.lead_id)
        locked_deal = Deal.objects.select_for_update().select_related("customer").get(pk=deal.pk)
        locked_deal.lead = lead
        if not locked_deal.is_active:
            raise RazorpayReconciliationError("A payment link cannot be created for a cancelled sale.")
        _received, pending = balance_of(locked_deal)
        content_type = ContentType.objects.get_for_model(locked_deal)
        link_tasks = _razorpay_payment_link_tasks(locked_deal, lock=True, content_type=content_type)
        outstanding = [
            task for task in link_tasks if not task.result.get("paid") and not task.result.get("reservation_released")
        ]
        existing = next(
            (task for task in outstanding if task.payload.get("amount") == str(amount)),
            None,
        )
        if existing is not None:
            return existing
        reserved = _sum_razorpay_link_reservations(outstanding)
        if amount > pending - reserved:
            raise RazorpayReconciliationError(
                "Payment link amount exceeds the balance available after outstanding link reservations."
            )
        version = len(link_tasks)
        key = f"razorpay:link:{locked_deal.pk}:{amount}:{version}"
        return enqueue_outbound(
            "razorpay",
            "create_payment_link",
            {
                "amount": str(amount),
                "description": f"{lead.requirement or locked_deal.customer.name} — balance payment",
                "customer_name": locked_deal.customer.name,
                "customer_phone": locked_deal.customer.phone,
                "reference_id": f"deal-{locked_deal.pk}-{version}",
            },
            idempotency_key=key,
            related=locked_deal,
        )


def _razorpay_payment_link_tasks(deal, *, lock=False, content_type=None) -> list[OutboundTask]:
    content_type = content_type or ContentType.objects.get_for_model(deal)
    tasks = OutboundTask.objects.filter(
        provider="razorpay",
        kind="create_payment_link",
        content_type=content_type,
        object_id=deal.pk,
    )
    if lock:
        tasks = tasks.select_for_update()
    return list(tasks)


def _sum_razorpay_link_reservations(tasks) -> Decimal:
    reserved = Decimal("0.00")
    try:
        for task in tasks:
            amount = Decimal(str(task.payload["amount"]))
            if (
                not amount.is_finite()
                or amount <= 0
                or amount > MAX_RAZORPAY_AMOUNT
                or amount != amount.quantize(Decimal("0.01"))
            ):
                raise InvalidOperation
            reserved += amount
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise RazorpayReconciliationError("An existing payment link needs manual reconciliation.") from exc
    return reserved


def razorpay_reserved_amount(deal, *, lock=False) -> Decimal:
    """Return all unpaid/unreleased link amounts; callers should hold the deal lock for writes."""
    tasks = _razorpay_payment_link_tasks(deal, lock=lock)
    outstanding = [
        task for task in tasks if not task.result.get("paid") and not task.result.get("reservation_released")
    ]
    return _sum_razorpay_link_reservations(outstanding)


def release_razorpay_link_reservation(task_id: int, request) -> bool:
    """Release a link's reserved balance after the owner confirms provider-side cancellation."""
    from apps.leads.models import Lead
    from apps.sales.models import Deal

    reference = OutboundTask.objects.select_related("content_type").get(
        pk=task_id,
        provider="razorpay",
        kind="create_payment_link",
    )
    if reference.content_type is None or reference.content_type.model != "deal":
        raise RazorpayReconciliationError("Razorpay payment link is not associated with a sale.")
    deal_reference = Deal.objects.only("lead_id").get(pk=reference.object_id)

    with transaction.atomic():
        Lead.objects.select_for_update().get(pk=deal_reference.lead_id)
        deal = Deal.objects.select_for_update().get(pk=reference.object_id)
        task = OutboundTask.objects.select_for_update().get(pk=reference.pk)
        if task.status not in {OutboundTask.Status.SENT, OutboundTask.Status.NEEDS_ATTENTION}:
            raise RazorpayReconciliationError("Only a sent or unresolved link can have its reservation released.")
        if task.result.get("paid"):
            raise RazorpayReconciliationError("A paid link's reservation cannot be released.")
        if task.result.get("reservation_released"):
            return False
        task.result = {
            **task.result,
            "reservation_released": True,
            "reservation_released_at": timezone.now().isoformat(),
        }
        task.save(update_fields=["result", "updated_at"])
        record_event(
            request,
            "payment_link.reservation_released",
            target=deal.lead,
            branch=deal.branch,
            changes={
                "payment_link": [task.provider_reference or "unresolved", "reservation released"],
                "amount": [task.payload.get("amount", ""), "released"],
            },
        )
    return True


def attach_razorpay_payment_link(task_id: int, *, payment_link_id: str, short_url: str, request) -> bool:
    """Adopt a link found in Razorpay for an uncertain create, after owner verification."""
    from apps.leads.models import Lead
    from apps.sales.models import Deal

    task = OutboundTask.objects.select_related("content_type").get(
        pk=task_id,
        provider="razorpay",
        kind="create_payment_link",
    )
    if task.content_type is None or task.content_type.model != "deal":
        raise RazorpayReconciliationError("Razorpay payment link is not associated with a sale.")
    if task.status not in {OutboundTask.Status.SENT, OutboundTask.Status.NEEDS_ATTENTION}:
        raise RazorpayReconciliationError("Only an unresolved or sent link can be adopted.")
    if task.result.get("paid") or task.result.get("reservation_released"):
        raise RazorpayReconciliationError("Paid or released links cannot be adopted.")

    deal_reference = Deal.objects.only("lead_id", "branch_id").get(pk=task.object_id)
    with transaction.atomic():
        Lead.objects.select_for_update().get(pk=deal_reference.lead_id)
        deal = Deal.objects.select_for_update().get(pk=task.object_id)
        for sibling in _razorpay_payment_link_tasks(deal, lock=True):
            if sibling.provider_reference == payment_link_id and sibling.pk != task.pk:
                raise RazorpayReconciliationError("This Razorpay payment link is already adopted by another task.")
        locked_task = OutboundTask.objects.select_for_update().get(pk=task.pk)
        duplicate = (
            OutboundTask.objects.filter(
                provider="razorpay",
                provider_reference=payment_link_id,
            )
            .exclude(pk=locked_task.pk)
            .exists()
        )
        if duplicate:
            raise RazorpayReconciliationError("This Razorpay payment link is already adopted by another task.")
        locked_task.status = OutboundTask.Status.SENT
        locked_task.attempts = 0
        locked_task.last_error = ""
        locked_task.provider_reference = payment_link_id
        locked_task.result = {
            **(locked_task.result or {}),
            "short_url": short_url,
            "adopted_after_manual_check": True,
        }
        locked_task.save(
            update_fields=[
                "status",
                "attempts",
                "last_error",
                "provider_reference",
                "result",
                "updated_at",
            ]
        )
        record_event(
            request,
            "payment_link.adopted",
            target=deal.lead,
            branch=deal.branch,
            changes={
                "payment_link": [None, payment_link_id],
                "amount": [None, locked_task.payload.get("amount", "")],
            },
        )
    return True


def apply_razorpay_payment(event: dict) -> None:
    """Record a verified payment exactly as captured, or raise for owner reconciliation."""
    from apps.leads.models import Lead
    from apps.sales import services as sales_services
    from apps.sales.models import Deal, Payment
    from apps.sales.selectors import balance_of

    link_task = OutboundTask.objects.filter(
        provider="razorpay", provider_reference=event["payment_link_id"], status=OutboundTask.Status.SENT
    ).first()
    if link_task is None or link_task.related_object is None:
        raise RazorpayReconciliationError(f"No known deal for Razorpay payment link {event['payment_link_id']}.")
    if link_task.content_type.model != "deal":
        raise RazorpayReconciliationError("Razorpay payment link is not associated with a sale.")

    try:
        event_amount = Decimal(str(event["amount"]))
        expected_amount = Decimal(str(link_task.payload["amount"]))
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise RazorpayReconciliationError("Razorpay payment has an invalid or incomplete amount.") from exc
    if (
        not event_amount.is_finite()
        or event_amount <= 0
        or event.get("currency") != "INR"
        or event.get("link_currency") != "INR"
        or event.get("payment_status") != "captured"
        or event.get("link_status") != "paid"
        or event_amount != expected_amount
    ):
        raise RazorpayReconciliationError("Razorpay payment details differ from the expected captured link.")

    deal_reference = link_task.related_object
    with transaction.atomic():
        lead = Lead.objects.select_for_update().get(pk=deal_reference.lead_id)
        deal = Deal.objects.select_for_update().select_related("assigned_to").get(pk=link_task.object_id)
        link_task = OutboundTask.objects.select_for_update().get(pk=link_task.pk)
        deal.lead = lead
        if not deal.is_active:
            raise RazorpayReconciliationError("A captured payment belongs to a cancelled sale.")

        reference = f"razorpay:{event['payment_id']}"
        prior = Payment.objects.filter(reference=reference).first()
        if prior is not None:
            if prior.deal_id == deal.pk and prior.amount == event_amount and not prior.is_void:
                link_task.result = {**(link_task.result or {}), "paid": True}
                link_task.save(update_fields=["result", "updated_at"])
                return
            raise RazorpayReconciliationError("Razorpay payment reference is already recorded differently.")

        _received, pending = balance_of(deal)
        if event_amount > pending:
            raise RazorpayReconciliationError("Captured amount exceeds the current pending balance.")
        link_task.result = {**(link_task.result or {}), "paid": True}
        link_task.save(update_fields=["result", "updated_at"])
        actor = deal.assigned_to
        request = _fake_request(actor)
        try:
            sales_services.record_payment(
                request,
                Deal.objects.filter(pk=deal.pk),
                deal.pk,
                amount=event_amount,
                received_on=timezone.localdate(),
                method=event["method"],
                reference=reference,
            )
        except sales_services.LeadActionError as exc:
            raise RazorpayReconciliationError(str(exc)) from exc


def process_razorpay_event(event_id: int) -> bool:
    """Apply a durable Razorpay inbox event once; failed events can be retried by an owner."""
    with transaction.atomic():
        event = InboundEvent.objects.select_for_update().get(pk=event_id, provider="razorpay")
        if event.status == InboundEvent.Status.PROCESSED:
            return False
        apply_razorpay_payment(event.payload)
        event.status = InboundEvent.Status.PROCESSED
        event.error = ""
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
    return True


def razorpay_payment_links_for_deal(deal):
    content_type = ContentType.objects.get_for_model(deal)
    return OutboundTask.objects.filter(
        provider="razorpay",
        kind="create_payment_link",
        content_type=content_type,
        object_id=deal.pk,
    ).order_by("-created_at")
