import os
import socket

# Bound every blocking socket that doesn't set its own timeout (SmartApi's
# module-level ipify call, yfinance, nsepython). Without this, one dead
# network path leaves a connect() in SYN-SENT for minutes and wedges the
# single sync-view thread — the whole site hangs (2026-07-09 outage).
# Explicit timeouts and asyncio sockets (Daphne, Channels, Upstox WS) are
# unaffected; redis-py restores blocking mode after connect.
socket.setdefaulttimeout(10)

# `kill -USR1 <daphne pid>` dumps all thread stacks to stderr (django.log) —
# lets us see exactly where a wedged request thread is stuck in production.
import faulthandler
import signal

faulthandler.register(signal.SIGUSR1)

from django.core.asgi import get_asgi_application
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.auth import AuthMiddlewareStack
import accounts.routing
from trading_assistant.asgi_limits import HttpConcurrencyLimit

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")

application = ProtocolTypeRouter(
    {
        # Caps in-flight HTTP requests (= DB connections) — see asgi_limits.
        "http": HttpConcurrencyLimit(get_asgi_application()),
        "websocket": AuthMiddlewareStack(
            URLRouter(accounts.routing.websocket_urlpatterns)
        ),
    }
)
