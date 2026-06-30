# optionchain/urls.py
from django.urls import path
from . import views

app_name = "optionchain"

urlpatterns = [
    path("", views.option_chain, name="option_chain"),
    path("api/predictions/", views.predictions_api, name="predictions_api"),
    path("api/oi-patterns/", views.oi_patterns_api, name="oi_patterns_api"),
]
