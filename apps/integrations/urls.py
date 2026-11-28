from django.urls import path

from . import views

app_name = "integrations"

# Mounted under /integrations/ (owner-only screens) in config/urls.py.
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("settings/", views.settings_update, name="settings_update"),
    path("outbox/<int:pk>/retry/", views.outbox_retry, name="outbox_retry"),
    # Not owner-only: scoped to whoever can already see the lead (leads_for), like the rest of the
    # enquiry pages. Linked from the lead detail page, not from the owner-only screens above.
    path("enquiries/<int:lead_id>/quotation.pdf", views.quotation_pdf, name="quotation_pdf"),
    path("enquiries/<int:lead_id>/quotation/email/", views.email_quotation, name="email_quotation"),
]
