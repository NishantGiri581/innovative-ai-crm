from django.urls import path

from . import views

app_name = "travel"

urlpatterns = [
    path("destinations/", views.destination_list, name="destination_list"),
    path("destinations/create/", views.destination_create, name="destination_create"),
    path("packages/", views.package_list, name="package_list"),
    path("packages/create/", views.package_create, name="package_create"),
    path("departures/", views.departure_list, name="departure_list"),
    path("departures/create/", views.departure_create, name="departure_create"),
    path("group-tours/create/", views.group_tour_create, name="group_tour_create"),
    path("group-tours/<int:pk>/confirm/", views.group_tour_confirm, name="group_tour_confirm"),
    path("group-tours/<int:pk>/complete/", views.group_tour_complete, name="group_tour_complete"),
    path("enquiry/<int:pk>/confirm-booking/", views.confirm_booking, name="confirm_booking"),
    path("enquiry/<int:pk>/complete-trip/", views.complete_trip, name="complete_trip"),
    path("enquiry/<int:pk>/cancel-booking/", views.cancel_booking, name="cancel_booking"),
]
