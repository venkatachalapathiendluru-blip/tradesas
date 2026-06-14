"""
Upstox Real-Time WebSocket Feed — upgrades from 15s REST polling to tick-level updates.

Subscribes to ATM±8 option strikes in "full" mode.
Every tick updates LTP, bid, ask, volume, OI in data_cache.
CVD engine then gets accurate bid/ask aggression data on every 1-min capture.

Auto-reconnects on disconnect. Falls back gracefully when token not available.
"""
import logging
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

INDEX_KEYS = {
    "NIFTY":     "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX":    "BSE_INDEX|SENSEX",
}

ATM_RADIUS      = 8    # strikes either side of ATM to subscribe
RECONNECT_DELAY = 15   # seconds before reconnect attempt
MAX_RECONNECTS  = 10


class UpstoxRealtimeFeed:
    """
    Background WebSocket thread that pushes tick data into data_cache.

    Usage:
        feed = UpstoxRealtimeFeed()
        feed.start()          # starts background thread, connects when token ready
        feed.stop()           # clean shutdown
    """

    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._streamer = None
        self._connected = False
        self._reconnects = 0
        self._subscribed_keys: set = set()
        self._lock = threading.Lock()

    # ── Public API ──────────────────────────────────────────────────────────

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="upstox-ws-feed", daemon=True
        )
        self._thread.start()
        logger.info("[WS-FEED] Started background thread")

    def stop(self):
        self._stop_event.set()
        self._disconnect()
        logger.info("[WS-FEED] Stopped")

    @property
    def is_connected(self) -> bool:
        return self._connected

    def resubscribe(self, instrument_keys: list[str], mode: str = "full"):
        """Call this when ATM shifts — re-subscribe to new strikes."""
        if not self._streamer or not self._connected:
            return
        try:
            new_keys = set(instrument_keys) - self._subscribed_keys
            old_keys = self._subscribed_keys - set(instrument_keys)
            if old_keys:
                self._streamer.unsubscribe(list(old_keys))
            if new_keys:
                self._streamer.subscribe(list(new_keys), mode)
            self._subscribed_keys = set(instrument_keys)
        except Exception as e:
            logger.debug("[WS-FEED] Resubscribe error: %s", e)

    # ── Core loop ───────────────────────────────────────────────────────────

    def _run_loop(self):
        while not self._stop_event.is_set():
            token = self._get_access_token()
            if not token:
                logger.debug("[WS-FEED] No Upstox token yet — waiting 30s")
                self._stop_event.wait(30)
                continue

            keys = self._build_instrument_keys()
            if not keys:
                logger.debug("[WS-FEED] No instrument keys yet — waiting 15s")
                self._stop_event.wait(15)
                continue

            logger.info("[WS-FEED] Connecting (%d keys, reconnect #%d)",
                        len(keys), self._reconnects)
            try:
                self._connect(token, keys)
                # _connect blocks in run_forever until disconnect
            except Exception as e:
                logger.warning("[WS-FEED] Connection error: %s", e)

            self._connected = False
            if self._stop_event.is_set():
                break
            self._reconnects += 1
            if self._reconnects > MAX_RECONNECTS:
                logger.warning("[WS-FEED] Max reconnects reached — backing off 5 min")
                self._stop_event.wait(300)
                self._reconnects = 0
            else:
                wait = min(RECONNECT_DELAY * self._reconnects, 120)
                logger.info("[WS-FEED] Reconnecting in %ds", wait)
                self._stop_event.wait(wait)

    def _connect(self, access_token: str, instrument_keys: list[str]):
        import upstox_client

        config = upstox_client.Configuration()
        config.access_token = access_token
        api_client = upstox_client.ApiClient(config)

        self._streamer = upstox_client.MarketDataStreamerV3(
            api_client=api_client,
            instrumentKeys=instrument_keys,
            mode="full",
        )
        self._subscribed_keys = set(instrument_keys)

        self._streamer.on(upstox_client.MarketDataStreamerV3.Event["OPEN"],
                          self._on_open)
        self._streamer.on(upstox_client.MarketDataStreamerV3.Event["MESSAGE"],
                          self._on_message)
        self._streamer.on(upstox_client.MarketDataStreamerV3.Event["ERROR"],
                          self._on_error)
        self._streamer.on(upstox_client.MarketDataStreamerV3.Event["CLOSE"],
                          self._on_close)

        self._streamer.connect()
        # Block here: run_forever in feeder runs in its own thread, but
        # we stay alive monitoring the connection
        while not self._stop_event.is_set() and self._connected:
            time.sleep(5)
            # Refresh subscriptions if ATM shifted
            self._refresh_subscriptions()

    def _disconnect(self):
        try:
            if self._streamer:
                self._streamer.disconnect()
        except Exception:
            pass
        self._connected = False

    # ── WebSocket callbacks ─────────────────────────────────────────────────

    def _on_open(self):
        self._connected = True
        self._reconnects = 0
        logger.info("[WS-FEED] Connected — %d instruments subscribed", len(self._subscribed_keys))

    def _on_message(self, data: dict):
        """
        data is already decoded from protobuf by MarketDataStreamerV3.
        Structure: {"feeds": {"NSE_FO|12345": {"ff": {"marketFF": {...}}}}}
        """
        try:
            feeds = data.get("feeds", {})
            for inst_key, feed_data in feeds.items():
                self._process_tick(inst_key, feed_data)
        except Exception as e:
            logger.debug("[WS-FEED] Message processing error: %s", e)

    def _on_error(self, error):
        logger.warning("[WS-FEED] Error: %s", error)

    def _on_close(self, close_status_code=None, close_msg=None):
        self._connected = False
        logger.info("[WS-FEED] Disconnected (code=%s)", close_status_code)

    # ── Tick processing ─────────────────────────────────────────────────────

    def _process_tick(self, inst_key: str, feed_data: dict):
        """
        Extract LTP, bid, ask, volume, OI from a single instrument tick.
        Updates the in-memory data_cache for that strike/side.
        """
        try:
            ff = feed_data.get("ff", {})
            market_ff = ff.get("marketFF", {})

            ltpc     = market_ff.get("ltpc", {})
            ltp      = float(ltpc.get("ltp", 0) or 0)
            if ltp <= 0:
                return

            efeed    = market_ff.get("eFeedDetails", {})
            volume   = int(efeed.get("vtt", 0) or 0)
            oi       = int(efeed.get("oi", 0) or 0)
            atp      = float(efeed.get("atp", ltp) or ltp)

            # Market depth (bid/ask)
            depth    = market_ff.get("depth", {})
            bids     = depth.get("buy", [])
            asks     = depth.get("sell", [])
            bid1     = float(bids[0]["price"]) if bids else ltp * 0.998
            ask1     = float(asks[0]["price"]) if asks else ltp * 1.002

            # Parse instrument key: "NSE_FO|12345" or "NSE_INDEX|Nifty 50"
            _update_cache_from_tick(inst_key, ltp, bid1, ask1, volume, oi, atp)

        except Exception as e:
            logger.debug("[WS-FEED] Tick parse error for %s: %s", inst_key, e)

    # ── Instrument key management ───────────────────────────────────────────

    def _build_instrument_keys(self) -> list[str]:
        """
        Build instrument keys for:
          - Index spots (always subscribe)
          - ATM±ATM_RADIUS option strikes for each index
        Returns empty list if chain data not yet available.
        """
        from optionchain import data_cache
        from optionchain.services import STEP_MAP

        keys = list(INDEX_KEYS.values())

        for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
            dc = data_cache.get(index)
            if not dc or not dc.get("spot"):
                continue
            spot = float(dc["spot"])
            step = STEP_MAP.get(index, 50)
            atm  = round(spot / step) * step
            chain = dc.get("chain", {})

            for row in chain.values():
                ce_key = row.get("ce_instrument_key") or row.get("instrument_key_ce")
                pe_key = row.get("pe_instrument_key") or row.get("instrument_key_pe")
                strike = int(row.get("strikePrice", 0) or row.get("strike", 0) or 0)
                if not strike:
                    continue
                if abs(strike - atm) <= ATM_RADIUS * step:
                    if ce_key: keys.append(ce_key)
                    if pe_key: keys.append(pe_key)

        # Deduplicate
        return list(dict.fromkeys(k for k in keys if k))

    def _refresh_subscriptions(self):
        """Periodically re-subscribe to updated ATM strikes."""
        new_keys = self._build_instrument_keys()
        if set(new_keys) != self._subscribed_keys:
            self.resubscribe(new_keys, "full")

    # ── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _get_access_token() -> Optional[str]:
        try:
            from django.core.cache import cache
            return cache.get("upstox_access_token")
        except Exception:
            return None


# ── Cache update from WebSocket tick ────────────────────────────────────────

# Mapping: instrument_key → (index, strike, side)
# Populated lazily as ticks arrive
_key_map: dict = {}   # inst_key → {"index": str, "strike": int, "side": "ce"/"pe"}


def _update_cache_from_tick(
    inst_key: str,
    ltp: float, bid: float, ask: float,
    volume: int, oi: int, atp: float,
):
    """
    Update data_cache chain entry for this instrument.
    Also updates spot price for INDEX instruments.
    """
    from optionchain import data_cache as _dc

    # Index spot update (always available)
    for idx, idx_key in INDEX_KEYS.items():
        if inst_key == idx_key:
            cached = _dc.get(idx)
            if cached:
                with _dc._lock:
                    cached["spot"] = ltp
            return

    # Option chain update — find which index/strike this belongs to
    info = _resolve_instrument(inst_key)
    if not info:
        return

    index  = info["index"]
    strike = info["strike"]
    side   = info["side"]   # "ce" or "pe"

    cached = _dc.get(index)
    if not cached:
        return

    chain = cached.get("chain", {})
    row   = chain.get(strike, chain.get(str(strike)))
    if row is None:
        return

    with _dc._lock:
        if side == "ce":
            row["ce"]          = ltp
            row["ce_ltp"]      = ltp
            row["call_bid"]    = bid
            row["call_ask"]    = ask
            row["call_vol"]    = volume
            row["ce_oi"]       = oi
        else:
            row["pe"]          = ltp
            row["pe_ltp"]      = ltp
            row["put_bid"]     = bid
            row["put_ask"]     = ask
            row["put_vol"]     = volume
            row["pe_oi"]       = oi


def _resolve_instrument(inst_key: str) -> Optional[dict]:
    """
    Find index + strike + side for an instrument key.
    First checks the lazy cache, then scans all chain data.
    """
    if inst_key in _key_map:
        return _key_map[inst_key]

    from optionchain import data_cache as _dc
    from optionchain.services import STEP_MAP

    for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        dc = _dc.get(index)
        if not dc:
            continue
        chain = dc.get("chain", {})
        for row in chain.values():
            for side_key, side in [("ce_instrument_key", "ce"),
                                   ("instrument_key_ce", "ce"),
                                   ("pe_instrument_key", "pe"),
                                   ("instrument_key_pe", "pe")]:
                if row.get(side_key) == inst_key:
                    strike = int(row.get("strikePrice", 0) or row.get("strike", 0) or 0)
                    if strike:
                        result = {"index": index, "strike": strike, "side": side}
                        _key_map[inst_key] = result
                        return result
    return None


# ── Module-level singleton ────────────────────────────────────────────────────
_feed: Optional[UpstoxRealtimeFeed] = None


def get_feed() -> UpstoxRealtimeFeed:
    global _feed
    if _feed is None:
        _feed = UpstoxRealtimeFeed()
    return _feed


def start_feed():
    """Start the global WebSocket feed. Called from apps.py AppConfig.ready()."""
    get_feed().start()
