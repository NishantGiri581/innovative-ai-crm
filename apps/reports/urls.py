from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.owner_dashboard, name="dashboard"),
    path("export/enquiries.csv", views.export_enquiries, name="export_enquiries"),
    path("export/sales.csv", views.export_sales, name="export_sales"),
]
