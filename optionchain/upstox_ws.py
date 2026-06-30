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

from optionchain import data_cache
from optionchain.services import STEP_MAP

logger = logging.getLogger(__name__)

INDEX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}

ATM_RADIUS = 8  # strikes either side of ATM to subscribe
RECONNECT_DELAY = 15      # seconds before first reconnect
MAX_RECONNECTS = 10       # before exponential back-off kicks in
CIRCUIT_BREAKER_LIMIT = 20  # total failures before dead-man alert fires
ALERT_INTERVAL = 600      # re-alert every 10 min while circuit is open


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
        self._ws_app = None
        self._connected = False
        self._reconnects = 0          # resets on successful connect
        self._total_failures = 0      # never resets — circuit breaker counter
        self._circuit_open = False    # True when failure limit reached
        self._last_alert_ts = 0.0     # epoch of last dead-man alert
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
        """Call this when ATM shifts — send updated subscription to WS."""
        if not self._ws_app or not self._connected:
            return
        try:
            import json

            msg = {
                "guid": "ws-feed-resub",
                "method": "sub",
                "data": {"mode": mode, "instrumentKeys": instrument_keys},
            }
            self._ws_app.send(json.dumps(msg))
            self._subscribed_keys = set(instrument_keys)
        except Exception as e:
            logger.debug("[WS-FEED] Resubscribe error: %s", e)

    _auth_failed = False  # set True on 403 — stops reconnect loop

    # ── Core loop ───────────────────────────────────────────────────────────

    def _run_loop(self):
        while not self._stop_event.is_set():
            # Reset auth-failed flag and refresh token on each attempt
            self._auth_failed = False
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

            logger.info(
                "[WS-FEED] Connecting (%d keys, reconnect #%d)",
                len(keys),
                self._reconnects,
            )
            try:
                self._connect(token, keys)
                # _connect blocks until disconnect
            except Exception as e:
                err = str(e)
                if "403" in err or "Forbidden" in err:
                    logger.warning(
                        "[WS-FEED] 403 Forbidden — token invalid or expired. "
                        "Re-authenticate at /marketdata/upstox/auth/ then wait 5min"
                    )
                    self._stop_event.wait(300)  # 5 min back-off on auth failure
                    continue
                logger.warning("[WS-FEED] Connection error: %s", e)

            self._connected = False
            if self._stop_event.is_set():
                break
            if self._auth_failed:
                logger.warning(
                    "[WS-FEED] Auth failed (403) — backing off 5 min before retry"
                )
                self._stop_event.wait(300)
                self._auth_failed = False
                self._reconnects = 0
                continue

            self._reconnects += 1
            self._total_failures += 1

            # ── Circuit breaker ──────────────────────────────────────────────
            if self._total_failures >= CIRCUIT_BREAKER_LIMIT:
                if not self._circuit_open:
                    self._circuit_open = True
                    logger.error(
                        "[WS-FEED] CIRCUIT OPEN — %d consecutive failures. "
                        "Option chain data is STALE. Re-authenticate at "
                        "/marketdata/upstox/auth/ to restore live feed.",
                        self._total_failures,
                    )
                self._send_dead_man_alert()
                # Keep backing off at max interval while circuit is open
                self._stop_event.wait(300)
                continue

            # ── Normal exponential back-off ──────────────────────────────────
            if self._reconnects > MAX_RECONNECTS:
                logger.warning("[WS-FEED] Max reconnects reached — backing off 5 min")
                self._stop_event.wait(300)
                self._reconnects = 0
            else:
                wait = min(RECONNECT_DELAY * self._reconnects, 120)
                logger.info("[WS-FEED] Reconnecting in %ds (attempt #%d)", wait, self._reconnects)
                self._stop_event.wait(wait)

    def _connect(self, access_token: str, instrument_keys: list[str]):
        """
        Connect to Upstox v3 market data feed.
        Uses wss://api.upstox.com/v3/feed/market-data-feed with Bearer token header.
        SSL verification disabled (required by Upstox SDK — see market_data_feeder_v3.py).
        """
        import ssl
        import websocket as _ws
        import json as _json

        WS_URL = "wss://api.upstox.com/v3/feed/market-data-feed"
        self._subscribed_keys = set(instrument_keys)

        def on_open(wsapp):
            self._on_open()
            req = _json.dumps(
                {
                    "guid": "ws-feed-sub",
                    "method": "sub",
                    "data": {"mode": "full", "instrumentKeys": instrument_keys},
                }
            ).encode("utf-8")
            wsapp.send(req, opcode=_ws.ABNF.OPCODE_BINARY)

        def on_message(wsapp, raw):
            try:
                self._decode_and_dispatch(raw)
            except Exception as e:
                logger.debug("[WS-FEED] Message error: %s", e)

        def on_error(wsapp, error):
            self._on_error(error)

        def on_close(wsapp, code, msg):
            self._on_close(code, msg)

        self._ws_app = _ws.WebSocketApp(
            WS_URL,
            header={"Authorization": f"Bearer {access_token}"},
            on_open=on_open,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close,
        )
        sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        self._ws_app.run_forever(sslopt=sslopt, ping_interval=20, ping_timeout=10)

    def _disconnect(self):
        try:
            if self._ws_app:
                self._ws_app.close()
        except Exception:
            pass
        self._connected = False

    def _decode_and_dispatch(self, raw):
        """Decode v3 protobuf message using the Upstox SDK decoder."""
        try:
            from upstox_client.feeder.proto import MarketDataFeedV3_pb2
            from google.protobuf import json_format

            decoded = MarketDataFeedV3_pb2.FeedResponse.FromString(raw)
            data = json_format.MessageToDict(decoded)
            feeds = data.get("feeds", {})
            for inst_key, feed_data in feeds.items():
                self._process_tick(inst_key, feed_data)
        except Exception as e:
            logger.debug("[WS-FEED] Decode error: %s", e)

    # ── WebSocket callbacks ─────────────────────────────────────────────────

    def _on_open(self):
        self._connected = True
        self._reconnects = 0
        self._total_failures = 0   # reset circuit breaker on successful connect
        self._circuit_open = False
        logger.info(
            "[WS-FEED] Connected (v3) — %d instruments subscribed",
            len(self._subscribed_keys),
        )

    def _send_dead_man_alert(self):
        """Send Telegram alert to owner once per ALERT_INTERVAL seconds."""
        now = time.time()
        if now - self._last_alert_ts < ALERT_INTERVAL:
            return
        self._last_alert_ts = now
        try:
            from trading_assistant.celery import _alert_owner
            _alert_owner(
                task_name="upstox_ws_feed",
                exception=RuntimeError(
                    f"WS circuit breaker open: {self._total_failures} consecutive failures. "
                    "Option chain data is STALE. Re-auth at /marketdata/upstox/auth/"
                ),
            )
        except Exception as exc:
            logger.debug("[WS-FEED] Dead-man alert failed: %s", exc)

    def _on_error(self, error):
        err = str(error)
        if "403" in err or "Forbidden" in err:
            self._auth_failed = True
            self._connected = False
            logger.warning("[WS-FEED] 403 Forbidden — token rejected. Back off 5 min.")
            try:
                self._ws_app.close()
            except Exception:
                pass
            return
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

            ltpc = market_ff.get("ltpc", {})
            ltp = float(ltpc.get("ltp", 0) or 0)
            if ltp <= 0:
                return

            efeed = market_ff.get("eFeedDetails", {})
            volume = int(efeed.get("vtt", 0) or 0)
            oi = int(efeed.get("oi", 0) or 0)
            atp = float(efeed.get("atp", ltp) or ltp)

            # Market depth (bid/ask)
            depth = market_ff.get("depth", {})
            bids = depth.get("buy", [])
            asks = depth.get("sell", [])
            bid1 = float(bids[0]["price"]) if bids else ltp * 0.998
            ask1 = float(asks[0]["price"]) if asks else ltp * 1.002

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
        keys = list(INDEX_KEYS.values())

        for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
            dc = data_cache.get(index)
            if not dc or not dc.get("spot"):
                continue
            spot = float(dc["spot"])
            step = STEP_MAP.get(index, 50)
            atm = round(spot / step) * step
            chain = dc.get("chain", {})

            for row in chain.values():
                ce_key = row.get("ce_instrument_key") or row.get("instrument_key_ce")
                pe_key = row.get("pe_instrument_key") or row.get("instrument_key_pe")
                strike = int(row.get("strikePrice", 0) or row.get("strike", 0) or 0)
                if not strike:
                    continue
                if abs(strike - atm) <= ATM_RADIUS * step:
                    if ce_key:
                        keys.append(ce_key)
                    if pe_key:
                        keys.append(pe_key)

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


# ── VPIE Tick Listener Registry ─────────────────────────────────────────────
# Purely additive — existing feed behaviour is completely unchanged.
# The VPIE module registers itself via register_vpie_tick_listener() at startup.
# Each listener receives (index: str, ltp: float, timestamp_s: float).
# Errors in listeners are silently caught so they can never break the WS feed.

_tick_listeners: list = []


def register_vpie_tick_listener(fn) -> None:
    """Register a VPIE tick consumer for index spot prices."""
    if fn not in _tick_listeners:
        _tick_listeners.append(fn)


def unregister_vpie_tick_listener(fn) -> None:
    """Unregister a previously registered VPIE tick consumer."""
    if fn in _tick_listeners:
        _tick_listeners.remove(fn)


# ── Cache update from WebSocket tick ────────────────────────────────────────

# Mapping: instrument_key → (index, strike, side)
# Populated lazily as ticks arrive
_key_map: dict = {}  # inst_key → {"index": str, "strike": int, "side": "ce"/"pe"}


def _update_cache_from_tick(
    inst_key: str,
    ltp: float,
    bid: float,
    ask: float,
    volume: int,
    oi: int,
    atp: float,
):
    """
    Update data_cache chain entry for this instrument.
    Also updates spot price for INDEX instruments.
    """
    # Index spot update (always available)
    for idx, idx_key in INDEX_KEYS.items():
        if inst_key == idx_key:
            cached = data_cache.get(idx)
            if cached:
                with data_cache._lock:
                    cached["spot"] = ltp
            # Notify VPIE listeners — zero-overhead when none registered
            if _tick_listeners:
                import time as _t

                _ts = _t.time()
                for _fn in list(_tick_listeners):
                    try:
                        _fn(idx, ltp, _ts)
                    except Exception:
                        pass
            return

    # Option chain update — find which index/strike this belongs to
    info = _resolve_instrument(inst_key)
    if not info:
        return

    index = info["index"]
    strike = info["strike"]
    side = info["side"]  # "ce" or "pe"

    cached = data_cache.get(index)
    if not cached:
        return

    chain = cached.get("chain", {})
    row = chain.get(strike, chain.get(str(strike)))
    if row is None:
        return

    with data_cache._lock:
        if side == "ce":
            row["ce"] = ltp
            row["ce_ltp"] = ltp
            row["call_bid"] = bid
            row["call_ask"] = ask
            row["call_vol"] = volume
            row["ce_oi"] = oi
        else:
            row["pe"] = ltp
            row["pe_ltp"] = ltp
            row["put_bid"] = bid
            row["put_ask"] = ask
            row["put_vol"] = volume
            row["pe_oi"] = oi


def _resolve_instrument(inst_key: str) -> Optional[dict]:
    """
    Find index + strike + side for an instrument key.
    First checks the lazy cache, then scans all chain data.
    """
    if inst_key in _key_map:
        return _key_map[inst_key]

    for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        dc = data_cache.get(index)
        if not dc:
            continue
        chain = dc.get("chain", {})
        for row in chain.values():
            for side_key, side in [
                ("ce_instrument_key", "ce"),
                ("instrument_key_ce", "ce"),
                ("pe_instrument_key", "pe"),
                ("instrument_key_pe", "pe"),
            ]:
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
