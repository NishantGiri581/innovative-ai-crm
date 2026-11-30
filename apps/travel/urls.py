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
    path("enquiry/<int:pk>/itinerary/create/", views.itinerary_create, name="itinerary_create"),
    path("enquiry/<int:pk>/itinerary/new-revision/", views.itinerary_new_revision, name="itinerary_new_revision"),
    path("itinerary/<int:pk>/share/", views.itinerary_share, name="itinerary_share"),
    path("itinerary/<int:pk>/finalize/", views.itinerary_finalize, name="itinerary_finalize"),
    path("itinerary/<int:pk>/day/save/", views.itinerary_day_save, name="itinerary_day_save"),
    path("enquiry/<int:pk>/confirm-booking/", views.confirm_booking, name="confirm_booking"),
    path("enquiry/<int:pk>/complete-trip/", views.complete_trip, name="complete_trip"),
    path("enquiry/<int:pk>/cancel-booking/", views.cancel_booking, name="cancel_booking"),
]
