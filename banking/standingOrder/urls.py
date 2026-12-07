from django.urls import path

from . import views

urlpatterns = [
    path("", views.create_standing_order, name="standing-order-create"),
]
