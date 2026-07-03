"""
WebSocket price trigger for instant order execution.
Connects to Upstox Market Data WebSocket (v2) and fires orders
the moment LTP enters the entry zone — no polling, no 60s wait.

Usage:
    trigger = WSTrigger(token)
    trigger.arm(index, strike, option_type, entry_lo, entry_hi,
                sl_price, target_price, confidence, signal_ref)
    trigger.start()   # non-blocking, runs in background thread
    trigger.disarm()  # cancel pending trigger
"""

import asyncio
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Optional
import struct

import websockets

logger = logging.getLogger(__name__)

UPSTOX_WS_URL = "wss://api.upstox.com/v2/feed/market-data-feed"

# Instrument key → index mapping for subscription
INDEX_TOKENS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}

# Option instrument key pattern: NSE_FO|{token}
# We subscribe to the option strike directly


@dataclass
class TriggerSpec:
    index: str
    strike: int
    option_type: str
    instrument_key: str
    entry_lo: float
    entry_hi: float
    sl_price: float
    target_price: float
    confidence: str = "HIGH"
    signal_ref: str = ""
    fired: bool = False
    armed_at: float = field(default_factory=time.time)


class WSTrigger:
    """
    Connects to Upstox WebSocket market feed.
    Arms a trigger on a specific option strike.
    Fires fast_orders.run_fast_execute() the moment LTP enters entry_lo..entry_hi.

    One WSTrigger instance per platform (shared across all users).
    Uses the platform Upstox token (data feed token, not per-user order token).
    """

    def __init__(self, access_token: str):
        self._token = access_token
        self._trigger: Optional[TriggerSpec] = None
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def arm(
        self,
        index: str,
        strike: int,
        option_type: str,
        instrument_key: str,
        entry_lo: float,
        entry_hi: float,
        sl_price: float,
        target_price: float,
        confidence: str = "HIGH",
        signal_ref: str = "",
    ) -> None:
        with self._lock:
            self._trigger = TriggerSpec(
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_key=instrument_key,
                entry_lo=entry_lo,
                entry_hi=entry_hi,
                sl_price=sl_price,
                target_price=target_price,
                confidence=confidence,
                signal_ref=signal_ref,
            )
        logger.info(
            "[WS-TRIGGER] Armed: %s %s%s entry=%.2f-%.2f",
            index,
            strike,
            option_type,
            entry_lo,
            entry_hi,
        )

    def disarm(self) -> None:
        with self._lock:
            self._trigger = None
        logger.info("[WS-TRIGGER] Disarmed")

    def start(self) -> None:
        """Start WebSocket listener in background thread (non-blocking)."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_thread, daemon=True)
        self._thread.start()
        logger.info("[WS-TRIGGER] Background thread started")

    def stop(self) -> None:
        self._stop_event.set()

    def _run_thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._ws_loop())
        finally:
            self._loop.close()

    async def _ws_loop(self) -> None:
        while not self._stop_event.is_set():
            # Refresh token on every connect attempt — token rotates daily at midnight IST
            try:
                from django.core.cache import cache as _cache

                fresh = _cache.get("upstox_access_token")
                if fresh:
                    self._token = fresh
            except Exception:
                pass

            if not self._token:
                logger.warning("[WS-TRIGGER] No token available — waiting 30s")
                await asyncio.sleep(30)
                continue

            headers = {"Authorization": f"Bearer {self._token}"}
            try:
                async with websockets.connect(
                    UPSTOX_WS_URL,
                    additional_headers=headers,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    logger.info("[WS-TRIGGER] WebSocket connected")
                    await self._subscribe(ws)
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        self._on_message(raw)
            except websockets.ConnectionClosed:
                logger.warning("[WS-TRIGGER] Connection closed, reconnecting in 5s")
            except Exception as e:
                err = str(e)
                if "403" in err or "Forbidden" in err:
                    # Token rejected — wait longer before retry to avoid flooding logs
                    logger.warning(
                        "[WS-TRIGGER] 403 Forbidden — token may be stale, retry in 60s"
                    )
                    await asyncio.sleep(60)
                    continue
                logger.error("[WS-TRIGGER] WS error: %s — retry in 5s", e)
            if not self._stop_event.is_set():
                await asyncio.sleep(5)

    async def _subscribe(self, ws) -> None:
        """Subscribe to all currently armed instrument keys."""
        with self._lock:
            spec = self._trigger
        if not spec:
            return
        keys = [spec.instrument_key]
        # Also subscribe to the underlying index for faster spot reference
        idx_key = INDEX_TOKENS.get(spec.index.upper())
        if idx_key:
            keys.append(idx_key)

        msg = {
            "guid": "fast_trigger",
            "method": "sub",
            "data": {
                "mode": "ltpc",
                "instrumentKeys": keys,
            },
        }
        await ws.send(json.dumps(msg))
        logger.info("[WS-TRIGGER] Subscribed to %s", keys)

    def _on_message(self, raw) -> None:
        """Parse Upstox feed message and check trigger condition."""
        try:
            if isinstance(raw, bytes):
                # Upstox sends protobuf binary — decode LTP from known offset
                # Fallback: try JSON, then skip
                try:
                    data = json.loads(raw.decode())
                except Exception:
                    self._parse_binary(raw)
                    return
            else:
                data = json.loads(raw)

            feeds = data.get("feeds") or {}
            with self._lock:
                spec = self._trigger
            if not spec or spec.fired:
                return

            feed = feeds.get(spec.instrument_key) or {}
            ltpc = feed.get("ltpc") or {}
            ltp = ltpc.get("ltp")
            if not ltp:
                return

            ltp = float(ltp)
            if spec.entry_lo <= ltp <= spec.entry_hi:
                self._fire(spec, ltp)

        except Exception as e:
            logger.debug("[WS-TRIGGER] parse error: %s", e)

    def _parse_binary(self, raw: bytes) -> None:
        """
        Upstox v2 feed uses protobuf. Without the proto definition compiled,
        we do a best-effort scan: LTP is a float32 or float64 in the payload.
        This is a fallback — generate the proto stubs for production use.
        """
        # Skip — protobuf parsing requires upstox proto definitions
        # Install: pip install upstox-python-sdk and use its MarketDataFeeder
        pass

    def _fire(self, spec: TriggerSpec, ltp: float) -> None:
        with self._lock:
            if spec.fired:
                return
            spec.fired = True

        logger.info(
            "[WS-TRIGGER] FIRED! %s %s%s LTP=%.2f (entry %.2f-%.2f)",
            spec.index,
            spec.strike,
            spec.option_type,
            ltp,
            spec.entry_lo,
            spec.entry_hi,
        )

        # Run fast execution in a thread to not block the WS receive loop
        t = threading.Thread(
            target=self._do_execute,
            args=(spec, ltp),
            daemon=True,
        )
        t.start()

    def _do_execute(self, spec: TriggerSpec, ltp: float) -> None:
        t0 = time.perf_counter()
        try:
            from autotrade.services.fast_orders import run_fast_execute

            results = run_fast_execute(
                index=spec.index,
                strike=spec.strike,
                option_type=spec.option_type,
                entry_lo=ltp,  # use actual LTP as the limit price
                sl_price=spec.sl_price,
                target_price=spec.target_price,
                confidence=spec.confidence,
                signal_ref=spec.signal_ref,
            )
            ms = (time.perf_counter() - t0) * 1000
            ok = sum(1 for r in results if r.success)
            logger.info(
                "[WS-TRIGGER] Executed for %d users in %.1fms (%d success)",
                len(results),
                ms,
                ok,
            )
        except Exception as e:
            logger.error("[WS-TRIGGER] Execute error: %s", e)


# ── Global singleton (one WS connection per platform token) ──────────────────

_global_trigger: Optional[WSTrigger] = None
_trigger_lock = threading.Lock()


def get_trigger(token: str = None) -> Optional[WSTrigger]:
    """
    Get or create the global WS trigger instance.
    Pass token on first call; subsequent calls reuse the instance.
    """
    global _global_trigger
    with _trigger_lock:
        if _global_trigger is None and token:
            _global_trigger = WSTrigger(token)
            _global_trigger.start()
        return _global_trigger


def arm_trigger(
    index: str,
    strike: int,
    option_type: str,
    instrument_key: str,
    entry_lo: float,
    entry_hi: float,
    sl_price: float,
    target_price: float,
    confidence: str = "HIGH",
    signal_ref: str = "",
) -> bool:
    """
    Arm the global WebSocket trigger from signal engine.
    Call this immediately after a signal is generated.
    Returns True if trigger was armed.
    """
    # Get the platform data feed token
    try:
        from django.core.cache import cache

        token = cache.get("upstox_access_token")
        if not token:
            logger.warning("[WS-TRIGGER] No platform token — WS trigger not armed")
            return False
    except Exception:
        return False

    trigger = get_trigger(token)
    if not trigger:
        return False

    trigger.arm(
        index,
        strike,
        option_type,
        instrument_key,
        entry_lo,
        entry_hi,
        sl_price,
        target_price,
        confidence,
        signal_ref,
    )
    return True
