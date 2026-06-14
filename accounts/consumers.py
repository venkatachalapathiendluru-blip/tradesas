import json
import logging
from channels.generic.websocket import AsyncWebsocketConsumer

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
        pass  # client-to-server not needed for now

    async def trade_update(self, event):
        """Send trade update to WebSocket client."""
        await self.send(text_data=json.dumps(event["data"]))

    async def signal_update(self, event):
        """Send signal update to WebSocket client."""
        await self.send(text_data=json.dumps(event["data"]))

    async def health_update(self, event):
        """Send trade health update to WebSocket client."""
        await self.send(text_data=json.dumps(event["data"]))
