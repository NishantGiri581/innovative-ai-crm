from django.urls import path

from . import views

app_name = "facebook_leads_webhook"

# Mounted at /public/facebook/webhook/ in config/urls.py. No authentication — see
# views.facebook_leads_webhook (Meta's signature + verify-token checks stand in for it).
urlpatterns = [
    path("", views.facebook_leads_webhook, name="webhook"),
]
