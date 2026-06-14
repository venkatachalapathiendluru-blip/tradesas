import sys
from django.apps import AppConfig

# Management commands that must NOT start the background thread
import os
_NO_FEED_CMDS = {
    'migrate', 'makemigrations', 'check', 'shell', 'dbshell',
    'test', 'collectstatic', 'showmigrations', 'inspectdb',
    'createsuperuser', 'changepassword', 'flush', 'loaddata',
    'dumpdata', 'sqlmigrate',
}
# Also inhibit when pytest is running (sys.argv differs from manage.py test)
_PYTEST_RUNNING = os.getenv("PYTEST_CURRENT_TEST") is not None or any(
    'pytest' in arg for arg in sys.argv
)


class OptionchainConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'optionchain'

    def ready(self):
        # Start the live-data feed only when serving HTTP — not during
        # management commands (migrate, check, shell, test, etc.)
        if _PYTEST_RUNNING or any(cmd in sys.argv for cmd in _NO_FEED_CMDS):
            return
        from optionchain.data_cache import start_background_feed
        start_background_feed()

        # Start Upstox WebSocket for real-time tick data (bid/ask/volume on every trade)
        # Falls back gracefully when Upstox token not yet authenticated
        from optionchain.upstox_ws import start_feed
        start_feed()
