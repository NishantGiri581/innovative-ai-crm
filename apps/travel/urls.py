from django.urls import path

from . import views

app_name = "travel"

urlpatterns = [
    path("enquiry/<int:pk>/confirm-booking/", views.confirm_booking, name="confirm_booking"),
    path("enquiry/<int:pk>/complete-trip/", views.complete_trip, name="complete_trip"),
    path("enquiry/<int:pk>/cancel-booking/", views.cancel_booking, name="cancel_booking"),
    path("enquiry/<int:pk>/hotels/add/", views.hotel_add, name="hotel_add"),
    path("hotels/<int:pk>/edit/", views.hotel_edit, name="hotel_edit"),
]
