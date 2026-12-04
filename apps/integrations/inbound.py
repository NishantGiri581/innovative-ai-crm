"""Normalize and process trusted inbound enquiries through the durable inbox."""

import hashlib
import hmac
import math
import re
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.permissions import visible_branches
from apps.audit.services import record_event
from apps.followups.forms import default_due
from apps.followups.models import Channel
from apps.followups.services import schedule_in_transaction
from apps.leads.models import Activity, Lead
from apps.marketing.services import attribute_event

from . import communications, services
from .adapters import RetryableInboundError
from .forms import InboundEnquiryForm, WebsiteEnquiryForm
from .models import InboundEvent, IntegrationSettings, Provider
from .providers import facebook_leads
from .services import WebsiteIntakeError

RELAY_PROVIDERS = {Provider.WEBSITE, Provider.EMAIL, Provider.TELEGRAM, Provider.GOOGLE, Provider.TELEPHONY}
LEAD_PROVIDERS = RELAY_PROVIDERS | {Provider.WHATSAPP, Provider.FACEBOOK_LEADS}
SOURCES = {
    Provider.WEBSITE: (Lead.Source.WEBSITE, Channel.CALL),
    Provider.EMAIL: (Lead.Source.EMAIL, Channel.EMAIL),
    Provider.TELEGRAM: (Lead.Source.TELEGRAM, Channel.OTHER),
    Provider.GOOGLE: (Lead.Source.GOOGLE, Channel.CALL),
    Provider.TELEPHONY: (Lead.Source.PHONE, Channel.CALL),
    Provider.WHATSAPP: (Lead.Source.WHATSAPP, Channel.WHATSAPP),
    Provider.FACEBOOK_LEADS: (Lead.Source.SOCIAL, Channel.CALL),
}
ATTRIBUTION_FIELDS = (
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "referral",
    "campaign_id",
    "ad_id",
    "form_id",
    "page_id",
)
CONTACT_FIELDS = tuple(field for field in WebsiteEnquiryForm.base_fields if field != "website")
MAX_BODY_BYTES = 128 * 1024


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:=+/\-]{1,180}", value) is not None


def valid_json_value(value):
    """Reject values that Python's JSON decoder accepts but PostgreSQL JSONB cannot store."""
    if isinstance(value, str):
        return re.search(r"[\x00\ud800-\udfff]", value) is None
    if isinstance(value, list):
        return all(valid_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(valid_json_value(key) and valid_json_value(item) for key, item in value.items())
    return not isinstance(value, float) or math.isfinite(value)


def verify_relay(provider, body, timestamp, signature):
    secret = getattr(settings, f"INBOUND_{provider.upper()}_SECRET", "")
    if (
        not secret
        or not re.fullmatch(r"[0-9]{1,12}", timestamp)
        or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature)
        or abs(int(timezone.now().timestamp()) - int(timestamp)) > 300
    ):
        return False
    signed = f"{provider}.{timestamp}.".encode() + body
    expected = "sha256=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def attribution_from(data):
    attribution = {}
    for key in ATTRIBUTION_FIELDS:
        value = data.get(key)
        if key.endswith("_id") and type(value) is int:
            value = str(value)
        if isinstance(value, str) and value.strip() and "\x00" not in value:
            attribution[key] = value.strip()[:200]
    return attribution


def validate_relay(data):
    if not isinstance(data, dict) or not valid_id(data.get("event_id")):
        raise WebsiteIntakeError("A valid external event ID is required.")
    for key in CONTACT_FIELDS + ATTRIBUTION_FIELDS:
        value = data.get(key)
        if value is not None and type(value) not in ((str, int) if key in {"travellers", "budget"} else (str,)):
            raise WebsiteIntakeError("Invalid enquiry field type.")
    form = InboundEnquiryForm(data)
    if not form.is_valid():
        raise WebsiteIntakeError("Invalid enquiry details.")
    return _lead_payload(form.cleaned_data, data)


def _lead_payload(cleaned, attribution):
    return {
        "contact": {key: str(cleaned[key]) for key in CONTACT_FIELDS if cleaned.get(key) is not None},
        "attribution": attribution_from(attribution),
    }


def enabled(provider, config):
    if provider == Provider.FACEBOOK_LEADS:
        return config.facebook_leads_enabled and all(
            (settings.META_APP_SECRET, settings.META_VERIFY_TOKEN, settings.META_PAGE_ACCESS_TOKEN)
        )
    if provider == Provider.WHATSAPP:
        return all((settings.WHATSAPP_APP_SECRET, settings.WHATSAPP_VERIFY_TOKEN, settings.WHATSAPP_PHONE_NUMBER_ID))
    if provider == Provider.WEBSITE:
        return config.website_enabled
    return bool(getattr(settings, f"INBOUND_{provider.upper()}_SECRET", ""))


def receive(provider, external_event_id, payload, *, defer=False):
    config = IntegrationSettings.current()
    if not enabled(provider, config):
        raise WebsiteIntakeError("This intake integration is turned off or missing credentials.")
    event, _ = services.record_inbound(
        provider,
        external_event_id,
        payload,
        intake_branch_id=config.website_intake_branch_id,
    )
    if not defer and event.status == InboundEvent.Status.RECEIVED:
        event = process_event(event.pk)
    return event


def _lead_for(event):
    if event.lead_id is None:
        raise WebsiteIntakeError(event.error or "The enquiry could not be filed.")
    return event.lead


def intake_website(data, *, event_id=None, attribution=None):
    return _lead_for(
        receive(Provider.WEBSITE, f"form:{event_id or uuid.uuid4().hex}", _lead_payload(data, attribution or {}))
    )


def intake_meta(leadgen_id):
    if not facebook_leads.valid_lead_id(leadgen_id):
        raise WebsiteIntakeError("The Meta lead ID is invalid.")
    return _lead_for(receive(Provider.FACEBOOK_LEADS, f"leadgen:{leadgen_id}", {"leadgen_id": leadgen_id}))


def _contact_and_attribution(event):
    payload = event.payload
    if event.provider == Provider.FACEBOOK_LEADS:
        raw = facebook_leads.fetch_lead(payload["leadgen_id"])
        fields = facebook_leads.parse_lead_fields(raw)
        attribution = attribution_from(payload) | attribution_from(raw) | attribution_from(fields)
    elif event.provider == Provider.WHATSAPP:
        sender = payload.get("from")
        if not isinstance(sender, str) or not re.fullmatch(r"[0-9]{8,15}", sender):
            raise WebsiteIntakeError("Invalid WhatsApp sender.")
        fields = {
            "name": payload.get("name") or "WhatsApp enquiry",
            "phone": f"+{sender}",
            "message": payload.get("text", "")[:1000],
        }
        attribution = attribution_from(payload.get("attribution", {}))
    else:
        fields = payload["contact"]
        attribution = attribution_from(payload["attribution"])
    form = InboundEnquiryForm(fields)
    if not form.is_valid():
        raise WebsiteIntakeError("Invalid enquiry details.")
    return form.cleaned_data, attribution


def _apply(event):
    config = IntegrationSettings.current()
    if not enabled(event.provider, config):
        raise WebsiteIntakeError("This intake integration is turned off or missing credentials.")
    if event.provider == Provider.WHATSAPP and event.payload.get("kind") == "status":
        communications.record_receipt(event)
        record_event(None, "inbound.delivery_processed", target=event, branch=event.intake_branch)
        return
    branch = event.intake_branch or config.website_intake_branch
    if branch is None or not branch.is_active:
        raise WebsiteIntakeError("An active intake branch is required.")
    data, event.attribution = _contact_and_attribution(event)
    # Serialize automated identity matching and assignment with the shared round-robin cursor.
    config = IntegrationSettings.objects.select_for_update().get(pk=config.pk)
    if not enabled(event.provider, config):
        raise WebsiteIntakeError("This intake integration is turned off or missing credentials.")
    event.intake_branch = branch
    customer = services.match_intake_customer(data, branch)
    is_whatsapp = event.provider == Provider.WHATSAPP
    followup_purpose = f"Follow up on {event.get_provider_display()} enquiry"
    lead = None
    if is_whatsapp and customer:
        lead = (
            customer.leads.select_for_update()
            .filter(branch=branch, status=Lead.Status.OPEN)
            .order_by("-last_activity_at", "-id")
            .first()
        )
        if lead and not visible_branches(lead.assigned_to).filter(pk=branch.pk).exists():
            lead = None
    created_lead = lead is None
    followup_id = None
    if created_lead:
        source, channel = SOURCES[event.provider]
        if event.provider != Provider.WHATSAPP and not data["phone"]:
            channel = Channel.EMAIL
        lead = services._intake_lead(
            data,
            branch,
            customer=customer,
            settings_row=config,
            source=source,
            channel=channel,
            followup_purpose=followup_purpose,
        )
        followup_id = lead.followups.values_list("pk", flat=True).first()
    elif not lead.followups.exists():
        followup = schedule_in_transaction(
            services._fake_request(lead.assigned_to),
            lead,
            due_at=default_due(),
            channel=Channel.WHATSAPP,
            purpose=followup_purpose,
        )
        followup_id = followup.pk
    if is_whatsapp:
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.CONTACT,
            body=event.payload.get("text", ""),
            data={"channel": "WhatsApp (incoming)", "inbound_event_id": event.pk},
        )
        now = timezone.now()
        lead.last_activity_at = now
        lead.save(update_fields=["last_activity_at", "updated_at"])
    event.lead = lead
    if created_lead:
        attribute_event(lead, event)
    communications.record_received(event, lead, data)
    record_event(
        None,
        "inbound.lead_processed",
        target=event,
        branch=branch,
        changes={
            "provider": event.provider,
            "customer_id": lead.customer_id,
            "customer_created": customer is None,
            "lead_id": lead.pk,
            "lead_created": created_lead,
            "assignee_id": lead.assigned_to_id,
            "first_followup_id": followup_id,
            "contact_recorded": is_whatsapp,
        },
    )


@transaction.atomic
def process_event(event_id, *, retry_failed=False, request=None):
    event = InboundEvent.objects.select_for_update().defer("payload").get(pk=event_id, provider__in=LEAD_PROVIDERS)
    if retry_failed and event.status == InboundEvent.Status.FAILED:
        record_event(request, "inbound.lead_retried", target=event, branch=event.intake_branch)
        # Meta's Graph read runs in the worker, which has the network access it needs.
        if event.provider == Provider.FACEBOOK_LEADS:
            event.status = InboundEvent.Status.RECEIVED
            event.error = ""
            event.processed_at = None
            event.attempts = 0
            event.next_attempt_at = timezone.now()
            event.save(update_fields=["status", "error", "processed_at", "attempts", "next_attempt_at"])
            return event
    elif event.status != InboundEvent.Status.RECEIVED or retry_failed:
        return event
    if not retry_failed and event.next_attempt_at > timezone.now():
        return event
    try:
        with transaction.atomic():
            _apply(event)
            event.status = InboundEvent.Status.PROCESSED
            event.error = ""
            event.processed_at = timezone.now()
            if event.lead_id:
                event.payload = {}
            event.save(
                update_fields=["status", "error", "processed_at", "payload", "lead", "intake_branch", "attribution"]
            )
    except Exception as exc:  # noqa: BLE001 - durable recovery after rollback of all CRM writes
        event.refresh_from_db(fields=["attempts", "intake_branch"])
        event.attempts += 1
        retry = isinstance(exc, RetryableInboundError) and event.attempts < 5
        event.status = InboundEvent.Status.RECEIVED if retry else InboundEvent.Status.FAILED
        if retry:
            event.next_attempt_at = timezone.now() + timezone.timedelta(minutes=2 ** (event.attempts - 1))
        event.error = (
            str(exc)
            if isinstance(exc, (WebsiteIntakeError, RetryableInboundError))
            else "Processing failed. Check intake and provider configuration before retrying."
        )
        event.processed_at = None if retry else timezone.now()
        event.save(update_fields=["status", "error", "processed_at", "attempts", "next_attempt_at"])
        record_event(
            None,
            "inbound.retry_scheduled" if retry else "inbound.lead_failed",
            target=event,
            branch=event.intake_branch,
        )
    return event
