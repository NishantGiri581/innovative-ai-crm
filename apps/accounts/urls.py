from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.CRMLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/change/", views.CRMPasswordChangeView.as_view(), name="password_change"),
    path("password/forgot/", views.forgot_password_request, name="password_reset_request"),
    path("password/forgot/verify/", views.forgot_password_verify, name="password_reset_verify"),
    path("password/pending-codes/", views.pending_reset_codes, name="password_reset_pending"),
    path("search/", views.workspace_search, name="workspace_search"),
]
