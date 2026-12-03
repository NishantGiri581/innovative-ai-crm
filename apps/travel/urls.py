from django.urls import path

from . import manual_services, views

app_name = "travel"

urlpatterns = [
    path("destinations/", views.destination_list, name="destination_list"),
    path("destinations/create/", views.destination_create, name="destination_create"),
    path("packages/", views.package_list, name="package_list"),
    path("packages/create/", views.package_create, name="package_create"),
    path("suppliers/", views.supplier_list, name="supplier_list"),
    path("suppliers/create/", views.supplier_create, name="supplier_create"),
    path("suppliers/<int:pk>/edit/", views.supplier_edit, name="supplier_edit"),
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
    path("enquiry/<int:pk>/quotations/create/", views.quotation_create, name="quotation_create"),
    path("quotations/<int:pk>/edit/", views.quotation_edit, name="quotation_edit"),
    path("quotations/<int:pk>/costing/", views.quotation_costing, name="quotation_costing"),
    path("quotations/<int:pk>/costs/add/", views.quotation_cost_add, name="quotation_cost_add"),
    path("quotation-costs/<int:pk>/remove/", views.quotation_cost_remove, name="quotation_cost_remove"),
    path("quotations/<int:pk>/apply-costing/", views.quotation_apply_costing, name="quotation_apply_costing"),
    path("enquiry/<int:pk>/quotations/new-revision/", views.quotation_new_revision, name="quotation_new_revision"),
    path("quotations/<int:pk>/share/", views.quotation_share, name="quotation_share"),
    path("quotations/<int:pk>/accept/", views.quotation_accept, name="quotation_accept"),
    path("quotations/<int:pk>/reject/", views.quotation_reject, name="quotation_reject"),
    path("quotations/<int:pk>/expire/", views.quotation_expire, name="quotation_expire"),
    path("enquiry/<int:pk>/confirm-booking/", views.confirm_booking, name="confirm_booking"),
    path("enquiry/<int:pk>/complete-trip/", views.complete_trip, name="complete_trip"),
    path("enquiry/<int:pk>/cancel-booking/", views.cancel_booking, name="cancel_booking"),
    path("enquiry/<int:pk>/hotels/add/", views.hotel_add, name="hotel_add"),
    path("hotels/<int:pk>/edit/", views.hotel_edit, name="hotel_edit"),
    path("enquiry/<int:pk>/services/<str:kind>/add/", manual_services.add_service, name="service_add"),
    path("services/<int:pk>/edit/", manual_services.edit_service, name="service_edit"),
]
