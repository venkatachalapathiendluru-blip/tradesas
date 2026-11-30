from django.urls import path

from cai import views

app_name = "cai"

urlpatterns = [
    path("dashboard/", views.dashboard, name="dashboard"),
    path("findings/", views.findings, name="findings"),
    path("finding/<int:finding_id>/", views.finding_detail, name="finding_detail"),
    path("engine-status/", views.engine_status, name="engine_status"),
    path("training-data/", views.training_data, name="training_data"),
    path("run-audit/", views.run_audit, name="run_audit"),
    path("validation/create/<int:finding_id>/", views.create_validation, name="create_validation"),
    path("validation/run/<str:request_id>/", views.run_validation, name="run_validation"),
    path("validation/decide/<str:request_id>/", views.human_decision, name="human_decision"),
]