from django.urls import path
from . import views

urlpatterns = [
    path("", views.sign_in, name="login"),
    path("logout/", views.sign_out, name="logout"),
    path("accounts/", views.accounts, name="accounts"),
    path("transfers/", views.transfer, name="transfer"),
    path("withdrawals/", views.withdrawal_options, name="withdrawal-options"),
    path("profile/", views.update_profile, name="profile"),
    path("cards/pin/", views.set_card_pin, name="set-card-pin"),
    path("atm/", views.atm, name="atm"),
    path("office/withdrawal/", views.office_withdrawal, name="office-withdrawal"),
]
