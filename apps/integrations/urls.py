from django.urls import path

from . import views

app_name = "integrations"

# Mounted under /integrations/ (owner-only screens) in config/urls.py.
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("settings/", views.settings_update, name="settings_update"),
    path("outbox/<int:pk>/retry/", views.outbox_retry, name="outbox_retry"),
]
