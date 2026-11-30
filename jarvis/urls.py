from django.urls import path

from jarvis import views

app_name = "jarvis"

urlpatterns = [
    path("", views.chat, name="chat"),
    path("ask/", views.ask_api, name="ask"),
]
