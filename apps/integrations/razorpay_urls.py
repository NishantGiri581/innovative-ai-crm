from django.urls import path

from . import views

app_name = "razorpay_webhook"

# Mounted at /public/razorpay/webhook/ in config/urls.py. No authentication — see
# views.razorpay_webhook (the X-Razorpay-Signature check stands in for it).
urlpatterns = [
    path("", views.razorpay_webhook, name="webhook"),
]
