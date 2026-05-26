import os
from django.apps import AppConfig


class OptionchainConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'optionchain'

    def ready(self):
        # Only start in the live server process — not during migrate/check/shell.
        # Django runserver sets RUN_MAIN=true on the worker; gunicorn/daphne
        # should set it via the start script (see start.sh).
        if os.environ.get("RUN_MAIN") == "true":
            from optionchain.data_cache import start_background_feed
            start_background_feed()
