# optionchain/urls.py
from django.urls import path
from . import views

app_name = "optionchain"

urlpatterns = [
    path("", views.option_chain, name="option_chain"),
    path("api/predictions/", views.predictions_api, name="predictions_api"),
]
