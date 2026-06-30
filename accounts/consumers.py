import json
import logging
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async

logger = logging.getLogger(__name__)


class TradeConsumer(AsyncWebsocketConsumer):
    """WebSocket consumer for live trade updates per index."""

    async def connect(self):
        self.index = self.scope["url_route"]["kwargs"]["index"].upper()
        self.group_name = f"trade_{self.index}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        logger.info("WS connected: %s -> %s", self.index, self.channel_name)

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.group_name, self.channel_name)
        logger.info("WS disconnected: %s (%s)", self.index, close_code)

    async def receive(self, text_data):
        pass

    async def trade_update(self, event):
        await self.send(text_data=json.dumps(event["data"]))

    async def signal_update(self, event):
        await self.send(text_data=json.dumps(event["data"]))

    async def health_update(self, event):
        await self.send(text_data=json.dumps(event["data"]))


class PositionConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for live position/P&L updates per user.
    The user is authenticated via Django Channels AuthMiddlewareStack (session cookie).
    Each user gets their own group: positions_{user_id}
    """

    async def connect(self):
        self.user = self.scope.get("user")
        if not self.user or not self.user.is_authenticated:
            logger.warning("PositionConsumer: unauthenticated connection rejected")
            await self.close(code=4001)
            return
        self.group_name = f"positions_{self.user.id}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        logger.info("Positions WS connected: user=%s group=%s", self.user.username, self.group_name)

    async def disconnect(self, close_code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
            logger.info("Positions WS disconnected: %s (%s)", self.group_name, close_code)

    async def receive(self, text_data):
        pass

    async def position_update(self, event):
        await self.send(text_data=json.dumps(event["data"]))
