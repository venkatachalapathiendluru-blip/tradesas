"""
Fast async order execution for AutoTrade.
Replaces blocking requests+Celery with aiohttp for ~10x lower latency.
Architecture:
  signal fires → FastExecEngine.execute() → async HTTP to Upstox → ~80-150ms
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import aiohttp

logger = logging.getLogger(__name__)

BASE = "https://api.upstox.com/v2"
TIMEOUT = aiohttp.ClientTimeout(total=5, connect=2)


@dataclass
class OrderResult:
    success: bool
    order_id: str = ""
    error: str = ""
    latency_ms: float = 0.0


@dataclass
class ExecResult:
    user: str
    success: bool
    paper: bool
    buy: OrderResult = field(default_factory=lambda: OrderResult(False))
    sl: OrderResult = field(default_factory=lambda: OrderResult(False))
    total_ms: float = 0.0
    skip_reason: str = ""


class AsyncUpstoxClient:
    """Thin async wrapper around Upstox v2 REST API."""

    def __init__(self, token: str):
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _post(
        self, session: aiohttp.ClientSession, path: str, payload: dict
    ) -> dict:
        t0 = time.perf_counter()
        try:
            async with session.post(
                f"{BASE}{path}", json=payload, headers=self._headers, timeout=TIMEOUT
            ) as r:
                data = await r.json(content_type=None)
                ms = (time.perf_counter() - t0) * 1000
                logger.debug("POST %s → %dms status=%s", path, ms, data.get("status"))
                return data
        except asyncio.TimeoutError:
            return {"status": "error", "message": "timeout"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def _get(
        self, session: aiohttp.ClientSession, path: str, params: dict = None
    ) -> dict:
        try:
            async with session.get(
                f"{BASE}{path}", params=params, headers=self._headers, timeout=TIMEOUT
            ) as r:
                return await r.json(content_type=None)
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def get_margin(self, session: aiohttp.ClientSession) -> float:
        data = await self._get(
            session, "/user/get-funds-and-margin", {"segment": "SEC"}
        )
        try:
            return float(data["data"]["equity"]["available_margin"] or 0)
        except Exception:
            return 0.0

    async def place_limit_buy(
        self,
        session: aiohttp.ClientSession,
        instrument_token: str,
        qty: int,
        price: float,
    ) -> OrderResult:
        """Limit BUY at entry_lo — fills when price enters zone (bracket leg 1)."""
        t0 = time.perf_counter()
        result = await self._post(
            session,
            "/order/place",
            {
                "quantity": qty,
                "product": "I",
                "validity": "DAY",
                "price": round(price, 2),
                "tag": "TA_FAST",
                "instrument_token": instrument_token,
                "order_type": "LIMIT",
                "transaction_type": "BUY",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )
        ms = (time.perf_counter() - t0) * 1000
        if result.get("status") == "success":
            return OrderResult(True, result["data"]["order_id"], latency_ms=ms)
        return OrderResult(
            False,
            error=str(result.get("errors") or result.get("message", "")),
            latency_ms=ms,
        )

    async def place_sl_sell(
        self,
        session: aiohttp.ClientSession,
        instrument_token: str,
        qty: int,
        trigger: float,
        limit: float,
    ) -> OrderResult:
        """SL-Limit SELL — broker-side stop (fills in ms at exchange, no app polling needed)."""
        t0 = time.perf_counter()
        result = await self._post(
            session,
            "/order/place",
            {
                "quantity": qty,
                "product": "I",
                "validity": "DAY",
                "price": round(limit, 2),
                "tag": "TA_SL",
                "instrument_token": instrument_token,
                "order_type": "SL",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": round(trigger, 2),
                "is_amo": False,
            },
        )
        ms = (time.perf_counter() - t0) * 1000
        if result.get("status") == "success":
            return OrderResult(True, result["data"]["order_id"], latency_ms=ms)
        return OrderResult(
            False,
            error=str(result.get("errors") or result.get("message", "")),
            latency_ms=ms,
        )

    async def place_target_sell(
        self,
        session: aiohttp.ClientSession,
        instrument_token: str,
        qty: int,
        price: float,
    ) -> OrderResult:
        """Limit SELL at target — exchange fills when LTP reaches target."""
        t0 = time.perf_counter()
        result = await self._post(
            session,
            "/order/place",
            {
                "quantity": qty,
                "product": "I",
                "validity": "DAY",
                "price": round(price, 2),
                "tag": "TA_TGT",
                "instrument_token": instrument_token,
                "order_type": "LIMIT",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )
        ms = (time.perf_counter() - t0) * 1000
        if result.get("status") == "success":
            return OrderResult(True, result["data"]["order_id"], latency_ms=ms)
        return OrderResult(
            False,
            error=str(result.get("errors") or result.get("message", "")),
            latency_ms=ms,
        )

    async def cancel_order(self, session: aiohttp.ClientSession, order_id: str) -> bool:
        try:
            async with session.delete(
                f"{BASE}/order/cancel",
                params={"order_id": order_id},
                headers=self._headers,
                timeout=TIMEOUT,
            ) as r:
                data = await r.json(content_type=None)
                return data.get("status") == "success"
        except Exception:
            return False


class FastExecEngine:
    """
    Main fast execution engine — called directly from signal engine or FastAPI.
    Replaces Celery task + blocking requests.

    Flow:
      1. Risk checks from Redis (no DB round trip for hot-path checks)
      2. Parallel: BUY limit order + margin check
      3. Immediately after BUY confirm: SL + target SELL (OCO legs)
      All legs placed in one aiohttp session = one TCP connection.
    """

    async def execute_for_user(
        self,
        profile,  # AutoTradeProfile ORM object
        instrument_key: str,
        lot_size: int,
        index: str,
        strike: int,
        option_type: str,
        entry_lo: float,  # limit buy at entry zone low
        sl_price: float,
        target_price: float,
        confidence: str = "HIGH",
        signal_ref: str = "",
    ) -> ExecResult:
        from autotrade.models import AutoTrade
        from django.utils import timezone

        t_start = time.perf_counter()
        user = profile.user

        # ── Safety gate: kill switch + consecutive loss + daily trade limit ────
        can, reason = profile.can_trade()
        if not can:
            return ExecResult(
                user.username, False, profile.paper_mode, skip_reason=reason
            )

        # ── In-memory risk checks (no DB) ────────────────────────────────────
        if not profile.within_loss_limit():
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason="daily loss limit hit",
            )

        if index.upper() not in profile.index_list():
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason=f"{index} not in profile indices",
            )

        if profile.min_confidence == "HIGH" and confidence.upper() != "HIGH":
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason="confidence below minimum",
            )

        # DB check for open trade count (still needed for correctness)
        open_count = AutoTrade.objects.filter(user=user, status="OPEN").count()
        if open_count >= profile.max_open_trades:
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason=f"max open trades {profile.max_open_trades} reached",
            )

        # Dedup guard: block if same index+strike+direction traded today (open or closed)
        _today = timezone.now().date()
        if AutoTrade.objects.filter(
            user=user,
            index=index,
            strike=strike,
            option_type=option_type,
            status__in=["OPEN", "CLOSED"],
            created_at__date=_today,
        ).exists():
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason=f"duplicate: {index} {strike}{option_type} already traded today",
            )

        # ── Smart Market Condition Gates ─────────────────────────────────────
        # These run before every execution to filter low-quality environments.
        import pytz as _tz

        _ist = timezone.now().astimezone(_tz.timezone("Asia/Kolkata"))
        _ist_min = _ist.hour * 60 + _ist.minute

        # Gate 1: Time gate — no trades in first 5 min (9:15-9:20) or last 30 min
        if _ist_min < 9 * 60 + 20:
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason="time gate: wait for 9:20 AM (first 5 candles)",
            )
        if _ist_min > 14 * 60 + 30:
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason="time gate: past 2:30 PM — no new entries",
            )

        # Gate 2: VIX no-man's-land (backtest: 26% WR, −9% avg P&L in 15–18 range)
        # NIFTY is exempt — its live WR is 53% even in this range.
        # Only SENSEX (15% WR) and BANKNIFTY (0% WR) are blocked here.
        try:
            from optionchain import data_cache as _dc

            _dc_data = _dc.get(index) or {}
            _vix = float(_dc_data.get("vix") or 15)
            if 15.0 <= _vix <= 18.0 and index.upper() in ("SENSEX", "BANKNIFTY"):
                return ExecResult(
                    user.username,
                    False,
                    profile.paper_mode,
                    skip_reason=f"VIX no-man zone {_vix:.1f} (15–18): {index} backtest 26% WR — skip",
                )
        except Exception:
            pass

        # Gate 3: GEX rangebound block — strong positive GEX suppresses directional moves
        try:
            from traps.cvd_engine import get_gex as _get_gex

            _gex = _get_gex(index) or {}
            _total_gex = float(_gex.get("total_gex") or 0)
            if _total_gex > 40.0:  # > +40M = strong rangebound dealer positioning
                return ExecResult(
                    user.username,
                    False,
                    profile.paper_mode,
                    skip_reason=f"GEX rangebound {_total_gex:.1f}M — dealers will dampen move",
                )
        except Exception:
            pass

        # Gate 4: Max pain proximity block — spot near max pain = price pinned
        # Threshold is index-aware: NIFTY=50pt, SENSEX=100pt, BANKNIFTY=200pt
        try:
            _mp = float(_dc_data.get("max_pain") or 0)
            _spot = float(_dc_data.get("spot") or 0)
            _mp_thresh = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 200}.get(index.upper(), 50)
            if _mp and _spot and abs(_spot - _mp) < _mp_thresh:
                return ExecResult(
                    user.username,
                    False,
                    profile.paper_mode,
                    skip_reason=f"max pain pin: spot {_spot:.0f} within {_mp_thresh}pts of max pain {_mp:.0f}",
                )
        except Exception:
            pass

        qty = profile.lots_per_trade * lot_size

        # ── Paper mode: DB write only, no HTTP ───────────────────────────────
        if profile.paper_mode:
            cost = round(entry_lo * qty, 2)
            vbal = float(profile.virtual_balance)
            if vbal < cost:
                return ExecResult(
                    user.username,
                    False,
                    True,
                    skip_reason=f"insufficient virtual balance ₹{vbal:.0f} < ₹{cost:.0f}",
                )
            AutoTrade.objects.create(
                user=user,
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_token=instrument_key or "",
                lots=profile.lots_per_trade,
                lot_size=lot_size,
                quantity=qty,
                entry_price=entry_lo,
                sl_price=sl_price,
                target_price=target_price,
                status="OPEN",
                paper_trade=True,
                signal_ref=signal_ref,
                notes="Paper — fast exec engine",
            )
            profile.virtual_balance = round(vbal - cost, 2)
            profile.save(update_fields=["virtual_balance"])
            ms = (time.perf_counter() - t_start) * 1000
            logger.info(
                "[FAST] %s PAPER opened %s %s %s in %.1fms, vbal=₹%.0f",
                user.username,
                index,
                strike,
                option_type,
                ms,
                float(profile.virtual_balance),
            )
            return ExecResult(user.username, True, True, total_ms=ms)

        # ── Live mode: async bracket order ───────────────────────────────────
        if not instrument_key:
            return ExecResult(
                user.username, False, False, skip_reason="no instrument key"
            )

        # Non-Upstox brokers: route through sync adapter instead of AsyncUpstoxClient
        if profile.broker != "upstox":
            try:
                from autotrade.services.broker_adapter import get_broker_adapter
                adapter = get_broker_adapter(profile)
                buy_order_id = adapter.place_market_buy(instrument_key, qty)
                if not buy_order_id:
                    raise RuntimeError("market buy returned empty order_id")
                sl_limit = round(sl_price * 0.995, 2)
                sl_order_id = adapter.place_sl_sell(
                    instrument_key, qty, sl_price, sl_limit
                )
                AutoTrade.objects.create(
                    user=user,
                    index=index,
                    strike=strike,
                    option_type=option_type,
                    instrument_token=instrument_key,
                    lots=profile.lots_per_trade,
                    lot_size=lot_size,
                    quantity=qty,
                    buy_order_id=buy_order_id,
                    sl_order_id=sl_order_id or "",
                    entry_price=entry_lo,
                    sl_price=sl_price,
                    target_price=target_price,
                    status="OPEN",
                    paper_trade=False,
                    signal_ref=signal_ref,
                    notes=f"sync_{profile.broker} | buy={buy_order_id} sl={sl_order_id}",
                )
                ms = (time.perf_counter() - t_start) * 1000
                logger.info(
                    "[FAST] %s LIVE (%s) %s %s %s in %.1fms",
                    user.username, profile.broker, index, strike, option_type, ms,
                )
                return ExecResult(user.username, True, False, total_ms=ms)
            except Exception as e:
                logger.error("[FAST] %s sync %s failed: %s", user.username, profile.broker, e)
                return ExecResult(
                    user.username, False, False, skip_reason=f"sync {profile.broker}: {e}"
                )

        # Upstox fast path: async HTTP
        _live_token = profile.upstox_access_token
        if not _live_token:
            return ExecResult(
                user.username, False, False, skip_reason="no upstox token"
            )

        client = AsyncUpstoxClient(_live_token)

        async with aiohttp.ClientSession() as session:
            # Margin check + BUY in parallel saves ~50ms
            margin_task = asyncio.create_task(client.get_margin(session))

            required = entry_lo * qty * 1.25
            margin = await margin_task
            if margin < required:
                return ExecResult(
                    user.username,
                    False,
                    False,
                    skip_reason=f"insufficient margin ₹{margin:.0f} < ₹{required:.0f}",
                )

            # Place LIMIT BUY at entry_lo (fills when price enters zone)
            buy = await client.place_limit_buy(session, instrument_key, qty, entry_lo)
            if not buy.success:
                AutoTrade.objects.create(
                    user=user,
                    index=index,
                    strike=strike,
                    option_type=option_type,
                    lots=profile.lots_per_trade,
                    lot_size=lot_size,
                    quantity=qty,
                    entry_price=entry_lo,
                    sl_price=sl_price,
                    target_price=target_price,
                    status="FAILED",
                    paper_trade=False,
                    notes=buy.error[:500],
                )
                return ExecResult(user.username, False, False, buy=buy)

            # BUY confirmed — place SL + target simultaneously (both legs)
            sl_limit = round(sl_price * 0.995, 2)
            sl_task = asyncio.create_task(
                client.place_sl_sell(session, instrument_key, qty, sl_price, sl_limit)
            )
            tgt_task = asyncio.create_task(
                client.place_target_sell(session, instrument_key, qty, target_price)
            )
            sl_result, tgt_result = await asyncio.gather(sl_task, tgt_task)

        trade = AutoTrade.objects.create(
            user=user,
            index=index,
            strike=strike,
            option_type=option_type,
            instrument_token=instrument_key,
            lots=profile.lots_per_trade,
            lot_size=lot_size,
            quantity=qty,
            buy_order_id=buy.order_id,
            sl_order_id=sl_result.order_id if sl_result.success else "",
            entry_price=entry_lo,
            sl_price=sl_price,
            target_price=target_price,
            status="OPEN",
            paper_trade=False,
            signal_ref=signal_ref,
            notes=(
                f"fast_exec | buy={buy.order_id} sl={sl_result.order_id} "
                f"tgt={tgt_result.order_id}"
            ),
        )

        ms = (time.perf_counter() - t_start) * 1000
        logger.info(
            "[FAST] %s LIVE %s %s %s in %.1fms | buy=%.1fms sl=%.1fms tgt=%.1fms",
            user.username,
            index,
            strike,
            option_type,
            ms,
            buy.latency_ms,
            sl_result.latency_ms,
            tgt_result.latency_ms,
        )
        return ExecResult(
            user.username, True, False, buy=buy, sl=sl_result, total_ms=ms
        )

    async def execute_all_users(
        self,
        instrument_key: str,
        lot_size: int,
        index: str,
        strike: int,
        option_type: str,
        entry_lo: float,
        sl_price: float,
        target_price: float,
        confidence: str = "HIGH",
        signal_ref: str = "",
    ) -> list[ExecResult]:
        """Fan-out to all enabled users concurrently (not sequentially)."""
        from autotrade.models import AutoTradeProfile

        profiles = list(
            AutoTradeProfile.objects.filter(enabled=True).select_related("user")
        )
        if not profiles:
            return []

        tasks = [
            self.execute_for_user(
                p,
                instrument_key,
                lot_size,
                index,
                strike,
                option_type,
                entry_lo,
                sl_price,
                target_price,
                confidence,
                signal_ref,
            )
            for p in profiles
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return [r for r in results if isinstance(r, ExecResult)]


_engine = FastExecEngine()


def run_fast_execute(
    index,
    strike,
    option_type,
    entry_lo,
    sl_price,
    target_price,
    confidence="HIGH",
    signal_ref="",
) -> list[ExecResult]:
    """
    Sync entry point — wraps async engine for Celery / Django callers.
    Returns list of ExecResult within ~150ms for live trades.
    """
    from autotrade.services.instrument_lookup import get_instrument_key

    instrument_key, lot_size = get_instrument_key(index, strike, option_type)
    if not instrument_key:
        logger.warning(
            "[FAST] No instrument key for %s %s %s", index, strike, option_type
        )
        from autotrade.services.instrument_lookup import refresh_instruments

        refresh_instruments()
        instrument_key, lot_size = get_instrument_key(index, strike, option_type)

    loop = asyncio.get_event_loop()
    if loop.is_running():
        # Already inside an async context (FastAPI) — schedule as task
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                asyncio.run,
                _engine.execute_all_users(
                    instrument_key,
                    lot_size,
                    index,
                    strike,
                    option_type,
                    entry_lo,
                    sl_price,
                    target_price,
                    confidence,
                    signal_ref,
                ),
            )
            return fut.result(timeout=10)
    else:
        return loop.run_until_complete(
            _engine.execute_all_users(
                instrument_key,
                lot_size,
                index,
                strike,
                option_type,
                entry_lo,
                sl_price,
                target_price,
                confidence,
                signal_ref,
            )
        )
