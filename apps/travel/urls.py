from django.urls import path

from . import views

app_name = "travel"

urlpatterns = [
    path("destinations/", views.destination_list, name="destination_list"),
    path("destinations/create/", views.destination_create, name="destination_create"),
    path("packages/", views.package_list, name="package_list"),
    path("packages/create/", views.package_create, name="package_create"),
    path("enquiry/<int:pk>/confirm-booking/", views.confirm_booking, name="confirm_booking"),
    path("enquiry/<int:pk>/complete-trip/", views.complete_trip, name="complete_trip"),
    path("enquiry/<int:pk>/cancel-booking/", views.cancel_booking, name="cancel_booking"),
]
