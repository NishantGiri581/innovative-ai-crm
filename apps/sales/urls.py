from django.urls import path

from . import views

app_name = "sales"

urlpatterns = [
    path("enquiry/<int:pk>/won/", views.close_won, name="close_won"),
    path("enquiry/<int:pk>/lost/", views.close_lost, name="close_lost"),
    path("enquiry/<int:pk>/reopen/", views.reopen, name="reopen"),
    path("deal/<int:deal_pk>/payments/add/", views.add_payment, name="add_payment"),
    path("payments/<int:payment_pk>/void/", views.void_payment, name="void_payment"),
    path("deal/<int:deal_pk>/cancel/", views.cancel_sale, name="cancel_sale"),
    path("deal/<int:deal_pk>/amount/", views.correct_amount, name="correct_amount"),
]
