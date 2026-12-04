from django.urls import path

from . import accounting_views, views

app_name = "integrations"

# Mounted under /integrations/ (owner-only screens) in config/urls.py.
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("queue-health/", views.queue_health, name="queue_health"),
    path("queue-health/<int:pk>/review/", views.queue_reconcile, name="queue_reconcile"),
    path("settings/", views.settings_update, name="settings_update"),
    path("accounting/", accounting_views.dashboard, name="accounting"),
    path("accounting/settings/<str:provider>/", accounting_views.settings_view, name="accounting_settings"),
    path("accounting/invoices/<int:invoice_id>/<str:provider>/", accounting_views.queue, name="accounting_queue"),
    path("accounting/exports/<int:pk>/xml/", accounting_views.download, name="accounting_xml"),
    path("accounting/exports/<int:pk>/import/", accounting_views.import_voucher, name="accounting_import"),
    path("outbox/<int:pk>/retry/", views.outbox_retry, name="outbox_retry"),
    path("inbox/razorpay/<int:pk>/retry/", views.inbound_retry, name="inbound_retry"),
    path("inbox/leads/<int:pk>/retry/", views.inbound_lead_retry, name="inbound_lead_retry"),
    path("payment-links/<int:pk>/release/", views.payment_link_release, name="payment_link_release"),
    path("payment-links/<int:pk>/attach/", views.payment_link_attach, name="payment_link_attach"),
    path("enquiries/<int:lead_id>/payment-link/", views.payment_link, name="payment_link"),
    # Not owner-only: scoped to whoever can already see the lead (leads_for), like the rest of the
    # enquiry pages. Linked from the lead detail page, not from the owner-only screens above.
    path("enquiries/<int:lead_id>/quotation.pdf", views.quotation_pdf, name="quotation_pdf"),
    path("enquiries/<int:lead_id>/quotation/email/", views.email_quotation, name="email_quotation"),
]
