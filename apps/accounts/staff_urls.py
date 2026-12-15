from django.urls import path

from . import views

app_name = "staff"

urlpatterns = [
    path("", views.staff_list, name="list"),
    path("new/", views.staff_create, name="create"),
    path("<int:pk>/", views.staff_detail, name="detail"),
    path("<int:pk>/edit/", views.staff_update, name="update"),
    path("<int:pk>/reset-password/", views.staff_reset_password, name="reset_password"),
    path("<int:pk>/remove/", views.staff_remove, name="remove"),
    path("<int:pk>/request-removal/", views.staff_removal_request, name="request_removal"),
    path("removal-requests/<int:pk>/decide/", views.staff_removal_decide, name="removal_decide"),
]
