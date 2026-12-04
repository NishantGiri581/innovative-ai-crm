"""Local consent, attribution, scoring, segmentation and campaign analytics."""

from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Window
from django.db.models.functions import Lower, Trim
from django.db.models.functions.window import RowNumber
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.accounts.permissions import is_manager, is_owner, visible_branches
from apps.audit.services import record_event
from apps.customers.selectors import customers_owned_by
from apps.leads.models import Activity, Lead
from apps.leads.selectors import leads_for
from apps.sales.models import Deal
from apps.travel.models import TravelBooking

from .models import Attribution, Channel, Consent, LeadScore, Suppression


def normalize_code(value):
    return value.strip().lower()[:200]


def _address(customer, channel):
    return customer.email.strip().lower() if channel == Channel.EMAIL else customer.phone


@transaction.atomic
def set_consent(request, customer_id, channel, action, evidence):
    user = request.user
    if not (is_owner(user) or is_manager(user)):
        raise PermissionDenied
    if action == "reinstate" and not is_owner(user):
        raise PermissionDenied
    if action not in {"grant", "revoke", "reinstate"} or channel not in Channel.values:
        raise ValueError("Choose a valid action and channel.")
    evidence = evidence.strip()
    if not evidence or len(evidence) > 300:
        raise ValueError("Record how the customer communicated their choice.")
    customer = get_object_or_404(customers_owned_by(user).select_for_update(), pk=customer_id)
    address = _address(customer, channel)
    if not address:
        raise ValueError("This customer has no address for the selected channel.")

    # Serialize opt-in and opt-out for the same normalized destination, including duplicates in other branches.
    state, _ = Suppression.objects.select_for_update().get_or_create(channel=channel, address=address)
    now = timezone.now()
    if action == "revoke":
        state.blocked = True
        state.blocked_at = now
        state.save(update_fields=["blocked", "blocked_at"])
    elif state.blocked and action == "grant":
        raise ValueError("This address is suppressed. An owner must verify a fresh opt-in to reinstate it.")
    elif action == "reinstate":
        if not state.blocked:
            raise ValueError("This address is not suppressed. Use the regular opt-in action.")
        state.blocked = False
        state.save(update_fields=["blocked"])
    decision = Consent.objects.create(
        customer=customer,
        channel=channel,
        address=address,
        granted=action != "revoke",
        evidence=evidence,
        recorded_by=user,
        recorded_at=now,
    )
    record_event(
        request,
        "marketing.consent_recorded",
        target=decision,
        branch=customer.branch,
        changes={"customer_id": customer.pk, "channel": channel, "action": action},
    )
    return decision


def campaign_leads(campaign):
    return Lead.objects.filter(
        branch=campaign.branch,
        marketing_attribution__branch=campaign.branch,
        marketing_attribution__campaign_code=campaign.code,
    )


def campaign_audience(campaign, user, channel, *, minimum_score=None, source="", city="", lead_status=""):
    customers = customers_owned_by(user).filter(branch=campaign.branch)
    if channel not in Channel.values or not visible_branches(user).filter(pk=campaign.branch_id).exists():
        return customers.none()
    leads = leads_for(user).filter(pk__in=campaign_leads(campaign).values("pk"))
    if minimum_score is not None:
        leads = leads.filter(marketing_score__total__gte=minimum_score)
    if source:
        leads = leads.filter(marketing_attribution__source=source)
    if lead_status:
        leads = leads.filter(status=lead_status)
    if city:
        customers = customers.filter(city__iexact=city)
    destination = Lower(Trim("email")) if channel == Channel.EMAIL else F("phone")
    decisions = Consent.objects.filter(
        customer=OuterRef("pk"),
        channel=channel,
        address=OuterRef("marketing_address"),
    ).order_by("-id")
    customers = (
        customers.annotate(marketing_address=destination)
        .exclude(marketing_address="")
        .annotate(
            granted=Subquery(decisions.values("granted")[:1]),
            grant_time=Subquery(decisions.values("recorded_at")[:1]),
        )
    )
    blocked = Suppression.objects.filter(channel=channel, address=OuterRef("marketing_address")).filter(
        Q(blocked=True) | Q(blocked_at__gte=OuterRef("grant_time"))
    )
    return (
        customers.filter(granted=True)
        .filter(
            Exists(leads.filter(customer=OuterRef("pk"))),
            ~Exists(blocked),
        )
        .annotate(destination_rank=Window(RowNumber(), partition_by=destination, order_by=F("pk").asc()))
        .filter(destination_rank=1)
        .order_by("marketing_address", "pk")
    )


@transaction.atomic
def record_attribution(lead, *, campaign_code="", referral="", event=None, request=None):
    campaign_code = normalize_code(campaign_code)
    referral = referral.strip()[:200]
    if not campaign_code and not referral:
        return None
    lead = Lead.objects.select_for_update(of=("self",)).select_related("branch").get(pk=lead.pk)
    if event and event.intake_branch_id != lead.branch_id:
        return None
    attribution, created = Attribution.objects.get_or_create(
        lead=lead,
        defaults={
            "branch_id": lead.branch_id,
            "campaign_code": campaign_code,
            "referral": referral,
            "source": lead.source,
            "event": event,
        },
    )
    if created:
        record_event(
            request,
            "marketing.attributed",
            target=attribution,
            branch=lead.branch,
            changes={"lead_id": lead.pk, "inbound_event_id": event.pk if event else None},
        )
    return attribution


def attribute_event(lead, event):
    if event.intake_branch_id != lead.branch_id:
        return None
    fields = event.attribution
    return record_attribution(
        lead,
        campaign_code=fields.get("campaign_id") or fields.get("utm_campaign") or "",
        referral=fields.get("referral") or "",
        event=event,
    )


def _human_contact(lead):
    return Activity.objects.filter(lead=lead, kind=Activity.Kind.CONTACT, actor__isnull=False)


SCORE_RULES = {
    "contact_details": ("Contact details recorded", 20),
    "requirement": ("Enquiry requirement recorded", 15),
    "budget": ("Positive budget or expected value", 20),
    "trip_dates": ("Both travel dates recorded", 20),
    "attribution": ("Campaign or referral attribution recorded", 15),
    "staff_contact": ("Staff contact recorded", 10),
}


@transaction.atomic
def refresh_score(lead, *, now=None):
    now = now or timezone.now()
    lead = Lead.objects.select_for_update(of=("self",)).select_related("customer", "travel").get(pk=lead.pk)
    travel = getattr(lead, "travel", None)
    applied = {
        "contact_details": bool(lead.customer.phone or lead.customer.email),
        "requirement": bool(lead.requirement.strip()),
        "budget": (lead.expected_value or 0) > 0 or bool(travel and (travel.budget or 0) > 0),
        "trip_dates": bool(travel and travel.travel_start and travel.travel_end),
        "attribution": Attribution.objects.filter(lead=lead, branch_id=lead.branch_id).exists(),
        "staff_contact": _human_contact(lead).filter(created_at__lte=now).exists(),
    }
    breakdown = {key: weight if applied[key] else 0 for key, (_, weight) in SCORE_RULES.items()}
    total = sum(breakdown.values())
    score, created = LeadScore.objects.get_or_create(
        lead=lead,
        defaults={"total": total, "breakdown": breakdown, "rule_version": 1, "evaluated_at": now},
    )
    changed = created or score.breakdown != breakdown or score.rule_version != 1
    if not created:
        score.total, score.breakdown, score.rule_version, score.evaluated_at = total, breakdown, 1, now
        score.save(update_fields=["total", "breakdown", "rule_version", "evaluated_at"])
    if changed:
        record_event(
            None,
            "marketing.scored",
            target=score,
            branch=lead.branch,
            changes={"rule_version": 1, "total": total, "points": breakdown},
        )
    return score


def campaign_stats(campaign):
    leads = campaign_leads(campaign)
    booked = Q(
        deal__status=Deal.Status.ACTIVE,
        deal__branch_id=campaign.branch_id,
        deal__booking__status__in=[TravelBooking.Status.CONFIRMED, TravelBooking.Status.COMPLETED],
    )
    stats = leads.aggregate(leads=Count("pk"), bookings=Count("pk", filter=booked))
    for key, count in (("cost_per_lead", stats["leads"]), ("cost_per_booking", stats["bookings"])):
        stats[key] = (campaign.cost / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if count else None
    stats["sources"] = leads.order_by().values("marketing_attribution__source").annotate(count=Count("pk"))
    stats["referrals"] = (
        leads.exclude(marketing_attribution__referral="")
        .order_by()
        .values(
            "marketing_attribution__referral",
        )
        .annotate(count=Count("pk"))
        .order_by("-count", "marketing_attribution__referral")[:30]
    )
    return stats


def suggest_draft(campaign):
    """Use aggregate campaign context to choose local copy, without reading recipient data."""
    referred = campaign_leads(campaign).exclude(marketing_attribution__referral="").exists()
    opening = (
        "Hello, thank you for connecting with us through a referral."
        if referred
        else "Hello, we’re planning options for travellers who asked for updates."
    )
    return (
        f"{opening} If you’d like help with a trip, please share your preferred destination and dates. "
        "You can tell us if you’d prefer to stop receiving these updates."
    )
