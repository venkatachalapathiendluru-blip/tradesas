"""
Fast async order execution for AutoTrade.
Replaces blocking requests+Celery with aiohttp for ~10x lower latency.
Architecture:
  signal fires → FastExecEngine.execute() → async HTTP to Upstox → ~80-150ms
"""

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import aiohttp
from asgiref.sync import sync_to_async

logger = logging.getLogger(__name__)

BASE = "https://api.upstox.com/v2"


def _order_proxy():
    """Static-IP order proxy (UPSTOX_ORDER_PROXY) or None — see upstox_orders.order_proxy."""
    from .upstox_orders import order_proxy

    return order_proxy() or None
TIMEOUT = aiohttp.ClientTimeout(total=5, connect=2)


def _user_scoped_request_key(user_id, index, strike, option_type, signal_ref, idempotency_key):
    """User-scoped execution identity for the fast path.

    - Caller-provided ``idempotency_key`` (e.g. the FastAPI route) is
      namespaced by user.id, so one shared request key can never collide on
      the globally-unique ``AutoTrade.idempotency_key`` column across users.
    - Otherwise derive the SAME deterministic key as the legacy Celery path
      (user:index:strike:otype:signal_ref:date), so retries and concurrent
      workers of one logical signal reuse one identity.

    Both flavours are clamped to <=100 chars (< unique field max 128).
    """
    if idempotency_key:
        key = f"{user_id}:{idempotency_key}"
        if len(key) > 100:
            key = f"{user_id}:" + hashlib.sha1(idempotency_key.encode("utf-8")).hexdigest()[:32]
        return key
    from ..tasks import _execution_request_key

    return _execution_request_key(user_id, index, strike, option_type, signal_ref or "")


@dataclass
class OrderResult:
    success: bool
    order_id: str = ""
    error: str = ""
    latency_ms: float = 0.0
    # order_outcome: ACCEPTED / REJECTED / NOT_SENT / UNKNOWN ("" = not
    # classified, e.g. test stand-ins — the error text decides then).
    outcome: str = ""


def _order_result(result: dict, ms: float) -> OrderResult:
    """ACCEPTED only with an order id; an unclear reply is UNKNOWN, never a
    refusal (audit B1)."""
    from autotrade.services.order_outcome import ACCEPTED, classify_reply

    order_id, outcome = classify_reply(result)
    if order_id:
        return OrderResult(True, order_id, latency_ms=ms, outcome=ACCEPTED)
    return OrderResult(
        False,
        error=str(result.get("errors") or result.get("message", "")) if isinstance(result, dict) else str(result),
        latency_ms=ms,
        outcome=outcome,
    )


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

    # Set by the caller to the AutoTrade id so every leg carries its per-trade
    # tag (order_outcome.order_tag) and can be found after a lost reply.
    trade_id: int | None = None

    def _tag(self, kind: str, legacy: str) -> str:
        from autotrade.services.order_outcome import order_tag

        return order_tag(kind, self.trade_id) if self.trade_id else legacy

    def __init__(self, token: str):
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _post(
        self, session: aiohttp.ClientSession, path: str, payload: dict
    ) -> dict:
        from autotrade.services.order_outcome import NOT_SENT, UNKNOWN, classify_http

        t0 = time.perf_counter()
        try:
            async with session.post(
                f"{BASE}{path}", json=payload, headers=self._headers, timeout=TIMEOUT,
                proxy=_order_proxy(),
            ) as r:
                try:
                    data = await r.json(content_type=None)
                except Exception:  # noqa: BLE001 - unreadable body
                    data = None
                ms = (time.perf_counter() - t0) * 1000
                if not isinstance(data, dict):
                    return {"status": "error", "message": f"unreadable reply (HTTP {r.status})",
                            "outcome": UNKNOWN if r.status < 400 else classify_http(r.status)}
                logger.debug("POST %s → %dms status=%s", path, ms, data.get("status"))
                if data.get("status") != "success" and r.status >= 400:
                    data.setdefault("outcome", classify_http(r.status))
                return data
        except asyncio.TimeoutError:
            # The request may have reached the broker: the order may exist.
            return {"status": "error", "message": "timeout", "outcome": UNKNOWN}
        except aiohttp.ClientConnectorError as e:
            # No connection to the proxy/broker was made — nothing was sent.
            return {"status": "error", "message": str(e), "outcome": NOT_SENT}
        except Exception as e:
            return {"status": "error", "message": str(e), "outcome": UNKNOWN}

    async def _get(
        self, session: aiohttp.ClientSession, path: str, params: dict = None
    ) -> dict:
        try:
            async with session.get(
                f"{BASE}{path}", params=params, headers=self._headers, timeout=TIMEOUT,
                proxy=_order_proxy(),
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
                "tag": self._tag("B", "TA_FAST"),
                "instrument_token": instrument_token,
                "order_type": "LIMIT",
                "transaction_type": "BUY",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )
        return _order_result(result, (time.perf_counter() - t0) * 1000)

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
                "tag": self._tag("S", "TA_SL"),
                "instrument_token": instrument_token,
                "order_type": "SL",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": round(trigger, 2),
                "is_amo": False,
            },
        )
        return _order_result(result, (time.perf_counter() - t0) * 1000)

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
                "tag": self._tag("G", "TA_TGT"),
                "instrument_token": instrument_token,
                "order_type": "LIMIT",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )
        return _order_result(result, (time.perf_counter() - t0) * 1000)

    async def cancel_order(self, session: aiohttp.ClientSession, order_id: str) -> bool:
        try:
            async with session.delete(
                f"{BASE}/order/cancel",
                params={"order_id": order_id},
                headers=self._headers,
                timeout=TIMEOUT,
                proxy=_order_proxy(),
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
        idempotency_key: str = "",
        target1_price: float | None = None,
    ) -> ExecResult:
        """Execute a single user's trade, async-safe.

        The caller awaits us from a running event loop (FastAPI
        ``execute_fast``, strategy engines) where Django's ``async_unsafe``
        guard forbids synchronous ORM. The entire per-user flow therefore runs
        on a loop-free worker thread via ``sync_to_async`` (thread-sensitive —
        all DB access for the loop is serialized on one dedicated thread); the
        broker HTTP bracket is driven on a short-lived private event loop on
        that same thread (see ``_upstox_broker_flow``). The durable-intent +
        idempotency guarantees are unchanged.
        """
        return await sync_to_async(self._execute_for_user_sync)(
            profile,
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
            idempotency_key,
            target1_price,
        )

    def _execute_for_user_sync(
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
        idempotency_key: str = "",
        target1_price: float | None = None,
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

        # Gate 0: closed day — weekend or exchange holiday
        from marketdata.holidays import closed_day_reason

        _closed = closed_day_reason(_ist.date())
        if _closed:
            return ExecResult(user.username, False, profile.paper_mode, skip_reason=_closed)

        # Gate 0b: event protection (shared gate; fails closed) — paper AND live
        from autotrade.services.buyer_protection import event_entry_gate

        _ev_ok, _ev_reason = event_entry_gate()
        if not _ev_ok:
            return ExecResult(user.username, False, profile.paper_mode, skip_reason=_ev_reason)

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

            from optionchain import vix as _vixmod

            _dc_data = _dc.get(index) or {}
            # Missing VIX keeps its existing effect (default 15 → inside the
            # zone → skip) but the reason no longer claims a VIX reading.
            _vix, _vix_status = _vixmod.for_decision(_dc_data, 15.0)
            if 15.0 <= _vix <= 18.0 and index.upper() in ("SENSEX", "BANKNIFTY"):
                return ExecResult(
                    user.username,
                    False,
                    profile.paper_mode,
                    skip_reason=(
                        f"VIX no-man zone {_vix:.1f} (15–18): {index} backtest 26% WR — skip"
                        if _vix_status == _vixmod.AVAILABLE else
                        f"VIX {_vix_status}: no-man-zone filter applied with the default 15.0 — skip"
                    ),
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

        from autotrade.services.buyer_protection import configured_lots

        _lots = configured_lots(profile, entry_lo, sl_price, lot_size)
        if _lots <= 0:
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason="trading capital cannot fund 1 lot",
            )
        qty = _lots * lot_size

        # Real-money gate: this bracket places SL + target SELL legs (each FULL
        # qty) as soon as the LIMIT BUY is merely ACCEPTED, not filled — an
        # unfilled BUY or a leftover leg can leave the account net-short, and
        # the SL-limit band is only 0.5%. Live entries go through the guarded
        # legacy path (market BUY → SL, force-close on SL failure). Blocked in
        # code (services.live_policy) until the bracket is redesigned; the
        # AUTOTRADE_FAST_LIVE_BRACKET setting alone no longer re-enables it.
        from django.conf import settings as _dj_settings

        from .live_policy import live_path_block

        _fast_block = live_path_block("fast_engine")
        if not profile.paper_mode and (
            _fast_block or not getattr(_dj_settings, "AUTOTRADE_FAST_LIVE_BRACKET", False)
        ):
            return ExecResult(
                user.username, False, False,
                skip_reason=_fast_block or "fast live bracket disabled (AUTOTRADE_FAST_LIVE_BRACKET=False)",
            )

        # Shared cross-worker claim complements the DB guard (SQLite cannot
        # provide select_for_update row locks for simultaneous engine signals).
        from .quote_gate import claim_daily_contract

        if not claim_daily_contract(user.pk, index, strike, option_type):
            return ExecResult(
                user.username,
                False,
                profile.paper_mode,
                skip_reason=f"same-day contract already claimed: {index} {strike}{option_type}",
            )

        # ── Paper mode: DB write only, no HTTP ───────────────────────────────
        if profile.paper_mode:
            # Book at what a real buy would pay (ask / LTP + spread), not the
            # bottom of the entry zone — that was always the best case.
            from autotrade.services.paper_fill import entry_fill
            from autotrade.tasks import _entry_quote

            try:
                _q, _qm = _entry_quote(index, strike, option_type, instrument_key=instrument_key or None)
            except Exception:
                _q, _qm = None, {}
            if not _q:
                # No live quote → no paper fill, as a live order would be
                # refused. Filling at the zone bottom booked prices that may
                # never have traded.
                return ExecResult(
                    user.username,
                    False,
                    True,
                    skip_reason=f"no live quote for {index} {strike}{option_type} ({_qm.get('reason') or 'unavailable'})",
                )
            entry_lo = entry_fill(_q, _qm)
            # Stop cap (stop_cap.py) against the ACTUAL fill, as the Celery
            # paper paths do since cf1a410: the caller capped against the zone
            # bottom, so a fill near the top of the zone carried more risk
            # (S421, 12 Oct: fill 105.52, stop 90.7 = 14%).
            try:
                from autotrade.services.signal_sources import source_for_signal_ref
                from autotrade.services.stop_cap import cap_stop

                sl_price = cap_stop(entry_lo, sl_price, source_for_signal_ref(signal_ref) or "TREND")
            except Exception as _cap_exc:
                logger.warning("[FAST] paper stop cap failed for %s: %s", user.username, _cap_exc)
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
                lots=_lots,
                lot_size=lot_size,
                quantity=qty,
                entry_price=entry_lo,
                sl_price=sl_price,
                target_price=target_price,
                t1_price=(
                    float(target1_price)
                    if target1_price is not None
                    else round((float(entry_lo) + float(target_price)) / 2, 2)
                ),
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

        # ── Engine stage: real money only for LIVE-stage engines ─────────────
        from autotrade.services.engine_stage import allows as _stage_allows
        from autotrade.services.signal_sources import source_for_signal_ref

        _ok_live, _why_live = _stage_allows(source_for_signal_ref(signal_ref) or "TREND", live=True)
        if not _ok_live:
            return ExecResult(user.username, False, False, skip_reason=f"engine not live-ready: {_why_live}")

        # ── Live mode: async bracket order ───────────────────────────────────
        # FAIL-CLOSED gate stack — every live order must pass ALL of these:
        #   1. Execution guard (WS heartbeat, Redis chain freshness, circuit breakers)
        #   2. Live readiness (subscription, risk agreement, broker token, kill switch)
        #   3. Quote gate (genuine, fresh, provenance-tagged exact-instrument LTP)
        #   4. Idempotency claim (one execution per request key)
        from .quote_gate import claim_idempotency, get_live_quote, validate_execution_context

        try:
            from .execution_guard import pre_trade_gate
            _gate_ok, _gate_reason = pre_trade_gate(index, paper_trade=False)
            if not _gate_ok:
                return ExecResult(user.username, False, False, skip_reason=f"execution guard: {_gate_reason}")
        except Exception as _ge_exc:
            return ExecResult(
                user.username, False, False,
                skip_reason=f"execution guard error (fail-closed): {_ge_exc}",
            )

        try:
            from .live_readiness import live_readiness, notify_not_ready
            _ready, _issues = live_readiness(user, profile)
            if not _ready:
                notify_not_ready(user, _issues, context="fast execution")
                return ExecResult(
                    user.username, False, False,
                    skip_reason="live readiness: " + "; ".join(i["code"] for i in _issues),
                )
        except Exception as _lr_exc:
            return ExecResult(
                user.username, False, False,
                skip_reason=f"live readiness error (fail-closed): {_lr_exc}",
            )

        _ctx_ok, _ctx_reason = validate_execution_context(instrument_key, index, strike, option_type)
        if not _ctx_ok:
            return ExecResult(user.username, False, False, skip_reason=_ctx_reason)

        try:
            quote = get_live_quote(instrument_key, index)
        except Exception as _qe_exc:
            return ExecResult(
                user.username, False, False,
                skip_reason=f"quote gate error (fail-closed): {_qe_exc}",
            )
        if not quote.allowed:
            return ExecResult(user.username, False, False, skip_reason=quote.reason)

        # ── Durable execution identity + idempotent BUY (P0-2 parity) ────────
        request_key = _user_scoped_request_key(
            user.id, index, strike, option_type, signal_ref, idempotency_key
        )

        # Existing durable intent (DB survives Redis TTL) → NEVER re-submit.
        existing = AutoTrade.objects.filter(
            user=user, idempotency_key=request_key
        ).first()
        if existing:
            if (
                existing.execution_state in ("PENDING", "SUBMITTING", "VALIDATING")
                and not existing.buy_order_id
            ):
                # Prior run died between intent-create and order-id persist; the
                # broker MIGHT hold this order. Promote for reconciliation. The
                # BUY is NOT re-submitted.
                existing.execution_state = "UNKNOWN"
                existing.status = "BROKER_FAILED"
                existing.notes = (
                    (existing.notes or "")
                    + " | retry hit pending intent — promoted to UNKNOWN (no re-submit)"
                )
                existing.save(update_fields=["execution_state", "status", "notes"])
            return ExecResult(
                user.username,
                False,
                False,
                skip_reason=(
                    f"execution intent {request_key} exists ({existing.execution_state}) "
                    f"— no re-submit"
                ),
            )

        if not claim_idempotency(str(user.id), request_key):
            return ExecResult(user.username, False, False, skip_reason="duplicate or pending execution request")
        if not instrument_key:
            return ExecResult(
                user.username, False, False, skip_reason="no instrument key"
            )

        # Broker instrument: the Upstox key drives the quote feed; orders for
        # Dhan must carry Dhan's numeric security_id (SEGMENT:SECURITY_ID).
        _order_key = instrument_key
        if profile.broker == "dhan":
            from autotrade.services.dhan_instrument import (
                find_dhan_instrument,
                refresh_dhan_master,
            )

            _d_id, _d_seg, _d_lot = find_dhan_instrument(index, strike, option_type)
            if not _d_id:
                refresh_dhan_master()
                _d_id, _d_seg, _d_lot = find_dhan_instrument(index, strike, option_type)
            if not _d_id:
                return ExecResult(
                    user.username, False, False,
                    skip_reason="Dhan instrument not found in scrip master",
                )
            _order_key = f"{_d_seg}:{_d_id}"

        # Durable intent BEFORE any broker call: a broker order is only ever
        # submitted after this AutoTrade row exists, so every outcome is
        # reconcileable and no retry can double-submit. Fail-closed on error —
        # a DB failure here means broker NOT called.
        try:
            trade = AutoTrade.objects.create(
                user=user,
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_token=_order_key,
                lots=_lots,
                lot_size=lot_size,
                quantity=qty,
                entry_price=entry_lo,
                sl_price=sl_price,
                target_price=target_price,
                t1_price=(
                    float(target1_price)
                    if target1_price is not None
                    else round((float(entry_lo) + float(target_price)) / 2, 2)
                ),
                status="PENDING",
                execution_state="SUBMITTING",
                idempotency_key=request_key,
                paper_trade=False,
                signal_ref=signal_ref or "",
            )
        except Exception as _intent_exc:
            return ExecResult(
                user.username, False, False,
                skip_reason=f"durable intent create failed — broker NOT called: {_intent_exc}",
            )

        # Non-Upstox brokers: route through sync adapter instead of AsyncUpstoxClient
        if profile.broker != "upstox":
            try:
                from autotrade.services.broker_adapter import get_broker_adapter

                adapter = get_broker_adapter(profile)
                buy_order_id = adapter.place_market_buy(_order_key, qty)
                if not buy_order_id:
                    trade.execution_state = "REJECTED"
                    trade.status = "FAILED"
                    trade.notes = (trade.notes or "") + " | BUY rejected by broker"
                    trade.save(update_fields=["execution_state", "status", "notes"])
                    return ExecResult(
                        user.username, False, False, skip_reason="sync buy returned empty order_id"
                    )
                sl_limit = round(sl_price * 0.995, 2)
                sl_order_id = adapter.place_sl_sell(
                    _order_key, qty, sl_price, sl_limit
                )
                try:
                    trade.buy_order_id = buy_order_id
                    trade.sl_order_id = sl_order_id or ""
                    trade.execution_state = "ACCEPTED"
                    trade.status = "OPEN"
                    trade.notes = f"sync_{profile.broker} | buy={buy_order_id} sl={sl_order_id}"
                    trade.save(
                        update_fields=[
                            "buy_order_id", "sl_order_id", "execution_state", "status", "notes",
                        ]
                    )
                except Exception as _db_exc:
                    # Broker already holds the BUY; DB write failed → reconcile,
                    # never re-submit.
                    trade.execution_state = "UNKNOWN"
                    trade.status = "BROKER_FAILED"
                    trade.notes = (
                        (trade.notes or "")
                        + f" | post-accept DB write failed: {_db_exc} (reconciliation required)"
                    )
                    trade.save(update_fields=["execution_state", "status", "notes"])
                    return ExecResult(
                        user.username, False, False,
                        skip_reason="post-accept DB write failed — marked UNKNOWN",
                    )
                ms = (time.perf_counter() - t_start) * 1000
                logger.info(
                    "[FAST] %s LIVE (%s) %s %s %s in %.1fms",
                    user.username, profile.broker, index, strike, option_type, ms,
                )
                return ExecResult(user.username, True, False, total_ms=ms)
            except Exception as e:
                # Outcome may be unknown (broker could have accepted the BUY) —
                # mark UNKNOWN and never Blind re-submit.
                if trade.status == "PENDING":
                    trade.execution_state = "UNKNOWN"
                    trade.status = "BROKER_FAILED"
                    trade.notes = (
                        (trade.notes or "")
                        + f" | uncertain_submission | {str(e)[:300]}"
                    )
                    trade.save(update_fields=["execution_state", "status", "notes"])
                logger.error("[FAST] %s sync %s failed: %s", user.username, profile.broker, e)
                return ExecResult(
                    user.username, False, False, skip_reason=f"sync {profile.broker}: {e}"
                )

        # Upstox fast path: async HTTP
        _live_token = profile.upstox_access_token
        if not _live_token:
            trade.execution_state = "FAILED"
            trade.status = "FAILED"
            trade.notes = (trade.notes or "") + " | no upstox token"
            trade.save(update_fields=["execution_state", "status", "notes"])
            return ExecResult(
                user.username, False, False, skip_reason="no upstox token"
            )

        client = AsyncUpstoxClient(_live_token)
        client.trade_id = trade.id

        # Broke HTTP bracket runs on a short-lived private event loop inside
        # this loop-free worker thread (see ``execute_for_user``). Margin +
        # LIMIT BUY + SL/target legs share one aiohttp session.
        buy, sl_result, tgt_result, margin = asyncio.run(
            self._upstox_broker_flow(
                client, instrument_key, qty, entry_lo, sl_price, target_price
            )
        )
        required = entry_lo * qty * 1.25
        if buy is None:
            # Margin shortfall — broker never reached.
            trade.execution_state = "FAILED"
            trade.status = "FAILED"
            trade.notes = (
                (trade.notes or "")
                + f" | insufficient margin ₹{margin:.0f} < ₹{required:.0f}"
            )
            trade.save(update_fields=["execution_state", "status", "notes"])
            return ExecResult(
                user.username,
                False,
                False,
                skip_reason=f"insufficient margin ₹{margin:.0f} < ₹{required:.0f}",
            )

        if not buy.success:
            from autotrade.services.order_outcome import NOT_SENT, REJECTED

            # Only a definite refusal / unsent request is a failure; anything
            # else may exist at the broker (the outcome-less fallback keeps the
            # previous text match for unclassified results).
            _ambiguous = buy.outcome not in (REJECTED, NOT_SENT) if buy.outcome else (
                "timeout" in (buy.error or "").lower() or "eof" in (buy.error or "").lower()
            )
            trade.execution_state = "UNKNOWN" if _ambiguous else "REJECTED"
            trade.status = "BROKER_FAILED" if _ambiguous else "FAILED"
            trade.notes = (trade.notes or "") + (
                f" | uncertain_submission | {buy.error[:300]}" if _ambiguous
                else f" | {buy.error[:500]}"
            )
            trade.save(update_fields=["execution_state", "status", "notes"])
            return ExecResult(user.username, False, False, buy=buy)

        # Broker BUY ACCEPTED → persist order ids. ACCEPTED ≠ FILLED (fill is
        # verified separately). A DB write failure here leaves a live broker
        # order → mark UNKNOWN for reconciliation; NEVER re-submit.
        try:
            trade.buy_order_id = buy.order_id
            trade.sl_order_id = sl_result.order_id if sl_result.success else ""
            trade.execution_state = "ACCEPTED"
            trade.status = "OPEN"
            trade.notes = (
                f"fast_exec | buy={buy.order_id} sl={sl_result.order_id} "
                f"tgt={tgt_result.order_id}"
            )
            trade.save(
                update_fields=["buy_order_id", "sl_order_id", "execution_state", "status", "notes"]
            )
        except Exception as _db_exc:
            trade.execution_state = "UNKNOWN"
            trade.status = "BROKER_FAILED"
            trade.notes = (
                (trade.notes or "")
                + f" | post-accept DB write failed: {_db_exc} (reconciliation required)"
            )
            try:
                trade.save(update_fields=["execution_state", "status", "notes"])
            except Exception:
                pass
            return ExecResult(
                user.username, False, False,
                skip_reason="post-accept DB write failed — marked UNKNOWN",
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

    async def _upstox_broker_flow(
        self,
        client: AsyncUpstoxClient,
        instrument_key: str,
        qty: int,
        entry_lo: float,
        sl_price: float,
        target_price: float,
    ):
        """Full async Upstox bracket: margin check + LIMIT BUY + SL/target legs.

        Returns ``(buy_result, sl_result, tgt_result, margin)``:
        - ``buy_result is None`` when margin was insufficient (no BUY attempted);
        - ``buy_result.success is False`` when the BUY was rejected / timed out;
        - otherwise the accepted BUY plus the SL/target leg results.

        Runs on a short-lived private event loop on the loop-free worker thread
        that hosts ``_execute_for_user_sync``.
        """
        async with aiohttp.ClientSession() as session:
            # Margin check + BUY in parallel saves ~50ms
            margin_task = asyncio.create_task(client.get_margin(session))

            required = entry_lo * qty * 1.25
            margin = await margin_task
            if margin < required:
                return None, None, None, margin

            # Place LIMIT BUY at entry_lo (fills when price enters zone)
            buy = await client.place_limit_buy(session, instrument_key, qty, entry_lo)
            if not buy.success:
                return buy, None, None, margin

            # BUY confirmed — place SL + target simultaneously (both legs)
            sl_limit = round(sl_price * 0.995, 2)
            sl_task = asyncio.create_task(
                client.place_sl_sell(session, instrument_key, qty, sl_price, sl_limit)
            )
            tgt_task = asyncio.create_task(
                client.place_target_sell(session, instrument_key, qty, target_price)
            )
            sl_result, tgt_result = await asyncio.gather(sl_task, tgt_task)
            return buy, sl_result, tgt_result, margin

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
        idempotency_key: str = "",
        target1_price: float | None = None,
    ) -> list[ExecResult]:
        """Fan-out to all enabled users concurrently (not sequentially).

        ``idempotency_key`` (caller-provided, e.g. the FastAPI route) is
        passed through — ``execute_for_user`` user-scopes it so one shared key
        never collides across users.
        """
        from autotrade.models import AutoTradeProfile

        # The profile ORM query must be async-safe too — this is awaited from a
        # running event loop (FastAPI / strategy engines).
        from autotrade.services.signal_sources import profile_wants, source_for_signal_ref

        def _load_profiles():
            # Only users who ticked the engine behind a canonical signal ref.
            src = source_for_signal_ref(signal_ref)
            return [
                p
                for p in AutoTradeProfile.objects.filter(enabled=True).select_related("user")
                if profile_wants(p, src)
            ]

        profiles = await sync_to_async(_load_profiles)()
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
                idempotency_key,
                target1_price,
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
    expiry=None,
    instrument_key="",
    lot_size=None,
    target1_price=None,
) -> list[ExecResult]:
    """
    Sync entry point — wraps async engine for Celery / Django callers.
    Returns list of ExecResult within ~150ms for live trades.
    """
    from autotrade.services.instrument_lookup import get_instrument_key

    # Prefer the accepted immutable contract identity passed from the signal
    # engine. Only when absent (historical/manual callers) resolve from the
    # instrument cache — that resolve is an execution-time decision, not the
    # accepted contract.
    if not instrument_key or not lot_size:
        _found_key, _found_lot = get_instrument_key(index, strike, option_type)
        instrument_key = instrument_key or _found_key
        lot_size = lot_size or _found_lot
    if not instrument_key:
        logger.warning(
            "[FAST] No instrument key for %s %s %s", index, strike, option_type
        )
        from autotrade.services.instrument_lookup import refresh_instruments

        refresh_instruments()
        _found_key, _found_lot = get_instrument_key(index, strike, option_type)
        instrument_key = instrument_key or _found_key
        lot_size = lot_size or _found_lot

    # Python 3.10+: asyncio.get_running_loop() raises RuntimeError when no loop is running.
    # In Celery workers (sync threads) there is no running loop — skip async path entirely
    # to avoid Django SynchronousOnlyOperation errors from within the coroutine.
    import concurrent.futures
    try:
        asyncio.get_running_loop()
        _loop_running = True
    except RuntimeError:
        _loop_running = False

    if not _loop_running:
        # Celery / sync Django context — return empty to let Celery fall through to legacy
        return []

    # FastAPI / async context — run in a fresh thread so asyncio.run() is safe
    coro = _engine.execute_all_users(
        instrument_key, lot_size, index, strike, option_type,
        entry_lo, sl_price, target_price, confidence, signal_ref,
        target1_price=target1_price,
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=10)
