from django.urls import re_path
from . import consumers

# NOTE: /ws/stream/{index} is the FastAPI canonical tick stream (port 8003,
# optionchain.live_ticks -> Redis Pub/Sub). The Django origin must NOT map that
# path to TradeConsumer, or a browser pointed at the wrong origin silently
# receives a non-ltp payload. Render (Daphne) does not run FastAPI/React today.
websocket_urlpatterns = [
    re_path(r"ws/trade/(?P<index>\w+)/$", consumers.TradeConsumer.as_asgi()),
    re_path(r"ws/positions/$", consumers.PositionConsumer.as_asgi()),
]
