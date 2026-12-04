from django.urls import path

from . import views

app_name = "marketing"
urlpatterns = [
    path("", views.index, name="index"),
    path("campaign/add/", views.campaign_edit, name="campaign_create"),
    path("campaign/<int:pk>/", views.campaign_detail, name="campaign"),
    path("campaign/<int:pk>/edit/", views.campaign_edit, name="campaign_edit"),
    path("campaign/<int:pk>/draft/", views.draft_create, name="draft"),
    path("campaign/<int:pk>/draft/<int:draft_id>/approve/", views.draft_approve, name="draft_approve"),
    path("workflow/<int:pk>/", views.policy, name="policy"),
    path("consent/<int:pk>/", views.consent, name="consent"),
    path("enquiry/<int:pk>/", views.lead, name="lead"),
]
