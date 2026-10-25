"""
Price trigger for instant order execution.
Watches the shared option-chain cache (fed by Daphne's Upstox WS) and
fires orders the moment LTP enters the entry zone — 1s poll, no 60s wait.

Usage:
    trigger = WSTrigger(token)
    trigger.arm(index, strike, option_type, entry_lo, entry_hi,
                sl_price, target_price, confidence, signal_ref)
    trigger.start()   # non-blocking, runs in background thread
    trigger.disarm()  # cancel pending trigger
"""

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# Don't fire orders when the chain cache is older than this (seconds)
STALE_CACHE_MAX_AGE = 60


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
    target1_price: float | None = None
    fired: bool = False
    armed_at: float = field(default_factory=time.time)


class WSTrigger:
    """
    Watches the shared option-chain cache for live strike LTPs.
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
        target1_price: float | None = None,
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
                target1_price=target1_price,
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
        """
        Poll the shared option-chain cache for the armed strike's LTP.

        Why polling, not a socket: Upstox allows ONE market-data WS per
        token and Daphne's WS-FEED owns that slot — a second connection is
        rejected with HTTP 403 (and the old v2 URL now returns 410 Gone,
        which kept this trigger dead from Jul 6). The feed persists ticks
        into optionchain.data_cache (Redis-backed, readable cross-process,
        typically <10s old), so a 1s poll gives near-tick trigger latency
        without fighting for the socket.
        """
        while not self._stop_event.is_set():
            try:
                self._poll_once()
            except Exception as e:
                logger.debug("[WS-TRIGGER] poll error: %s", e)
            await asyncio.sleep(1.0)

    def _poll_once(self) -> None:
        with self._lock:
            spec = self._trigger
        if not spec or spec.fired:
            return

        from optionchain.data_cache import get as _dc_get, get_age as _dc_age

        # Stale cache = unreliable LTP — never fire an order off it
        if _dc_age(spec.index) > STALE_CACHE_MAX_AGE:
            return
        data = _dc_get(spec.index) or {}
        chain = data.get("chain") or {}
        row = chain.get(spec.strike) or chain.get(int(spec.strike)) or {}
        ltp = row.get("ce" if spec.option_type.upper() == "CE" else "pe")
        if not ltp:
            return

        ltp = float(ltp)
        if spec.entry_lo <= ltp <= spec.entry_hi:
            self._fire(spec, ltp)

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
        """
        Execute fast order for all enabled users.

        Runs in a plain threading.Thread (no pre-existing event loop), so we
        create one explicitly with asyncio.run().  The old path called
        run_fast_execute() which checks asyncio.get_running_loop() and
        returns [] in a sync context — silently suppressing every WS trigger.
        """
        t0 = time.perf_counter()
        try:
            # Re-check the entry gates at FIRE time (21 Oct 2026): the trigger is
            # armed when the signal passes them, but fires minutes later when the
            # LTP enters the zone — the window, signal validity, chase and
            # resistance can all have changed by then.
            from autotrade.services.buyer_protection import pre_trade_checks
            from autotrade.tasks import _automated_entry_block, _signal_entry_hi

            why = _automated_entry_block(spec.signal_ref)
            if not why:
                ok, why = pre_trade_checks(spec.index, spec.strike, spec.option_type, ltp,
                                           _signal_entry_hi(spec.signal_ref))
                why = None if ok else why
            if why:
                logger.warning("[WS-TRIGGER] %s %s%s not fired: %s",
                               spec.index, spec.strike, spec.option_type, why)
                return

            from autotrade.services.fast_orders import _engine
            from autotrade.services.instrument_lookup import get_instrument_key

            instrument_key, lot_size = get_instrument_key(
                spec.index, spec.strike, spec.option_type
            )
            if not instrument_key:
                from autotrade.services.instrument_lookup import refresh_instruments
                refresh_instruments()
                instrument_key, lot_size = get_instrument_key(
                    spec.index, spec.strike, spec.option_type
                )
            if not instrument_key:
                logger.warning(
                    "[WS-TRIGGER] No instrument key for %s %s %s",
                    spec.index, spec.strike, spec.option_type,
                )
                return

            results = asyncio.run(
                _engine.execute_all_users(
                    instrument_key=instrument_key,
                    lot_size=lot_size,
                    index=spec.index,
                    strike=spec.strike,
                    option_type=spec.option_type,
                    entry_lo=ltp,
                    sl_price=spec.sl_price,
                    target_price=spec.target_price,
                    target1_price=spec.target1_price,
                    confidence=spec.confidence,
                    signal_ref=spec.signal_ref,
                )
            )
            ms = (time.perf_counter() - t0) * 1000
            ok = sum(1 for r in results if r.success)
            logger.info(
                "[WS-TRIGGER] Executed for %d users in %.1fms (%d success)",
                len(results), ms, ok,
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
    target1_price: float | None = None,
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
        target1_price,
    )
    return True
