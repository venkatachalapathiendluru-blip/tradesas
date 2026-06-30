from django.urls import path
from . import views

app_name = "copytrade"

urlpatterns = [
    path("", views.leaderboard, name="leaderboard"),
    path("my-copies/", views.my_copies, name="my_copies"),
    path("subscribe/<int:leader_id>/", views.subscribe, name="subscribe"),
    path("unsubscribe/<int:sub_id>/", views.unsubscribe, name="unsubscribe"),
]
