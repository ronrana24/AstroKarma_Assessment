from django.urls import path
from rest_framework.authtoken.views import obtain_auth_token

from . import views

urlpatterns = [
    path("auth/register/", views.RegisterView.as_view(), name="register"),
    path("auth/token/", obtain_auth_token, name="obtain-token"),
    path("wallet/", views.WalletView.as_view(), name="wallet"),
    path("wallet/recharge/", views.RechargeInitiateView.as_view(), name="recharge-initiate"),
    path(
        "wallet/recharge/callback/",
        views.RechargeCallbackView.as_view(),
        name="recharge-callback",
    ),
    path("sessions/", views.SessionListCreateView.as_view(), name="session-list-create"),
    path("sessions/<int:pk>/", views.SessionDetailView.as_view(), name="session-detail"),
    path("sessions/<int:pk>/assign/", views.SessionAssignView.as_view(), name="session-assign"),
    path("sessions/<int:pk>/accept/", views.SessionAcceptView.as_view(), name="session-accept"),
    path("sessions/<int:pk>/start/", views.SessionStartView.as_view(), name="session-start"),
    path("sessions/<int:pk>/bill/", views.SessionBillView.as_view(), name="session-bill"),
    path("sessions/<int:pk>/end/", views.SessionEndView.as_view(), name="session-end"),
]
