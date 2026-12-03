from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.accounts.permissions import manager_or_owner_required
from apps.audit.services import record_event
from apps.leads.models import Pipeline
from apps.leads.selectors import leads_for
from apps.sales.selectors import deals_for, with_balance

from . import selectors
from .csv_export import MAX_EXPORT_ROWS, stream_csv
from .forms import ReportFilterForm, day_bounds


def _filters(request):
    form = ReportFilterForm(request.GET or None, user=request.user)
    request.filters_invalid = form.is_bound and not form.is_valid()
    start, end = form.range()
    cd = form.cleaned_data if form.is_bound and form.is_valid() else {}
    return form, start, end, cd.get("branch"), cd.get("staff")


@manager_or_owner_required
def owner_dashboard(request):
    form, start, end, branch, staff = _filters(request)
    kw = {"branch": branch, "staff": staff}
    pipelines = Pipeline.objects.filter(is_active=True).order_by("-is_default", "name")
    travel_enabled = pipelines.filter(preset="travel").exists()
    context = {
        "form": form,
        "start": start,
        "end": end,
        "summary": selectors.summary(request.user, start, end, **kw),
        "by_branch": selectors.by_dimension(request.user, start, end, dimension="branch", **kw),
        "by_staff": selectors.by_dimension(request.user, start, end, dimension="assigned_to", **kw),
        "by_source": selectors.by_dimension(request.user, start, end, dimension="source", **kw),
        "funnels": [(p, selectors.stage_funnel(request.user, p, **kw)) for p in pipelines],
        "travel": selectors.travel_views(request.user, **kw) if travel_enabled else None,
        "query": request.GET.urlencode(),
    }
    return render(request, "reports/owner_dashboard.html", context)


def _audit_export(request, kind, count, start, end, branch, staff):
    record_event(
        request,
        f"export.{kind}",
        changes={
            "rows": [None, count],
            "range": [None, f"{start} – {end}"],
            "branch": [None, branch.name if branch else "all"],
            "staff": [None, str(staff) if staff else "all"],
        },
    )


@manager_or_owner_required
def export_enquiries(request):
    form, start, end, branch, staff = _filters(request)
    if request.filters_invalid:
        messages.error(request, "Fix the report filters before exporting.")
        return redirect(f"{reverse('reports:dashboard')}?{request.GET.urlencode()}")
    lo, hi = day_bounds(start, end)
    qs = selectors._filtered(leads_for(request.user), branch=branch, staff=staff).filter(
        created_at__gte=lo, created_at__lt=hi
    )
    count = qs.count()
    if count > MAX_EXPORT_ROWS:
        messages.error(request, f"Too many rows ({count}). Narrow the date range (max {MAX_EXPORT_ROWS:,}).")
        return redirect("reports:dashboard")
    _audit_export(request, "enquiries", count, start, end, branch, staff)
    qs = qs.select_related(
        "customer", "pipeline", "stage", "branch", "assigned_to", "travel", "travel_cancellation"
    ).order_by("created_at")
    header = [
        "Enquiry ID",
        "Created",
        "Customer",
        "Phone",
        "City",
        "Pipeline",
        "Stage",
        "Status",
        "Source",
        "Looking for",
        "Expected value",
        "Branch",
        "Assigned to",
        "Destination",
        "Travel start",
        "Travellers",
        "Quoted amount",
        "Quote currency",
        "Last activity",
        "Travel cancellation date",
    ]

    def rows():
        for lead in qs.iterator(chunk_size=1000):
            travel = getattr(lead, "travel", None)
            cancellation = getattr(lead, "travel_cancellation", None)
            yield [
                lead.pk,
                timezone.localtime(lead.created_at).strftime("%Y-%m-%d %H:%M"),
                lead.customer.name,
                lead.customer.phone,
                lead.customer.city,
                lead.pipeline.name,
                lead.stage.name,
                lead.get_status_display(),
                lead.get_source_display(),
                lead.requirement,
                lead.expected_value,
                lead.branch.name,
                str(lead.assigned_to),
                travel.destination if travel else "",
                travel.travel_start if travel else "",
                travel.travellers if travel else "",
                travel.quoted_amount if travel else "",
                travel.quote_currency if travel and travel.quoted_amount is not None else "",
                timezone.localtime(lead.last_activity_at).strftime("%Y-%m-%d %H:%M"),
                timezone.localdate(cancellation.cancelled_at) if cancellation else "",
            ]

    return stream_csv("enquiries", header, rows())


@manager_or_owner_required
def export_sales(request):
    form, start, end, branch, staff = _filters(request)
    if request.filters_invalid:
        messages.error(request, "Fix the report filters before exporting.")
        return redirect(f"{reverse('reports:dashboard')}?{request.GET.urlencode()}")
    qs = selectors._filtered(deals_for(request.user), branch=branch, staff=staff).filter(
        won_on__gte=start, won_on__lte=end
    )
    count = qs.count()
    if count > MAX_EXPORT_ROWS:
        messages.error(request, f"Too many rows ({count}). Narrow the date range.")
        return redirect("reports:dashboard")
    _audit_export(request, "sales", count, start, end, branch, staff)
    qs = with_balance(qs).select_related("customer", "branch", "assigned_to", "lead__pipeline").order_by("won_on")
    header = [
        "Deal ID",
        "Sale date",
        "Customer",
        "Phone",
        "Pipeline",
        "Amount",
        "Received",
        "Pending",
        "Status",
        "Branch",
        "Credited to",
        "Booking reference",
        "Trip start",
        "Refunded",
        "Net received",
    ]

    def rows():
        from apps.travel.models import TravelBooking

        bookings = dict(TravelBooking.objects.filter(deal__in=qs.values("pk")).values_list("deal_id", "reference"))
        starts = dict(TravelBooking.objects.filter(deal__in=qs.values("pk")).values_list("deal_id", "trip_start"))
        for d in qs.iterator(chunk_size=1000):
            yield [
                d.pk,
                d.won_on,
                d.customer.name,
                d.customer.phone,
                d.lead.pipeline.name,
                d.amount,
                d.received,
                d.pending,
                d.get_status_display(),
                d.branch.name,
                str(d.assigned_to),
                bookings.get(d.pk, ""),
                starts.get(d.pk, ""),
                d.refunded,
                d.net_received,
            ]

    return stream_csv("sales", header, rows())
