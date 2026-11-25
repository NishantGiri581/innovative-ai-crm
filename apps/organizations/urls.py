from django.contrib.auth.decorators import login_required
from django.urls import path

from . import views

app_name = "organizations"

urlpatterns = [
    path("business/", views.business_settings, name="business"),
    path("branches/", login_required(views.branch_list), name="branch_list"),
    path("branches/new/", views.branch_create, name="branch_create"),
    path("branches/<int:pk>/edit/", views.branch_update, name="branch_update"),
]
