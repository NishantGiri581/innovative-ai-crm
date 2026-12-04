from django.urls import include, path

from apps.accounts.views import dashboard
from apps.integrations.views import inbound_relay
from config.health import healthz

urlpatterns = [
    path("", dashboard, name="dashboard"),
    path("healthz", healthz, name="healthz"),
    path("accounts/", include("apps.accounts.urls")),
    path("customers/", include("apps.customers.urls")),
    path("enquiries/", include("apps.leads.urls")),
    path("followups/", include("apps.followups.urls")),
    path("sales/", include("apps.sales.urls")),
    path("travel/", include("apps.travel.urls")),
    path("reports/", include("apps.reports.urls")),
    path("imports/", include("apps.imports.urls")),
    path("assistant/", include("apps.assistant.urls")),
    path("staff/", include("apps.accounts.staff_urls")),
    path("settings/", include("apps.organizations.urls")),
    path("audit/", include("apps.audit.urls")),
    path("integrations/", include("apps.integrations.urls")),
    path("communications/", include("apps.integrations.communication_urls")),
    path("marketing/", include("apps.marketing.urls")),
    path("public/enquiry/", include("apps.integrations.public_urls")),
    path("public/inbound/<str:provider>/", inbound_relay, name="inbound_relay"),
    path("public/whatsapp/webhook/", include("apps.integrations.whatsapp_urls")),
    path("public/facebook/webhook/", include("apps.integrations.facebook_urls")),
    path("public/razorpay/webhook/", include("apps.integrations.razorpay_urls")),
]

handler403 = "apps.accounts.views.permission_denied"
handler404 = "apps.accounts.views.page_not_found"
