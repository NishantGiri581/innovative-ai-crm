from __future__ import annotations

from django.db import transaction

from apps.audit.services import record_event
from apps.leads.models import Activity, Stage
from apps.leads.services import LeadActionError, _lock_open_lead, _touch

from .models import TravelEnquiry

QUOTE_STAGE_KEY = "quote_shared"


def record_quote(request, scoped_qs, lead_id: int, *, amount, currency, shared_on) -> TravelEnquiry:
    """Save the quote on a travel enquiry and move the lead to "Quote Shared" if it is earlier in the pipeline."""
    with transaction.atomic():
        lead = _lock_open_lead(scoped_qs, lead_id)
        if not lead.pipeline.is_travel:
            raise LeadActionError("Quotes are recorded on Tour & Travel enquiries only.")
        travel = TravelEnquiry.objects.select_for_update().filter(lead=lead).first()
        if travel is None:
            raise LeadActionError("Add the travel details first.")
        previous = (travel.quoted_amount, travel.quote_currency, travel.quote_shared_on)
        travel.quoted_amount = amount
        travel.quote_currency = currency
        travel.quote_shared_on = shared_on
        travel.save(update_fields=["quoted_amount", "quote_currency", "quote_shared_on", "updated_at"])

        moved_to = None
        quote_stage = Stage.objects.filter(
            pipeline=lead.pipeline, key=QUOTE_STAGE_KEY, kind=Stage.Kind.OPEN, is_active=True
        ).first()
        if quote_stage and lead.stage.position < quote_stage.position:
            lead.stage = quote_stage
            moved_to = quote_stage.name
        _touch(lead)
        lead.save(update_fields=["stage", "last_activity_at", "updated_at"])

        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.QUOTE,
            actor=request.user,
            data={"amount": str(amount), "currency": currency, "shared_on": str(shared_on), "stage": moved_to},
        )
        record_event(
            request,
            "travel.quote_recorded",
            target=lead,
            branch=lead.branch,
            changes={
                "quoted_amount": [str(previous[0]) if previous[0] is not None else None, str(amount)],
                "quote_currency": [previous[1] if previous[0] is not None else None, currency],
                "quote_shared_on": [str(previous[2]) if previous[2] else None, str(shared_on)],
            },
        )
    return travel
