from django.urls import path

from . import views

app_name = "public_intake"

# Mounted at /public/enquiry/ in config/urls.py. No authentication — see views.website_enquiry.
urlpatterns = [
    path("", views.website_enquiry, name="website_enquiry"),
]
