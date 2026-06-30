from django.urls import re_path
from . import consumers

websocket_urlpatterns = [
    re_path(r"ws/trade/(?P<index>\w+)/$", consumers.TradeConsumer.as_asgi()),
    re_path(r"ws/stream/(?P<index>\w+)$", consumers.TradeConsumer.as_asgi()),
    re_path(r"ws/positions/$", consumers.PositionConsumer.as_asgi()),
]
