from django.urls import path

from . import views

app_name = "followups"

urlpatterns = [
    path("", views.followup_list, name="list"),
    path("enquiry/<int:lead_pk>/schedule/", views.schedule, name="schedule"),
    path("enquiry/<int:lead_pk>/contact/", views.record_contact, name="contact"),
    path("enquiry/<int:lead_pk>/<int:followup_pk>/done/", views.mark_done, name="mark_done"),
    path("enquiry/<int:lead_pk>/cancel/", views.cancel, name="cancel"),
]
