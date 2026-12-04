from django.urls import path

from . import communication_views as views

app_name = "communications"
urlpatterns = [
    path("", views.index, name="list"),
    path("<int:lead_id>/", views.detail, name="detail"),
    path("<int:lead_id>/action/", views.action, name="action"),
    path("<int:lead_id>/attachment/<int:pk>/", views.attachment, name="attachment"),
]
