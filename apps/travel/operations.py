"""Permission-scoped operations board for confirmed travel bookings."""

from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.sales.models import Deal
from apps.sales.selectors import deals_for, with_balance

from .models import HotelReservation, ManualTravelService, TravelBooking


@login_required
@require_GET
def board(request):
    today = timezone.localdate()
    days = request.GET.get("days", "30")
    if days not in {"7", "30", "90"}:
        days = "30"
    end = today + timedelta(days=int(days))
    qs = with_balance(
        deals_for(request.user).filter(
            status=Deal.Status.ACTIVE,
            booking__status=TravelBooking.Status.CONFIRMED,
            booking__trip_start__range=(today, end),
            lead__pipeline__preset="travel",
        )
    ).select_related("customer", "branch", "assigned_to", "lead", "lead__assigned_to", "booking")
    qs = qs.prefetch_related("booking__hotel_reservations", "lead__manual_travel_services").order_by(
        "booking__trip_start", "pk"
    )
    query = request.GET.get("q", "").strip()[:100]
    if query:
        qs = qs.filter(
            Q(customer__name__icontains=query)
            | Q(booking__destination__icontains=query)
            | Q(booking__reference__icontains=query)
        )

    trip_count = qs.count()
    pending_total = qs.aggregate(total=Sum("pending"))["total"] or 0
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    rows = list(page.object_list)
    for deal in rows:
        hotels = list(deal.booking.hotel_reservations.all())
        services = list(deal.lead.manual_travel_services.all())
        deal.hotel_summary = (
            f"{sum(h.status == HotelReservation.Status.CONFIRMED for h in hotels)} / {len(hotels)} confirmed"
            if hotels
            else "No hotel recorded"
        )
        deal.service_summary = (
            f"{sum(s.status == ManualTravelService.Status.CONFIRMED for s in services)} / {len(services)} confirmed"
            if services
            else "No services recorded"
        )
        deal.hotel_attention = any(
            h.status in {HotelReservation.Status.REQUESTED, HotelReservation.Status.PENDING} for h in hotels
        )
        deal.service_attention = any(
            s.status in {ManualTravelService.Status.DRAFT, ManualTravelService.Status.REQUESTED} for s in services
        )

    return render(
        request,
        "travel/operations.html",
        {
            "page": page,
            "days": days,
            "query": query,
            "trip_count": trip_count,
            "pending_total": pending_total,
            "start": today,
            "end": end,
        },
    )
