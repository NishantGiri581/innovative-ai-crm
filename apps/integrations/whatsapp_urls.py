from django.urls import path

from . import views

app_name = "whatsapp_webhook"

# Mounted at /public/whatsapp/webhook/ in config/urls.py. No authentication — see
# views.whatsapp_webhook (Meta's signature + verify-token checks stand in for it).
urlpatterns = [
    path("", views.whatsapp_webhook, name="webhook"),
]
