from django.apps import AppConfig


class TrapsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'mbie.traps'
    label = 'mbie_traps'  # Explicitly set label to avoid conflict with top-level traps app
