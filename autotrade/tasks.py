"""
AutoTrade Celery tasks.

execute_auto_trade   — called by signal engine; fans out to all enabled users
monitor_positions    — runs every 60s; checks SL/target for paper + live trades
refresh_instruments  — runs daily at 8:45 AM; refreshes Upstox instrument cache
eod_close_all        — runs at 3:24 PM; closes open positions before the broker square-off
"""

import hashlib
import logging
import re
from decimal import Decimal, InvalidOperation
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


def _execution_request_key(user_id, index, strike, option_type, signal_ref, on_date=None):
    """
    Deterministic per-user execution identity for one logical signal trade.

    Scoped by user + instrument + signal_ref + trading date so that:
      - a Celery autoretry / duplicate HTTP request / concurrent worker of the
        SAME signal reuses the SAME key (→ no duplicate BUY), and
      - a NEW signal on a later day (or a different signal on the same strike)
        gets a fresh identity instead of colliding with yesterday's intent.

    Clamped to <=100 chars (< the unique idempotency_key max_length=128).
    """
    _d = on_date or timezone.now().date()
    _raw = f"{user_id}:{index}:{strike}:{option_type}:{signal_ref}:{_d}"
    if len(_raw) > 100:
        _raw = (
            f"{user_id}:{index}:{strike}:{option_type}:"
            + hashlib.sha1(f"{signal_ref}:{_d}".encode("utf-8")).hexdigest()[:28]
        )
    return _raw

def _is_canonical_signal_ref(signal_ref) -> bool:
    """True when an execution is bound to a persisted TradeSignal row.

    Canonical-signal executions must never re-resolve the contract at
    execution time: the signal was accepted against one exact expiry +
    instrument key, and a fresh nearest-expiry lookup at fill time is a NEW
    contract decision, not the signal's. Legacy/manual callers (no TradeSignal
    reference) keep the historical lookup behaviour.
    """
    return str(signal_ref or "").startswith("TradeSignal:")


def _automated_entry_block(signal_ref):
    """Why an automated entry must not open now, or None: stale/resolved
    signal, SL/target monitor down, or event protection (blackout or event
    calendar unreadable — buyer_protection.event_entry_gate)."""
    why = _signal_entry_closed_reason(signal_ref)
    if why:
        return why
    from .services.buyer_protection import opening_window_gate

    ok, why = opening_window_gate()
    if not ok:
        return why
    from .services.execution_guard import check_exit_monitor

    ok, why = check_exit_monitor()
    if not ok:
        return why
    from .services.buyer_protection import event_entry_gate

    ok, why = event_entry_gate()
    return None if ok else why


def _signal_entry_hi(signal_ref):
    """The signal's entry-zone top (float) for a canonical TradeSignal ref, else
    None — the chase guard then uses its default zone (signal price + 8 %)."""
    if not _is_canonical_signal_ref(signal_ref):
        return None
    try:
        from accounts.models import TradeSignal

        v = (TradeSignal.objects.filter(pk=int(str(signal_ref).split(":", 1)[1]))
             .values_list("entry_hi", flat=True).first())
        return float(v) if v else None
    except Exception:
        return None


def _paper_entry_gate(index, strike, option_type, entry_price, signal_ref):
    """Reason the paper entry must not open now, or None — pre_trade_checks
    with the signal's own entry-zone top. A gate error blocks (fail-closed),
    the same as the live fan-out."""
    try:
        from .services.buyer_protection import pre_trade_checks

        ok, why = pre_trade_checks(index, strike, option_type, entry_price, _signal_entry_hi(signal_ref))
    except Exception as exc:
        return f"entry gate error (fail-closed): {exc}"
    return None if ok else why


def _signal_entry_closed_reason(signal_ref):
    """Why a TradeSignal-bound entry may no longer open, or None.

    Same freshness rules as the War Room path (services/signal_entry): today's
    session, still PENDING, inside valid_until, SCALP < 15 min. A message that
    sat in the queue while workers were down (14 Oct: the 09:44 SCALP opened
    paper trades at 11:06) is dropped instead of filled at an unrelated price.
    """
    if not _is_canonical_signal_ref(signal_ref):
        return None
    from accounts.models import TradeSignal
    from .services.signal_entry import InvalidSignalEntry, validate_signal_entry

    try:
        sig = TradeSignal.objects.get(pk=int(str(signal_ref).split(":", 1)[1]))
    except (TradeSignal.DoesNotExist, ValueError):
        return None
    try:
        validate_signal_entry(sig, source=sig.strategy_source, index=sig.index,
                              strike=sig.strike, side=sig.direction)
    except InvalidSignalEntry as exc:
        return str(exc)
    return None


# ── Time-stop (theta-bleed) exit ─────────────────────────────────────────────
# Exit a position that is TIME_STOP_MINUTES old and still below
# entry + TIME_STOP_MIN_GAIN_PCT — a stagnant long option is a slow loss.
TIME_STOP_MINUTES = 45
TIME_STOP_MIN_GAIN_PCT = 3

# ── T2 runner (second half after T1) ─────────────────────────────────────────
# On a trend day the remaining half used to be closed flat at T2 — 2026-10-01
# NIFTY 22500PE booked T2 at 12:45 while the PE leg kept running for another
# 40 min. When the 5m+15m tape still agrees with the position, keep the runner
# and trail it RUNNER_TRAIL_PCT below its high, never below T1.
RUNNER_TRAIL_PCT = 15


def _mtf_tape(index):
    """5m+15m trend tape for ``index`` (cached 180s); None when unavailable."""
    try:
        from django.core.cache import cache as _tp_cache

        _tape = _tp_cache.get(f"mtf_tape:{index}")
        if _tape is None:
            from marketdata.scalp_engine import _trend_from_mtf

            _tape, _ = _trend_from_mtf(index)
            _tp_cache.set(f"mtf_tape:{index}", _tape, 180)
        return _tape
    except Exception:
        return None


def _tape_supports(trade):
    _tape = _mtf_tape(trade.index)
    return (_tape == "BULLISH" and trade.option_type == "CE") or (
        _tape == "BEARISH" and trade.option_type == "PE"
    )

# Import execution guard tasks so Celery autodiscover registers them.
try:
    from . import execution_tasks  # noqa: F401
except (ImportError, ModuleNotFoundError):
    pass


# ── Market hours guard ────────────────────────────────────────────────────────


def _is_market_hours() -> bool:
    import pytz

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    h, m = now.hour, now.minute
    mins = h * 60 + m
    # Exit monitoring must continue after the no-new-entry cutoff.
    # NSE F&O closes 15:40 since 2026-08-03 (was 15:30).
    return 555 <= mins <= 940


def _live_entry_window_open() -> bool:
    """New real-money MIS entries only 09:20–14:30 IST (weekdays)."""
    import pytz

    from marketdata.holidays import is_market_holiday

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    mins = now.hour * 60 + now.minute
    return (
        now.weekday() < 5
        and 9 * 60 + 20 <= mins <= 14 * 60 + 30
        and not is_market_holiday(now.date())
    )


# ── Signal fan-out ────────────────────────────────────────────────────────────


@shared_task(
    name="autotrade.execute_auto_trade",
    bind=True,
    acks_late=True,
    autoretry_for=(ConnectionError, TimeoutError),
    max_retries=2,
    retry_backoff=5,
    retry_jitter=True,
)
def execute_auto_trade(
    self,
    index: str,
    strike: int,
    option_type: str,
    entry_price: float,
    sl_price: float,
    target_price: float,
    confidence: str = "HIGH",
    signal_ref: str = "",
    entry_lo: float = None,
    entry_hi: float = None,
    strategy_source: str = "TREND",
    expiry: str | None = None,
    instrument_key: str = "",
    lot_size: int | None = None,
    target1_price: float | None = None,
):
    """
    Called by the signal engine whenever a new signal fires.
    Uses fast async engine (aiohttp, parallel fan-out) instead of blocking requests.
    Also arms the WebSocket price trigger for instant entry on zone touch.

    ``expiry``/``instrument_key``/``lot_size`` are the immutable contract
    identity captured by the signal engine at acceptance time. They are carried
    end-to-end (fast + legacy execution paths) so orders are placed against the
    exact contract the signal described — never a fresh nearest-expiry lookup
    made at execution time.
    """
    import time

    t0 = time.perf_counter()

    _entry_lo = entry_lo or entry_price
    _entry_hi = entry_hi or round(entry_price * 1.03, 2)

    # Intraday stop cap — every paper/live path below starts from this stop
    # (the fill-time rescale keeps its ratio to entry). NIGHTPLAN exempt.
    from .services.stop_cap import MAX_INTRADAY_SL_PCT, cap_stop

    _capped_sl = cap_stop(entry_price, sl_price, strategy_source)
    if _capped_sl != sl_price:
        # The band both caps a wide stop and widens one tighter than the
        # engine minimum (SCALP) — say which; the stored stop is later rescaled
        # to the actual fill, so it can differ from this pre-fill value.
        logger.info("%s %s%s: stop %s %s → %s (band: max %s%% below entry %s; pre-fill)",
                    index, strike, option_type,
                    "tightened" if float(_capped_sl) > float(sl_price) else "widened",
                    sl_price, _capped_sl, MAX_INTRADAY_SL_PCT, entry_price)
        sl_price = _capped_sl

    # ── Canonical-signal identity gate (FAIL CLOSED) ────────────────────────
    # The signal engine persists expiry + instrument_key on the TradeSignal it
    # accepted. If that identity is missing, the downstream paths would
    # re-resolve a nearest-expiry contract here and fill against a DIFFERENT
    # contract than the one that produced the levels. Skip the whole fan-out
    # instead — no paper row, no live order, no WS trigger on a guess.
    if _is_canonical_signal_ref(signal_ref) and (
        not expiry or not str(instrument_key or "").strip()
    ):
        logger.warning(
            "execute_auto_trade FAIL-CLOSED: %s carries no exact contract "
            "identity (expiry=%s instrument_key=%s) — skipping all users",
            signal_ref,
            expiry or "none",
            str(instrument_key or "").strip() or "none",
        )
        return 0

    _closed_why = _automated_entry_block(signal_ref)
    if _closed_why:
        logger.warning("execute_auto_trade skipped for %s: %s", signal_ref, _closed_why)
        return 0

    # ── Engine stage: a SHADOW engine places nothing, paper or live ─────────
    from .services.engine_stage import allows as _stage_allows

    _ok_any, _why_any = _stage_allows(strategy_source, live=False)
    if not _ok_any:
        logger.info("execute_auto_trade skipped for %s %s%s (%s): %s",
                    index, strike, option_type, strategy_source, _why_any)
        return 0
    # Calibrated confidence: skip a well-sampled, losing engine × hour × VIX cell
    from accounts.confidence_calibration import should_block as _calib_block

    _blk, _why_blk = _calib_block(strategy_source, vix=_current_vix_or_none())
    if _blk:
        logger.info("execute_auto_trade skipped for %s %s%s: %s", index, strike, option_type, _why_blk)
        return 0

    # ── Fast async execution path ─────────────────────────────────────────────
    try:
        from .services.fast_orders import run_fast_execute

        results = run_fast_execute(
            index=index,
            strike=strike,
            option_type=option_type,
            entry_lo=_entry_lo,
            sl_price=sl_price,
            target_price=target_price,
            target1_price=target1_price,
            confidence=confidence,
            signal_ref=signal_ref,
            expiry=expiry,
            instrument_key=instrument_key,
            lot_size=lot_size,
        )
        executed = sum(1 for r in results if r.success)
        skipped = [r.skip_reason for r in results if r.skip_reason]
        ms = (time.perf_counter() - t0) * 1000
        if results:
            logger.info(
                "[FAST] %s %s%s fan-out → %d executed, %d skipped in %.1fms",
                index, strike, option_type, executed, len(skipped), ms,
            )
        else:
            # Sync context (Celery): fast async path skipped; use legacy synchronous path
            _legacy_execute(
                index, strike, option_type, entry_price,
                sl_price, target_price, confidence, signal_ref,
                strategy_source=strategy_source,
                expiry=expiry,
                instrument_key=instrument_key,
                lot_size=lot_size,
                target1_price=target1_price,
            )
            executed = 0
        if skipped:
            logger.debug("[FAST] Skip reasons: %s", skipped)
    except Exception as exc:
        logger.error("Fast execute failed, falling back to legacy: %s", exc)
        _legacy_execute(
            index, strike, option_type, entry_price,
            sl_price, target_price, confidence, signal_ref,
            strategy_source=strategy_source,
            expiry=expiry,
            instrument_key=instrument_key,
            lot_size=lot_size,
            target1_price=target1_price,
        )
        executed = -1

    # ── Arm WebSocket trigger for zone-touch entry ────────────────────────────
    try:
        from .services.instrument_lookup import get_instrument_key

        # Prefer the accepted immutable identity; only fall back to the
        # instrument lookup when the engine did not supply one.
        _arm_key = instrument_key
        if not _arm_key:
            _arm_key, _ = get_instrument_key(index, strike, option_type)
        if _arm_key:
            from .services.ws_trigger import arm_trigger

            armed = arm_trigger(
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_key=_arm_key,
                entry_lo=_entry_lo,
                entry_hi=_entry_hi,
                sl_price=sl_price,
                target_price=target_price,
                target1_price=target1_price,
                confidence=confidence,
                signal_ref=signal_ref,
            )
            if armed:
                logger.info(
                    "[WS-TRIGGER] Armed for %s %s%s zone %.2f-%.2f",
                    index,
                    strike,
                    option_type,
                    _entry_lo,
                    _entry_hi,
                )
    except Exception as e:
        logger.warning("WS trigger arm failed (non-critical): %s", e)

    return executed


def _legacy_execute(
    index,
    strike,
    option_type,
    entry_price,
    sl_price,
    target_price,
    confidence,
    signal_ref,
    strategy_source="TREND",
    expiry=None,
    instrument_key="",
    lot_size=None,
    target1_price=None,
):
    """Fallback to original blocking execution if fast engine fails."""
    from .models import AutoTradeProfile
    from .services.instrument_lookup import get_instrument_key

    # Prefer the accepted immutable contract identity carried from the signal
    # engine. Only when it is absent (historical/manual callers) fall back to
    # the current instrument cache — that lookup is an execution-time decision,
    # not the accepted contract.
    _instrument_key, _lot_size = instrument_key, lot_size
    if not _instrument_key or not _lot_size:
        _found_key, _found_lot = get_instrument_key(index, strike, option_type)
        _instrument_key = _instrument_key or _found_key
        _lot_size = _lot_size or _found_lot
    if not _instrument_key:
        from .services.instrument_lookup import refresh_instruments

        refresh_instruments()
        _found_key, _found_lot = get_instrument_key(index, strike, option_type)
        _instrument_key = _instrument_key or _found_key
        _lot_size = _lot_size or _found_lot
    lot_size = _lot_size

    # ── Buyer protection: signal-level gates, checked ONCE before fan-out ──
    # Chase guard (live premium vs entry zone + bid/ask spread) and IV-rank/
    # event blackout. These depend only on the signal and market state, not
    # the user, so one blocked signal skips all users with a single log line.
    try:
        from .services.buyer_protection import pre_trade_checks

        _gate_ok, _gate_reason = pre_trade_checks(index, strike, option_type, entry_price,
                                                  _signal_entry_hi(signal_ref))
        if not _gate_ok:
            logger.warning(
                "[BUYER GUARD] %s %s%s blocked for all users: %s",
                index, strike, option_type, _gate_reason,
            )
            return
    except Exception as _bp_exc:
        # FAIL CLOSED: these guards protect against chasing a price that has
        # moved past the entry zone. If the guard itself errors we cannot
        # confirm the entry is still valid — block rather than let it through.
        logger.error(
            "[BUYER GUARD] pre_trade_checks errored — FAIL-CLOSED block for "
            "%s %s%s: %s",
            index, strike, option_type, _bp_exc,
        )
        return

    from .services.signal_sources import profile_wants, source_for_signal_ref

    _sig_source = source_for_signal_ref(signal_ref)
    for profile in AutoTradeProfile.objects.filter(enabled=True).select_related("user"):
        if not profile_wants(profile, _sig_source):
            continue
        try:
            _execute_for_user(
                profile,
                instrument_key,
                lot_size,
                index,
                strike,
                option_type,
                entry_price,
                sl_price,
                target_price,
                confidence,
                signal_ref,
                # Night Plan is an overnight swing — carry as NRML so the
                # 3:28 PM MIS square-off doesn't kill the whole point of it.
                product_type="NRML" if strategy_source == "NIGHTPLAN" else "MIS",
                apply_engine_weight=True,
                strategy_source=strategy_source,
                expiry=expiry,
                target1_price=target1_price,
            )
        except Exception as exc:
            logger.error("Legacy execute failed for %s: %s", profile.user.username, exc)


def _rescale_levels_if_incoherent(live_entry, sig_entry, sig_sl, sig_target, strategy_source=None):
    """
    Paper trades fill at live LTP but signals carry ABSOLUTE SL/target levels
    computed from the signal premium. When the fill deviates from the signal
    premium (stale signal, fast move), those absolute levels stop describing
    the position — today's audit found trades with SL above entry and target
    below entry, which the monitor can never handle sensibly (fake TARGET
    exits at 0 P&L, positions riding +330% past target to EOD).

    If the fill is within 10% of the signal premium AND the levels are still
    ordered sl < entry < target, keep the signal's absolute levels (original
    behaviour). Otherwise rescale SL/target to the fill preserving the
    signal's relative distances — identical R:R, coherent levels.

    With ``strategy_source`` the stop is also capped at 12% below the ACTUAL
    fill (stop_cap): the cap ran on the zone's bottom, so a fill near the top
    of the zone carried more — 12 Oct NIFTY 22400 PE filled ₹105.52 with the
    ₹90.70 stop = 14% risk.

    Returns (sl, target, rescaled: bool).
    """
    sl, target, rescaled = _rescale_levels_raw(live_entry, sig_entry, sig_sl, sig_target)
    if strategy_source is not None:
        try:
            from .services.stop_cap import cap_stop

            sl = cap_stop(float(live_entry), sl, strategy_source)
        except Exception:
            pass
    return sl, target, rescaled


def _rescale_levels_raw(live_entry, sig_entry, sig_sl, sig_target):
    try:
        live_entry, sig_entry = float(live_entry), float(sig_entry)
        sig_sl, sig_target = float(sig_sl), float(sig_target)
        if live_entry <= 0 or sig_entry <= 0:
            return sig_sl, sig_target, False
        deviation_ok = abs(live_entry / sig_entry - 1) <= 0.10
        coherent = sig_sl < live_entry < sig_target
        if deviation_ok and coherent:
            return sig_sl, sig_target, False
        return (
            round(live_entry * (sig_sl / sig_entry), 2),
            round(live_entry * (sig_target / sig_entry), 2),
            True,
        )
    except Exception:
        return sig_sl, sig_target, False


def _get_live_ltp(index, strike, option_type):
    """Get current live option LTP for paper-trade fills.

    WS-fed cache FIRST (tick-fresh, 180s freshness guard) — the REST chain
    below can serve a pre-open snapshot cached at 9:0x with yesterday's
    marks: on 2026-07-10 09:20 it filled a SENSEX paper trade at ₹274.88
    while the contract really traded ~₹580, which the monitor then 'won'
    for a fake +104%.
    """
    try:
        _ws = _ltp_from_cache(index, strike, option_type)
        if _ws and float(_ws) > 0:
            return float(_ws)
    except Exception:
        pass
    try:
        from optionchain.services import fetch_option_chain

        result = fetch_option_chain(index=index)
        if result:
            option_data = result[0]
            target_rows = [r for r in option_data if r.get("strikePrice") == strike]
            if target_rows:
                row = target_rows[0]
                return (
                    float(
                        row.get("call_ltp" if option_type == "CE" else "put_ltp", 0)
                        or 0
                    )
                    or None
                )
    except Exception:
        pass
    return None


# Max simultaneous open trades per user on one index+direction, across all engines.
MAX_OPEN_PER_INDEX_SIDE = 1


def _execute_for_user(
    profile,
    instrument_key,
    lot_size,
    index,
    strike,
    option_type,
    entry_price,
    sl_price,
    target_price,
    confidence,
    signal_ref,
    product_type="MIS",
    apply_engine_weight=False,
    strategy_source="TREND",
    expiry=None,
    target1_price=None,
):
    from .models import AutoTrade
    from django.utils import timezone

    user = profile.user
    is_paper = profile.paper_mode

    # ── Closed day (weekend / exchange holiday) — paper AND live ──────────
    from marketdata.holidays import closed_day_reason

    _closed = closed_day_reason()
    if _closed:
        logger.info("%s: no new entry — %s", user.username, _closed)
        return

    # ── Event protection (shared gate; fails closed) — paper AND live ─────
    from .services.buyer_protection import event_entry_gate

    _ev_ok, _ev_reason = event_entry_gate()
    if not _ev_ok:
        logger.warning("%s: no new entry — %s", user.username, _ev_reason)
        return

    # ── Engine stage: real money only for LIVE-stage engines ─────────────
    if not is_paper:
        from .services.engine_stage import allows as _stage_allows

        _ok_live, _why_live = _stage_allows(strategy_source, live=True)
        if not _ok_live:
            logger.info("%s: live entry blocked for %s — %s", user.username, strategy_source, _why_live)
            return

    # ── Live entry window 9:20–14:30 IST (same gate as the fast path) ──────
    # Signals run until 15:20; a real-money MIS entry after 14:30 has no room
    # before the 15:20 broker square-off and breaks the "exit by 2:30" rule.
    # Paper follows the same window: 3 paper entries after 14:30 (30 Sep–9 Oct)
    # were trades live would never take, so paper P&L overstated live results.
    if product_type == "MIS" and not _live_entry_window_open():
        logger.info("%s: %s entry outside 09:20–14:30 IST — skipped",
                    user.username, "paper" if is_paper else "live")
        return

    # ── Data freshness / circuit breaker gate (live trades only) ────────────
    if not is_paper:
        try:
            from .services.execution_guard import pre_trade_gate

            allowed, guard_reason = pre_trade_gate(index, paper_trade=False)
            if not allowed:
                logger.warning(
                    "%s: execution guard blocked trade: %s",
                    profile.user.username,
                    guard_reason,
                )
                return
        except Exception as _ge:
            logger.warning("Execution guard failed closed: %s", _ge)
            return

    # ── Risk checks ──────────────────────────────────────────────────────────
    # can_trade() is the master gate (kill switch, daily loss limit,
    # consecutive-loss breaker, trades/day cap) — the fast path already uses
    # it; the legacy path previously only checked the loss limit, so the
    # streak breaker and trade cap silently didn't apply in production.
    _ct_ok, _ct_reason = profile.can_trade()
    if not _ct_ok:
        logger.info("%s: blocked — %s", user.username, _ct_reason)
        return

    if index.upper() not in profile.index_list():
        return

    if profile.min_confidence == "HIGH" and confidence.upper() != "HIGH":
        return

    # ── Risk-based sizing: rupee risk budget (daily_loss_limit / 3) vs this
    # trade's per-lot SL risk, capped at the user's configured lots_per_trade
    # (only ever sizes DOWN). A ₹300 BANKNIFTY premium no longer risks 3x
    # what a ₹80 NIFTY premium does at the same lot count.
    from .services.buyer_protection import risk_based_lots

    # Sizing floors at 1 lot — but a single lot whose stop-loss alone exceeds
    # the whole daily loss limit must be skipped, not taken (e.g. NIFTY CE
    # ₹219 × 65 × 25% = ₹3,567 on a ₹3,000-limit account).
    try:
        _one_lot_risk = (float(entry_price) - float(sl_price)) * int(lot_size or 0)
        if _one_lot_risk > float(profile.daily_loss_limit or 3000):
            logger.info(
                "%s: 1-lot SL risk ₹%.0f exceeds daily loss limit ₹%.0f — skipped",
                user.username, _one_lot_risk, float(profile.daily_loss_limit or 3000),
            )
            return
    except (TypeError, ValueError):
        pass

    from .services.buyer_protection import configured_lots

    if configured_lots(profile, entry_price, sl_price, lot_size) <= 0:
        logger.info(
            "%s: trading capital ₹%.0f cannot fund 1 lot of %s %s%s @ ₹%.1f — skipped",
            user.username, float(profile.trading_capital or 0),
            index, strike, option_type, float(entry_price or 0),
        )
        return
    _lots = risk_based_lots(profile, entry_price, sl_price, lot_size)
    if _lots < int(profile.lots_per_trade or 1):
        logger.info(
            "%s: risk sizing %d→%d lots (risk/lot ₹%.0f, budget ₹%.0f)",
            user.username, profile.lots_per_trade, _lots,
            (float(entry_price) - float(sl_price)) * lot_size,
            float(profile.daily_loss_limit or 3000) / 3.0,
        )

    # ── Engine auto-weighting (automatic paths only) ─────────────────────
    # Scale size by the engine's rolling 30-day win rate; a sub-35% engine
    # is auto-disabled (signals still recorded, manual execution untouched).
    if apply_engine_weight:
        from .services.engine_weights import apply_weight_to_lots

        _lots, _w_info = apply_weight_to_lots(_lots, strategy_source, index)
        if _lots <= 0:
            logger.warning(
                "[ENGINE WEIGHT] %s auto-execution disabled for %s: %s",
                strategy_source, user.username, _w_info["reason"],
            )
            return
        if _w_info["weight"] < 1.0:
            logger.info(
                "[ENGINE WEIGHT] %s sized ×%.2f for %s (%s)",
                strategy_source, _w_info["weight"], user.username, _w_info["reason"],
            )
    qty = _lots * lot_size

    # ── Canonical-signal fill quote (verified BEFORE any claim is consumed) ──
    # A canonical signal may only be filled at a quote verified against its own
    # contract; an unverified price belongs to a different (or unknown)
    # contract. This runs before claim_daily_contract so a quote outage blocks
    # the trade without burning the user's one-per-day claim.
    _fill_meta = {}
    _fill_ltp = None
    if is_paper and _is_canonical_signal_ref(signal_ref):
        _fill_ltp, _fill_meta = _entry_quote(
            index, strike, option_type, instrument_key=instrument_key
        )
        if not _fill_ltp or _fill_meta.get("identity_verified") is not True:
            logger.warning(
                "%s: no identity-verified quote for %s %s%s %s (%s) — "
                "paper fill skipped",
                user.username, index, strike, option_type,
                instrument_key or "no key",
                _fill_meta.get("reason") or "unavailable",
            )
            return

    # Redis SET-NX closes the cross-worker race left by select_for_update on
    # SQLite and is shared with WAR_ROOM_AUTO paper execution. One contract
    # entry per user/day avoids several engines stacking the same exposure.
    from .services.quote_gate import claim_daily_contract

    if not claim_daily_contract(user.id, index, strike, option_type):
        logger.info(
            "%s: same-day contract already claimed — skipping %s %s %s (%s)",
            user.username, index, strike, option_type, strategy_source,
        )
        return

    # ── Atomic gate: open_count + dedup inside a row-level lock ──────────────
    # Prevents race condition where two Celery workers both see open_count=1
    # and both enter, exceeding max_open_trades. select_for_update() serializes
    # per-user trade creation so only one worker proceeds at a time.
    from django.db import transaction as _tx
    from .models import AutoTradeProfile as _ATP

    with _tx.atomic():
        # Lock this user's profile row — all other workers block until we commit
        try:
            _locked = _ATP.objects.select_for_update(nowait=False).get(user=user)
        except Exception:
            _locked = profile  # fallback if lock not supported (SQLite)

        open_count = AutoTrade.objects.filter(user=user, status="OPEN").count()
        if open_count >= _locked.max_open_trades:
            logger.info(
                "%s: max open trades (%d) reached", user.username, _locked.max_open_trades
            )
            return

        # Cross-strategy exposure cap: several engines often fire on the same
        # index within minutes. Allow at most MAX_OPEN_PER_INDEX_SIDE open
        # trades per index+direction, and never hold CE and PE on one index.
        _same_idx = AutoTrade.objects.filter(user=user, index=index, status="OPEN")
        if _same_idx.filter(option_type=option_type).count() >= MAX_OPEN_PER_INDEX_SIDE:
            logger.info(
                "%s: %s %s exposure cap (%d open) — skipping %s",
                user.username, index, option_type, MAX_OPEN_PER_INDEX_SIDE, strategy_source,
            )
            return
        if _same_idx.exclude(option_type=option_type).exists():
            logger.info(
                "%s: opposite-side %s trade open — skipping %s %s (%s)",
                user.username, index, index, option_type, strategy_source,
            )
            return

        # Dedup guard: block if same index+strike+direction traded today (open or closed)
        today = timezone.now().date()
        if AutoTrade.objects.filter(
            user=user,
            index=index,
            strike=strike,
            option_type=option_type,
            status__in=["OPEN", "CLOSED"],
            created_at__date=today,
        ).exists():
            logger.info(
                "%s: duplicate trade for %s %s %s today — skipping",
                user.username,
                index,
                strike,
                option_type,
            )
            return

        # ── Paper trade (no real orders) — inside atomic block ─────────────
        if is_paper:
            # Use live LTP as entry price for paper trades (more realistic simulation)
            live_entry = (
                float(_fill_ltp)
                if _fill_ltp
                else (_get_live_ltp(index, strike, option_type) or float(entry_price))
            )
            actual_entry = round(live_entry, 2)
            # Signal levels are absolute — keep them only while they still make
            # sense for the actual fill; rescale otherwise (see helper docstring).
            live_sl, live_t2, _rescaled = _rescale_levels_if_incoherent(
                actual_entry, entry_price, sl_price, target_price, strategy_source or ""
            )
            if target1_price is not None:
                _, live_t1, _ = _rescale_levels_if_incoherent(
                    actual_entry, entry_price, sl_price, target1_price
                )
                if live_t1 >= live_t2:
                    live_t1 = round((actual_entry + live_t2) / 2, 2)
            else:
                live_t1 = round((actual_entry + live_t2) / 2, 2)

            cost = round(actual_entry * qty, 2)
            # Re-read balance inside the lock to prevent race condition
            _locked2 = _ATP.objects.select_for_update(nowait=False).get(user=user) if _locked else profile
            vbal = float(_locked2.virtual_balance)
            if vbal < cost:
                logger.info(
                    "%s: insufficient virtual balance (%.0f < %.0f), skip",
                    user.username,
                    vbal,
                    cost,
                )
                return
            _fill_observed_at = None
            if _fill_meta.get("received_at"):
                from django.utils.dateparse import parse_datetime as _pdt

                _fill_observed_at = _pdt(str(_fill_meta["received_at"]))
            AutoTrade.objects.create(
                user=user,
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_token=instrument_key or "",
                expiry=expiry,
                lots=_lots,
                product_type=product_type,
                lot_size=lot_size,
                quantity=qty,
                entry_price=actual_entry,
                sl_price=live_sl,
                target_price=live_t2,
                t1_price=live_t1,
                entry_quote_observed_at=_fill_observed_at,
                entry_quote_age_s=_fill_meta.get("age_s"),
                entry_quote_source=str(
                    _fill_meta.get("data_source") or _fill_meta.get("source") or ""
                ),
                entry_quote_provenance=str(_fill_meta.get("provenance") or ""),
                status="OPEN",
                paper_trade=True,
                signal_ref=signal_ref,
                notes=(
                    f"Paper trade @ live LTP {actual_entry:.2f} (signal zone {entry_price:.2f}–{float(entry_price)*1.08:.2f})"
                    + (
                        f" | levels rescaled to fill: SL {live_sl:.2f} "
                        f"T1 {live_t1:.2f} T2 {live_t2:.2f}"
                        if _rescaled else ""
                    )
                ),
            )
            _locked2.virtual_balance = round(vbal - cost, 2)
            _locked2.save(update_fields=["virtual_balance"])
            logger.info(
                "%s: PAPER trade opened %s %s %s — virtual balance ₹%.0f",
                user.username,
                index,
                strike,
                option_type,
                float(_locked2.virtual_balance),
            )
            return

    # ── Live trade ───────────────────────────────────────────────────────────
    # Full readiness gate: active subscription (lapsed users must not keep
    # executing real orders), risk agreement, valid broker token, kill
    # switch. Blocks silently at the ORDER level but tells the USER once a
    # day why nothing is trading. Paper mode never reaches this branch.
    try:
        from .services.live_readiness import live_readiness, notify_not_ready

        _ready, _issues = live_readiness(user, profile)
        if not _ready:
            notify_not_ready(user, _issues, context="signal execution")
            logger.info(
                "%s: live order skipped — %s",
                user.username, "; ".join(i["code"] for i in _issues),
            )
            return
    except Exception as _lr_exc:
        # FAIL CLOSED: an unexpected error in the readiness gate must block
        # the order, not let it through. A lapsed subscription, null token,
        # or broken gate must never result in a silent real-money order.
        logger.error(
            "%s: live_readiness errored — FAIL-CLOSED block: %s",
            user.username, _lr_exc,
        )
        return

    if not instrument_key:
        AutoTrade.objects.create(
            user=user,
            index=index,
            strike=strike,
            option_type=option_type,
            expiry=expiry,
            lots=_lots,
            product_type=product_type,
            lot_size=lot_size,
            quantity=qty,
            entry_price=entry_price,
            sl_price=sl_price,
            target_price=target_price,
            status="FAILED",
            execution_state="FAILED",
            paper_trade=False,
            notes="No Upstox instrument key found for this strike/expiry",
        )
        return

    # Use broker adapter — works for Upstox, Kite, and Dhan
    from .services.broker_adapter import get_broker_adapter
    from .services.quote_gate import get_live_quote

    quote = get_live_quote(instrument_key, index)
    if not quote.allowed:
        logger.warning("%s: live quote gate blocked order: %s", user.username, quote.reason)
        return

    adapter = get_broker_adapter(profile)

    # Check that this broker has a token configured
    _broker_token_map = {
        "kite": profile.kite_access_token,
        "dhan": profile.dhan_access_token,
        "upstox": profile.upstox_access_token,
    }
    if not _broker_token_map.get(profile.broker or "upstox"):
        logger.warning(
            "%s: no %s token — cannot place live order", user.username, profile.broker
        )
        return

    # ── Broker instrument resolution ───────────────────────────────────────
    # `instrument_key` is the Upstox key (drives the quote/data feed). For
    # Dhan the ORDER must carry Dhan's own numeric security_id resolved from
    # its scrip master — encoded as "SEGMENT:SECURITY_ID" for DhanAdapter.
    _order_key = instrument_key
    if (profile.broker or "upstox") == "dhan":
        from .services.dhan_instrument import find_dhan_instrument, refresh_dhan_master

        _d_id, _d_seg, _d_lot = find_dhan_instrument(index, strike, option_type, expiry)
        if not _d_id:
            refresh_dhan_master()
            _d_id, _d_seg, _d_lot = find_dhan_instrument(index, strike, option_type, expiry)
        if not _d_id:
            AutoTrade.objects.create(
                user=user,
                index=index,
                strike=strike,
                option_type=option_type,
                expiry=expiry,
                lots=_lots,
                product_type=product_type,
                lot_size=lot_size,
                quantity=qty,
                entry_price=entry_price,
                sl_price=sl_price,
                target_price=target_price,
                status="FAILED",
                execution_state="FAILED",
                paper_trade=False,
                notes="No Dhan security_id for this strike/expiry in scrip master",
            )
            logger.warning(
                "%s: Dhan instrument not found for %s %s %s",
                user.username, index, strike, option_type,
            )
            return
        _order_key = f"{_d_seg}:{_d_id}"
        logger.info("%s: Dhan order instrument %s (%s)", user.username, _d_id, _d_seg)

    # Margin check via adapter
    margins = adapter.get_margins()
    available = margins.get("available", 0)
    required = float(entry_price) * qty * 1.25
    if available < required:
        AutoTrade.objects.create(
            user=user,
            index=index,
            strike=strike,
            option_type=option_type,
            expiry=expiry,
            lots=_lots,
            product_type=product_type,
            lot_size=lot_size,
            quantity=qty,
            entry_price=entry_price,
            sl_price=sl_price,
            target_price=target_price,
            status="FAILED",
            execution_state="FAILED",
            paper_trade=False,
            notes=f"Insufficient margin: available ₹{available:.0f}, need ₹{required:.0f}",
        )
        return

    # ── Durable execution identity + idempotent BUY (P0-2) ─────────────────────
    # The AutoTrade row is the durable intent RECORDED BEFORE any broker call,
    # so a broker order is never submitted unless the intent row exists. Every
    # failure mode is then reconcileable and no retry / HTTP-duplicate /
    # concurrent worker can double-submit the BUY.
    request_key = _execution_request_key(
        user.id, index, strike, option_type, signal_ref or ""
    )

    # 1. Existing intent with this identity → NEVER re-submit.
    existing = AutoTrade.objects.filter(user=user, idempotency_key=request_key).first()
    if existing:
        if (
            existing.execution_state in ("PENDING", "SUBMITTING", "VALIDATING")
            and not existing.buy_order_id
        ):
            # Prior run died between intent-create and order-id persist; the
            # broker MIGHT hold this order. Promote so the reconciliation loop
            # searches broker history. The BUY is NOT re-submitted.
            existing.execution_state = "UNKNOWN"
            existing.status = "BROKER_FAILED"
            existing.notes = (
                (existing.notes or "")
                + " | retry hit pending intent — promoted to UNKNOWN, reconciliation required (no re-submit)"
            )
            existing.save(update_fields=["execution_state", "status", "notes"])
        logger.info(
            "%s: execution intent %s already exists (%s) — SKIPPING (no re-submit)",
            user.username, request_key, existing.execution_state,
        )
        return

    # 2. Atomic claim (Redis SET NX scoped to the user). In a concurrent batch
    #    only the first caller wins; the rest return without submitting.
    from .services.quote_gate import claim_idempotency

    if not claim_idempotency(str(user.id), request_key):
        logger.info(
            "%s: idempotency claim held for %s — SKIPPING (concurrent/duplicate)",
            user.username, request_key,
        )
        return

    # 3. Durable intent BEFORE the broker call. IntegrityError (existing key)
    #    or any other DB failure here means NO broker order is ever submitted.
    #    The profile row lock + broker / unsettled-trade / same-contract checks
    #    are shared with every live entry path (services.live_policy).
    _t1 = round((float(entry_price) + float(target_price)) / 2, 2)
    try:
        from django.db import transaction as _tx

        from .services.live_policy import lock_live_entry

        with _tx.atomic():
            _block = lock_live_entry(profile, index, strike, option_type)
            if _block:
                logger.warning("%s: live entry refused — %s", user.username, _block)
                return
            trade = AutoTrade.objects.create(
                user=user,
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_token=_order_key,
                expiry=expiry,
                lots=_lots,
                product_type=product_type,
                lot_size=lot_size,
                quantity=qty,
                entry_price=entry_price,
                sl_price=sl_price,
                target_price=target_price,
                t1_price=_t1,
                status="PENDING",
                execution_state="SUBMITTING",
                idempotency_key=request_key,
                paper_trade=False,
                signal_ref=signal_ref or "",
                entry_quote_observed_at=quote.received_at or None,
                entry_quote_age_s=quote.age_s or 0,
                entry_quote_source=quote.source or profile.broker or "upstox",
                entry_quote_provenance="REAL_LIVE",
            )
    except Exception as _intent_exc:
        logger.error(
            "%s: durable intent create failed (%s) — broker NOT called",
            user.username, _intent_exc,
        )
        return

    # 4. Submit BUY. Any exception (timeout / EOF / connection drop) means the
    #    broker MIGHT have accepted the order → mark UNKNOWN and return WITHOUT
    #    re-raising, so Celery autoretry never re-submits a duplicate BUY.
    from .services.order_outcome import order_tag

    _buy_tag = order_tag("B", trade.id)
    trade.notes = (trade.notes or "") + f" | tag={_buy_tag}"
    try:
        trade.save(update_fields=["notes"])   # the tag is on record before the order exists
    except Exception as _tag_exc:
        logger.error("%s: could not record order tag (%s) — broker NOT called", user.username, _tag_exc)
        return
    from .services.live_policy import kill_recheck

    _kill = kill_recheck(user.pk)
    if _kill:
        # Nothing was sent: the intent row is closed as FAILED, not left pending.
        trade.status, trade.execution_state = "FAILED", "CANCELLED"
        trade.notes = (trade.notes or "") + f" | {_kill}"
        trade.save(update_fields=["status", "execution_state", "notes"])
        logger.warning("%s: %s", user.username, _kill)
        return
    try:
        buy_order_id = adapter.place_market_buy(_order_key, qty, product=product_type, tag=_buy_tag)
    except Exception as exc:
        trade.execution_state = "UNKNOWN"
        trade.status = "BROKER_FAILED"
        trade.notes = (
            (trade.notes or "")
            + f" | uncertain_submission | {str(exc)[:300]}"
        )
        trade.save(update_fields=["execution_state", "status", "notes"])
        logger.error(
            "%s: LIVE BUY outcome uncertain for %s %s%s (%s) — marked UNKNOWN (no re-submit)",
            user.username, index, strike, option_type, exc,
        )
        return

    if not buy_order_id:
        # Broker gave a definitive rejection / no order id.
        trade.execution_state = "REJECTED"
        trade.status = "FAILED"
        trade.notes = (trade.notes or "") + " | BUY rejected by broker"
        trade.save(update_fields=["execution_state", "status", "notes"])
        logger.warning(
            "%s: LIVE BUY rejected by broker for %s %s%s — position NOT opened",
            user.username, index, strike, option_type,
        )
        return

    # 5. Broker ACCEPTED → persist the order id. ACCEPTED ≠ FILLED (fill is
    #    verified by the fill-verifier). If this DB write fails the broker
    #    already holds a live order → mark UNKNOWN for reconciliation, and
    #    NEVER re-submit.
    trade.buy_order_id = buy_order_id
    trade.execution_state = "ACCEPTED"
    trade.status = "OPEN"
    trade.notes = (trade.notes or "") + f" | buy={buy_order_id}"
    try:
        trade.save(update_fields=["buy_order_id", "execution_state", "status", "notes"])
    except Exception as _db_exc:
        trade.execution_state = "UNKNOWN"
        trade.status = "BROKER_FAILED"
        trade.notes = (
            (trade.notes or "")
            + f" | post-accept DB write failed: {str(_db_exc)[:150]} (reconciliation required)"
        )
        try:
            trade.save(update_fields=["execution_state", "status", "notes"])
        except Exception:
            pass
        return

    # Broker-side stop right after the BUY. Refused → closed at market;
    # unclear reply → looked up in the order book first, never doubled and
    # never blindly sold (live_protection.place_entry_stop, audit B2).
    from .services.live_protection import place_entry_stop

    place_entry_stop(adapter, trade, _order_key, qty, sl_price, product=product_type)

    logger.info(
        "%s: LIVE trade opened %s %s %s via %s, order=%s",
        user.username,
        index,
        strike,
        option_type,
        profile.broker,
        buy_order_id,
    )


# ── Auto paper trade for ALL users on every signal ────────────────────────────


def _current_vix_or_none():
    try:
        from optionchain import data_cache

        v = (data_cache.get("NIFTY") or {}).get("vix")
        return float(v) if v else None
    except Exception:
        return None


@shared_task(name="autotrade.paper_trade_signal", bind=True, max_retries=0)
def paper_trade_signal(
    self,
    index: str,
    strike: int,
    option_type: str,
    entry_price: float,
    sl_price: float,
    target_price: float,
    signal_ref: str = "",
    expiry: str | None = None,
    instrument_key: str = "",
    lot_size: int | None = None,
    quote_observed_at: str | None = None,
    quote_age_s: float | None = None,
    quote_source: str = "",
    target1_price: float | None = None,
):
    """
    Creates paper trade records for ALL active users whenever a signal fires.
    Runs regardless of AutoTradeProfile.enabled — every user can track paper P&L.
    Called by signal_engine for every CE/PE signal (not WAIT).

    ``expiry``/``instrument_key``/``lot_size``/quote telemetry are the immutable
    contract identity captured by the signal engine at acceptance time. They are
    NOT re-resolved here — a paper trade must reference the exact contract the
    signal was built for, otherwise exit-time nearest-expiry lookups can silently
    switch contracts mid-lifecycle.
    """
    from .models import AutoTradeProfile, AutoTrade
    from marketdata.holidays import closed_day_reason

    _closed = closed_day_reason()
    if _closed:
        logger.info("paper_trade_signal: skipped — %s", _closed)
        return f"skipped: {_closed}"
    _closed_why = _automated_entry_block(signal_ref)
    if _closed_why:
        logger.warning("paper_trade_signal skipped for %s: %s", signal_ref, _closed_why)
        return f"skipped: {_closed_why}"

    # Same entry-time gate as live AutoTrade and manual entries (21 Oct 2026):
    # paper used to fill at the live price whatever had happened since the
    # signal — chasing a premium that ran past the zone, or buying into the
    # wall — then rescale the levels, so the virtual record included entries
    # live trading would have refused.
    _gate_reason = _paper_entry_gate(index, strike, option_type, entry_price, signal_ref)
    if _gate_reason:
        logger.warning("paper_trade_signal skipped for %s %s%s (%s): %s",
                       index, strike, option_type, signal_ref, _gate_reason)
        return f"skipped: {_gate_reason}"

    # Use IndexConfig as single source of truth for lot sizes; the explicitly
    # passed signal identity wins when present (contract accepted by the engine).
    if not lot_size:
        try:
            from marketdata.models import get_index_config
            cfg = get_index_config(index.upper())
            lot_size = cfg["lot_size"]
        except Exception:
            # Fallback if IndexConfig unavailable
            _LOT_FALLBACK = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
            lot_size = _LOT_FALLBACK.get(index.upper(), 65)
    _expiry_date = None
    if expiry:
        from datetime import datetime as _dt
        for _fmt in ("%Y-%m-%d", "%d-%b-%Y"):
            try:
                _expiry_date = _dt.strptime(str(expiry), _fmt).date()
                break
            except ValueError:
                continue
    _q_observed_dt = None
    if quote_observed_at:
        from django.utils.dateparse import parse_datetime
        _q_observed_dt = parse_datetime(str(quote_observed_at))
    # IST trading day, matching the TIME_ZONE-evaluated ``created_at__date``
    # dedupe below (the UTC date differs between 00:00 and 05:30 IST).
    today = timezone.localdate()

    # ── Resolve the source signal when referenced ─────────────────────────
    # The execution must reference the exact contract the signal was built
    # for. When the identity was not passed explicitly, fall back to the
    # source signal's own persisted identity — never a fresh nearest-expiry
    # lookup. A terminal source signal must not be reused for a new paper
    # execution (established lifecycle semantics).
    _src_identity_ok = True
    if signal_ref and str(signal_ref).startswith("TradeSignal:"):
        from accounts.models import TradeSignal
        _sig_id = None
        try:
            _sig_id = int(str(signal_ref).split(":", 1)[1])
        except (ValueError, IndexError):
            _sig_id = None
        if _sig_id is not None:
            try:
                _src = TradeSignal.objects.filter(pk=_sig_id).first()
                if _src is None:
                    _src_identity_ok = False
                    logger.warning(
                        "paper_trade_signal: source TradeSignal %s missing — "
                        "cannot provenance this execution", _sig_id,
                    )
                elif _src.outcome != "PENDING":
                    _src_identity_ok = False
                    logger.warning(
                        "paper_trade_signal: source TradeSignal %s is %s — "
                        "terminal source not eligible for a new paper execution",
                        _sig_id, _src.outcome,
                    )
                else:
                    # Preserve identity from the source signal when not passed.
                    if not instrument_key:
                        instrument_key = _src.instrument_key or ""
                    if not expiry and _src.expiry:
                        _expiry_date = _src.expiry
                    if not lot_size and _src.lot_size:
                        lot_size = _src.lot_size
                    if not quote_observed_at and _src.quote_observed_at:
                        _q_observed_dt = _src.quote_observed_at
                    if not quote_age_s:
                        quote_age_s = _src.quote_age_s
                    if not quote_source:
                        quote_source = _src.quote_source or ""
            except Exception as _se:
                logger.warning("paper_trade_signal: source lookup failed: %s", _se)
                _src_identity_ok = False
    if not _src_identity_ok:
        return "skipped: unresolved or terminal source signal"

    # ── Canonical-signal identity gate (FAIL CLOSED) ────────────────────────
    # A paper trade is a P&L record of a real contract. If the signal that
    # produced it carries no exact expiry + instrument key, the fill price
    # would come from a nearest-expiry lookup and the record would silently
    # describe a contract the engine never analysed.
    _canonical = _is_canonical_signal_ref(signal_ref)
    if _canonical and (not instrument_key or not _expiry_date):
        logger.warning(
            "paper_trade_signal FAIL-CLOSED: %s has no exact contract identity "
            "(expiry=%s instrument_key=%s) — no paper trade created",
            signal_ref, _expiry_date or "none", str(instrument_key or "") or "none",
        )
        return "skipped: signal contract identity unavailable"

    # Engine auto-weighting: a weight-0 engine doesn't open paper positions
    # either — its paper stats would keep "improving" the numbers of an
    # engine that live users are blocked from following.
    from .services.engine_weights import get_engine_weight

    from .services.signal_sources import source_for_signal_ref as _src_for_ref

    _w_info = get_engine_weight(_src_for_ref(signal_ref) or "TREND", index)
    if _w_info["weight"] <= 0:
        logger.warning(
            "[ENGINE WEIGHT] paper_trade_signal skipped for %s: %s",
            index, _w_info["reason"],
        )
        return "engine auto-disabled by win-rate weight"
    # Engine stage: SHADOW engines are graded, never traded (services/engine_stage.py)
    from .services.engine_stage import allows as _stage_allows

    _ok_stage, _why_stage = _stage_allows(_src_for_ref(signal_ref) or "TREND", live=False)
    if not _ok_stage:
        logger.info("[ENGINE STAGE] paper_trade_signal skipped for %s: %s", index, _why_stage)
        return f"engine in shadow: {_why_stage}"
    from accounts.confidence_calibration import should_block as _calib_block

    _blk, _why_blk = _calib_block(_src_for_ref(signal_ref) or "TREND", vix=_current_vix_or_none())
    if _blk:
        logger.info("[CALIBRATION] paper_trade_signal skipped for %s: %s", index, _why_blk)
        return f"calibration: {_why_blk}"

    _fill_meta = {}
    if _canonical:
        _fill_ltp, _fill_meta = _entry_quote(
            index, strike, option_type, instrument_key=instrument_key
        )
        if not _fill_ltp or _fill_meta.get("identity_verified") is not True:
            logger.warning(
                "paper_trade_signal FAIL-CLOSED: no identity-verified quote for "
                "%s %s%s (%s) — %s",
                index, strike, option_type, instrument_key,
                _fill_meta.get("reason") or "unavailable",
            )
            return "skipped: no identity-verified quote for signal contract"
        live_ltp = float(_fill_ltp)
    else:
        live_ltp = _get_live_ltp(index, strike, option_type) or float(entry_price)
        if live_ltp <= 0:
            live_ltp = float(entry_price)
    # A real buy pays the ask (services/paper_fill.py) — not the last trade
    from .services.paper_fill import entry_fill as _paper_entry_fill

    live_ltp = _paper_entry_fill(live_ltp, _fill_meta) or live_ltp
    # Signal levels are absolute — keep them only while they still make sense
    # for the actual fill; rescale otherwise (see helper docstring).
    live_sl, live_t2, _rescaled = _rescale_levels_if_incoherent(
        live_ltp, entry_price, sl_price, target_price, _src_for_ref(signal_ref) or "TREND"
    )
    if target1_price is not None:
        _, live_t1, _ = _rescale_levels_if_incoherent(
            live_ltp, entry_price, sl_price, target1_price
        )
        if live_t1 >= live_t2:
            live_t1 = round((live_ltp + live_t2) / 2, 2)
    else:
        live_t1 = round((live_ltp + live_t2) / 2, 2)

    # Backfill profiles for pre-existing active users as well as users created
    # after the profile-provisioning receiver was installed. Defaults remain
    # disabled, paper-only, and bounded by the model's risk defaults.
    from django.contrib.auth import get_user_model

    User = get_user_model()
    missing_profile_users = User.objects.filter(is_active=True).filter(
        autotrade_profile__isnull=True
    ).only("id")
    for user in missing_profile_users.iterator():
        AutoTradeProfile.objects.get_or_create(user_id=user.pk)

    from .services.buyer_protection import configured_lots
    from .services.signal_sources import (
        confidence_for_signal_ref,
        paper_skip_reason,
        profile_wants,
        source_for_signal_ref,
    )

    _sig_source = source_for_signal_ref(signal_ref)
    _sig_conf = confidence_for_signal_ref(signal_ref)

    created = 0
    for profile in AutoTradeProfile.objects.filter(user__is_active=True).select_related(
        "user"
    ):
        from django.db import transaction
        from django.db.models import F

        # Only engines this user ticked (TREND by default — unchanged behaviour).
        if not profile_wants(profile, _sig_source):
            continue
        # Each user's own settings — indices, min confidence, risk gates —
        # used to be ignored here (every user got every index's paper trade).
        _skip = paper_skip_reason(profile, index, _sig_conf)
        if _skip:
            logger.info("paper_trade_signal: %s skip — %s", profile.user.username, _skip)
            continue
        lots = configured_lots(profile, live_ltp, live_sl, lot_size)
        if lots <= 0:
            logger.info(
                "paper_trade_signal: %s capital ₹%.0f cannot fund 1 lot @ ₹%.1f — skip",
                profile.user.username, float(profile.trading_capital or 0), live_ltp,
            )
            continue
        qty = lots * lot_size
        cost = round(live_ltp * qty, 2)

        # Serialised create: the conditional debit doubles as the profile-row
        # write lock (same pattern as quick_execute). The exists-check runs
        # INSIDE this atomic block, so a concurrent quick_execute /
        # paper_trade_signal for the same contract cannot slip between the
        # check and the create. On a skip the debit is refunded so the balance
        # is restored — the block still held the lock for the whole check.
        with transaction.atomic():
            changed = AutoTradeProfile.objects.filter(
                pk=profile.pk, virtual_balance__gte=cost
            ).update(virtual_balance=F("virtual_balance") - cost)
            if not changed:
                logger.info(
                    "paper_trade_signal: %s insufficient vbal (%.0f < %.0f) skip",
                    profile.user.username,
                    float(profile.virtual_balance),
                    cost,
                )
                continue

            # Skip if already have a paper trade for this strike+type today
            if AutoTrade.objects.filter(
                user=profile.user,
                index=index,
                strike=strike,
                option_type=option_type,
                paper_trade=True,
                created_at__date=today,
            ).exists():
                AutoTradeProfile.objects.filter(pk=profile.pk).update(
                    virtual_balance=F("virtual_balance") + cost
                )
                continue

            # Max open trades gate — same canonical semantics as _execute_for_user
            # and services/fast_orders.py: count ALL status=OPEN trades (including
            # overnight NRML), never exceeding the per-user limit.
            open_count = AutoTrade.objects.filter(
                user=profile.user, status="OPEN"
            ).count()
            if open_count >= int(profile.max_open_trades or 0):
                AutoTradeProfile.objects.filter(pk=profile.pk).update(
                    virtual_balance=F("virtual_balance") + cost
                )
                logger.info(
                    "%s: max open trades (%d) reached — paper signal skipped",
                    profile.user.username,
                    profile.max_open_trades,
                )
                continue

            _fill_observed_at = _q_observed_dt
            if _fill_meta.get("received_at"):
                from django.utils.dateparse import parse_datetime as _pdt2

                _fill_observed_at = _pdt2(str(_fill_meta["received_at"]))
            AutoTrade.objects.create(
                user=profile.user,
                index=index,
                strike=strike,
                option_type=option_type,
                instrument_token=instrument_key or "",
                expiry=_expiry_date,
                lots=lots,
                lot_size=lot_size,
                quantity=qty,
                entry_price=round(live_ltp, 2),
                sl_price=live_sl,
                target_price=live_t2,
                t1_price=live_t1,
                entry_quote_observed_at=_fill_observed_at,
                entry_quote_age_s=_fill_meta.get("age_s") or quote_age_s,
                entry_quote_source=(
                    _fill_meta.get("data_source")
                    or _fill_meta.get("source")
                    or quote_source
                    or ""
                ),
                entry_quote_provenance=str(_fill_meta.get("provenance") or ""),
                status="OPEN",
                paper_trade=True,
                signal_ref=signal_ref or f"Signal:{index}:{option_type}",
                notes=(
                    f"Auto paper trade on signal @ ₹{live_ltp:.2f}"
                    + (
                        f" | levels rescaled to fill: SL {live_sl:.2f} "
                        f"T1 {live_t1:.2f} T2 {live_t2:.2f}"
                        if _rescaled else ""
                    )
                ),
            )
            profile.refresh_from_db(fields=["virtual_balance"])
        created += 1

    logger.info(
        "paper_trade_signal: %d paper trades created for %s %s%s",
        created,
        index,
        strike,
        option_type,
    )
    return f"created {created}"


# ── Position monitor (every 60s) ─────────────────────────────────────────────


def _time_now():
    import time

    return time.time()


@shared_task(name="autotrade.fast_exit_check", ignore_result=True, expires=2)
def fast_exit_check():
    """SL / target / trail check for open option trades every 1 s.

    monitor_positions runs once a minute — option premiums move several %
    inside a minute, so targets touched between checks were missed and stops
    were noticed only after the premium had fallen well past them
    (2026-10-08: trail 177.87 filled at 163.70; protected stop 203.20 filled
    at 195.60). Prices come from the realtime Redis tick (REAL_LIVE), so a
    faster check sees genuinely newer prices. Drawdown limits and futures stay
    on the 60 s monitor.
    """
    if not _is_market_hours():
        return "outside market hours"
    from django.core.cache import cache as _c

    if not _c.add("fast_exit_check:run", 1, 15):
        return "previous run still active"
    _c.set("hb:fast_exit_check", _time_now(), 3600)
    try:
        from .models import AutoTrade

        n = 0
        for trade in AutoTrade.objects.filter(status="OPEN").select_related("user__autotrade_profile"):
            try:
                _check_trade(trade)
                n += 1
            except Exception as exc:
                logger.error("fast_exit_check trade %d: %s", trade.id, exc)
        try:  # targets watched alongside a stop resting at Upstox (broker_exit)
            from .services.broker_exit import check_watched_targets

            check_watched_targets()
        except Exception as exc:
            logger.error("fast_exit_check watched targets: %s", exc)
        return f"checked {n}"
    finally:
        _c.delete("fast_exit_check:run")


@shared_task(name="autotrade.monitor_positions", acks_late=True)
def monitor_positions():
    """
    Checks open paper trades against LTP from option chain cache.
    For live trades, Upstox SL order handles SL; we only monitor target.
    Also enforces per-user max-drawdown circuit breaker.
    """
    if not _is_market_hours():
        return "outside market hours"

    # Heartbeat for the pipeline watchdog — proves this task is alive
    try:
        import time as _time

        from django.core.cache import cache as _hb_cache

        _hb_cache.set("hb:monitor_positions", _time.time(), 7200)
    except Exception:
        pass

    from .models import AutoTrade, AutoTradeProfile

    # ── Max-drawdown circuit breaker (per user) ───────────────────────────────
    _enforce_drawdown_limits()

    open_trades = AutoTrade.objects.filter(status="OPEN").select_related(
        "user__autotrade_profile"
    )

    closed = 0
    for trade in open_trades:
        try:
            _check_trade(trade)
            closed += 1 if trade.status == "CLOSED" else 0
        except Exception as exc:
            logger.error("Monitor error trade %d: %s", trade.id, exc)

    return f"checked {open_trades.count()} options trades, closed {closed}"


def _enforce_drawdown_limits():
    """
    For each enabled AutoTradeProfile, check if daily_pnl has exceeded the
    daily_loss_limit. If so, disable autotrade for that user and close all
    open positions (kill switch). Sends a Telegram alert to the user.

    MAX_DRAWDOWN_PCT (15%) is a secondary guard — if daily_pnl exceeds
    15% of a notional ₹1L capital, the same action fires regardless of the
    fixed daily_loss_limit setting.
    """
    from .models import AutoTradeProfile, AutoTrade

    MAX_DRAWDOWN_PCT = 15.0        # % of ₹1,00,000 notional = ₹15,000
    NOTIONAL_CAPITAL = 100_000

    profiles = AutoTradeProfile.objects.filter(enabled=True).select_related("user")
    for profile in profiles:
        daily_pnl = float(profile.daily_pnl or 0)
        if daily_pnl >= 0:
            continue  # positive P&L — no action

        loss = abs(daily_pnl)
        limit_breach = loss >= float(profile.daily_loss_limit or 3000)
        drawdown_breach = (loss / NOTIONAL_CAPITAL * 100) >= MAX_DRAWDOWN_PCT

        if not (limit_breach or drawdown_breach):
            continue

        reason = (
            f"Daily loss ₹{loss:,.0f} exceeded "
            + ("loss limit" if limit_breach else f"{MAX_DRAWDOWN_PCT}% drawdown")
        )
        logger.warning(
            "[DRAWDOWN] Tripping kill switch for user %s: %s",
            profile.user.username,
            reason,
        )
        # Disable autotrade for this user
        profile.enabled = False
        profile.save(update_fields=["enabled"])

        # Close all open positions for this user
        open_trades = list(AutoTrade.objects.filter(user=profile.user, status="OPEN"))
        failed = []
        for trade in open_trades:
            try:
                if not _close_trade_market(trade, exit_reason="DRAWDOWN"):
                    failed.append(trade.id)
            except Exception as exc:
                logger.error("[DRAWDOWN] Force-close trade %d failed: %s", trade.id, exc)
                failed.append(trade.id)
        if failed:
            logger.critical(
                "[DRAWDOWN] user %s: %d position(s) could NOT be closed "
                "(trades %s). They may still be OPEN at the broker — manual "
                "action required.", profile.user.username, len(failed), failed,
            )

        # Alert user via Telegram
        _send_drawdown_alert(
            profile.user, reason, daily_pnl, unclosed_trade_ids=failed,
        )


def _close_trade_market(trade, exit_reason: str = "DRAWDOWN"):
    """Force-close a trade: paper books the simulated fill, live sends a real
    broker SELL. A live trade is NEVER marked CLOSED unless the exit order was
    actually accepted by the broker.
    """
    from django.utils import timezone
    from .services.order_fill_verifier import verify_fill

    # Same remaining/open-quantity accounting as _close_trade: any T1 half
    # already booked lives in trade.pnl; only the remainder is closed here.
    remaining_qty = trade.remaining_open_qty()

    if trade.paper_trade:
        ltp, quote_meta = _ltp_and_quote(trade)
        if not ltp or ltp <= 0:
            # No quote for a paper fill: refuse to invent one. 0% P&L on a
            # position we could not price is a fabricated result.
            logger.warning(
                "Trade %d [%s]: no quote available; leaving OPEN rather than "
                "booking a fabricated fill price.", trade.id, exit_reason,
            )
            return False
        pnl = round(
            float(trade.pnl) + (ltp - float(trade.entry_price)) * remaining_qty, 2,
        )
        trade.status = "CLOSED"
        trade.exit_price = ltp
        trade.pnl = pnl
        trade.exit_reason = exit_reason
        trade.closed_at = timezone.now()
        trade.apply_net_pnl()
        _fields = ["status", "exit_price", "pnl", "exit_reason", "closed_at", "net_pnl"]
        if quote_meta:
            _apply_quote_telemetry(trade, quote_meta)
            for _f in (
                "exit_trigger_ltp", "exit_trigger_bid", "exit_trigger_ask",
                "exit_trigger_mid", "exit_trigger_source", "exit_trigger_data_source",
                "exit_trigger_instrument_key", "exit_trigger_received_at",
                "exit_trigger_age_s", "exit_trigger_provenance",
            ):
                _fields.append(_f)
        trade.save(update_fields=_fields)
        return True

    # ── Live: place the exit first, then settle the local record ──
    from .models import AutoTradeProfile
    from .services.broker_adapter import UpstoxAdapter, get_broker_adapter

    prof = AutoTradeProfile.objects.filter(user=trade.user).first()
    if prof and not isinstance(get_broker_adapter(prof), UpstoxAdapter):
        # This app can't read other brokers' books: no SELL through the
        # Upstox service (wrong account) and never CLOSED on an accepted one.
        logger.critical(
            "Trade %d [%s]: broker %s exit can't be confirmed here — manual broker action; "
            "NOT marking CLOSED.", trade.id, exit_reason, prof.broker,
        )
        return False
    if remaining_qty <= 0 and prof and prof.upstox_access_token:
        # Nothing open on the record: the shared routine retires this trade's
        # resting orders on confirmed evidence before the record closes.
        from .services.live_exit import CLOSED, exit_live_position

        res = exit_live_position(trade, get_broker_adapter(prof), kind="X")
        if res.state != CLOSED:
            logger.critical("Trade %d [%s]: %s — %s; trade left OPEN.", trade.id, exit_reason, res.state, res.detail)
            return False
        _close_trade(trade, res.exit_price, exit_reason)
        return True

    if not prof or not prof.upstox_access_token:
        logger.critical(
            "Trade %d [%s]: no live broker token; position may still be OPEN. "
            "NOT marking CLOSED.", trade.id, exit_reason,
        )
        return False

    ltp = _t1_gate_ltp(trade) or None
    if not ltp or ltp <= 0:
        logger.critical(
            "Trade %d [%s]: no gate-validated LTP; refusing to mark CLOSED "
            "without a broker exit. Position may still be OPEN.", trade.id, exit_reason,
        )
        return False

    # Shared routine: broker-held quantity, no second SELL after an unclear
    # one, fill confirmed before CLOSED (services.live_exit).
    from .services.live_exit import CLOSED, exit_live_position

    res = exit_live_position(trade, get_broker_adapter(prof), kind="X")
    if res.state != CLOSED:
        logger.critical(
            "Trade %d [%s]: live exit %s — %s; trade left OPEN.",
            trade.id, exit_reason, res.state, res.detail,
        )
        return False
    _close_trade(trade, res.exit_price, exit_reason)
    return True


def _cancel_sl_best_effort(trade, reason: str):
    """Cancel a trade's broker SL order; never let a cancel error mask the
    caller's own outcome (the exit has already been placed at this point).

    Returns True when the SL is known-retired (or never existed), False when a
    live SL may remain. A swallowed cancel failure here leaves a naked SL that
    can sell a position the app already believes is flat, so it is logged at
    CRITICAL and escalated into the trade's notes.
    """
    if not trade.sl_order_id:
        return True
    try:
        from .services.broker_adapter import get_broker_adapter
        from .models import AutoTradeProfile

        prof = AutoTradeProfile.objects.get(user=trade.user)
        ok = get_broker_adapter(prof).cancel_order(trade.sl_order_id)
        if ok is False:
            raise RuntimeError("broker returned a non-success cancel response")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.critical(
            "[%s] SL cancel FAILED for trade %d (sl_order_id=%s): %s — a naked SL "
            "may be live against a closed position. Verify manually.",
            reason, trade.id, trade.sl_order_id, exc,
        )
        try:
            trade.notes = (
                (trade.notes or "")
                + f" | WARNING [{reason}]: SL cancel failed ({str(exc)[:120]}) — "
                "naked SL may be live. Manual check required."
            )
            trade.save(update_fields=["notes"])
        except Exception:  # noqa: BLE001
            pass
        return False


def _send_drawdown_alert(user, reason: str, daily_pnl: float,
                         unclosed_trade_ids=None):
    try:
        # was `send_telegram_message`, which never existed — the ImportError
        # was swallowed below and these safety alerts were never delivered.
        from accounts.telegram_service import notify_user
        from accounts.models import UserProfile
        unclosed = list(unclosed_trade_ids or [])
        profile = UserProfile.objects.filter(user=user).first()
        if profile and profile.telegram_chat_id:
            closed_line = (
                "All positions closed."
                if not unclosed
                else (
                    f"⚠️ {len(unclosed)} position(s) could NOT be closed "
                    f"(trade {', '.join(str(t) for t in unclosed)}). "
                    "They may still be OPEN at the broker — close them manually NOW."
                )
            )
            from accounts.telegram_format import card, esc, row, signed_inr

            msg = card(
                f"AutoTrade stopped · {user.first_name or user.username}",
                [row("Reason ", reason), row("Daily P&L", signed_inr(daily_pnl), bold_value=True), "", esc(closed_line)],
                footer="Re-enable at /autotrade/broker-setup/",
                emoji="⚠️",
            )
            # Unclosed positions are a must-know; a plain stop follows prefs.
            notify_user(user, msg, kind="critical" if unclosed else "order")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DRAWDOWN] Alert send failed: %s", exc)



# ── P0 LIVE T1 half-exit (real broker order + fill confirmation) ──────────────
# The old T1 code only flipped DB flags (half_exited + simulated P&L + trailing
# SL) and left the FULL position open at the broker — the T2/SL legs then sold
# 50 more while 100 were actually held, i.e. a short 50. The live leg below is
# the fix: a gated broker SELL of the first half whose fill is CONFIRMED via
# the order API, and only the confirmed quantity drives half_exited / P&L /
# SL re-sizing. Paper trades keep the exact legacy simulated booking.

# One T1 SELL per trade, ever. Terminal states never resubmit; pending states
# re-poll the SAME order id; a fresh submission is only reached when
# t1_exit_order_id is empty.
_T1_TERMINAL = frozenset({"FILLED", "REJECTED", "PARTIALLY_FILLED"})
_T1_PENDING = frozenset({"SUBMITTING", "ACCEPTED", "UNKNOWN"})


def _t1_note(trade, note: str):
    """Append an observable note without touching the T1 exit state."""
    trade.notes = (trade.notes or "") + f" | {note}"
    try:
        trade.save(update_fields=["notes"])
    except Exception:  # noqa: BLE001
        logger.error("Could not persist T1 note for trade %d", trade.id)


def _t1_record(trade, state: str, note: str):
    """Persist a T1 exit state transition + note. Gate failures/deferrals use
    _t1_note (no order id exists yet → the leg stays retryable)."""
    trade.t1_exit_state = state
    trade.notes = (trade.notes or "") + f" | {note}"
    try:
        trade.save(update_fields=["t1_exit_state", "notes"])
    except Exception:  # noqa: BLE001
        logger.error("Could not persist T1 state for trade %d", trade.id)


def _target_bracket_order_id(trade) -> str:
    """FastExec target order id — stored only in notes as ``tgt=<id>``."""
    m = re.search(r"(?:^|\s)tgt=([A-Za-z0-9_\-]+)", trade.notes or "")
    return m.group(1) if m else ""


def _cancel_fast_target_bracket(trade, profile) -> bool:
    """Provably cancel a standing FastExec FULL-Q target order before a T1 SELL.

    The fast path places a target SELL for the FULL quantity (id kept only in
    notes as ``tgt=<id>``). If it is still live, our T1 SELL of the first half
    would sit on top of it — the broker would then exit FULL target qty PLUS
    our half, i.e. the account goes net-short. Fail-closed: unless we can PROVE
    the target was cancelled (adapter returns True, or the TGT-CANCELLED note
    marker already proves it), the T1 SELL never goes out.
    """
    tid = _target_bracket_order_id(trade)
    if not tid:
        return True  # no target bracket on this trade (legacy path)
    if "TGT-CANCELLED" in (trade.notes or ""):
        return True  # already proven cancelled (idempotent across retries)
    try:
        from .services.broker_adapter import get_broker_adapter

        adapter = get_broker_adapter(profile)
        cancelled = bool(adapter.cancel_order(tid))
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Trade %d — cannot prove target bracket %s cancelled: %s",
            trade.id, tid, exc,
        )
        return False
    if not cancelled:
        logger.warning(
            "Trade %d — target bracket %s cancel returned False (fail closed)",
            trade.id, tid,
        )
        return False
    _t1_note(trade, f"TGT-CANCELLED {tid}")
    return True


def _t1_gate_ltp(trade) -> float:
    """Genuine, gate-validated live quote — used ONLY when the broker confirms a
    T1 fill but omits the avg price. Never a fabricated/simulated number."""
    try:
        from .services.quote_gate import check_execution_quote

        q = check_execution_quote(
            trade.instrument_token, trade.index, trade.strike, trade.option_type
        )
        return float(q.ltp) if q and q.allowed and q.ltp else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _resize_sl_after_t1(token, trade, reason: str) -> bool:
    """Immediately re-size the passive broker SL to the AUTHORITATIVE remaining
    open quantity (recreate_sl_order → remaining_open_qty()). Runs on
    confirmed fill facts only. Fail-soft: the 2-min protect_sl_orders loop
    backstops, and remaining_open_qty() is exactly the qty the SL must protect."""
    try:
        from .services.sl_protector import recreate_sl_order
        from .services.upstox_orders import UpstoxOrderService

        ok, msg = recreate_sl_order(
            UpstoxOrderService(token), trade, reason=reason
        )
        if ok:
            _t1_note(trade, f"SL resized→qty {trade.remaining_open_qty()} ({reason})")
        else:
            logger.warning(
                "Trade %d — SL resize after T1 failed: %s (protector backstops)",
                trade.id, msg,
            )
        return ok
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Trade %d — SL resize after T1 exception: %s (protector backstops)",
            trade.id, exc,
        )
        return False


def _book_second_half(trade):
    """After a CONFIRMED full live T1 fill: mark the second half risk-free and
    trail the SL to cost + 5%. (First-half P&L was already booked inside
    _confirm_t1_fill from the broker-confirmed fill — never double-count.)"""
    half_qty = trade.quantity // 2
    if half_qty <= 0:
        return
    trail_sl = round(float(trade.entry_price) * 1.05, 2)
    trade.half_exited = True
    trade.trailing_sl_price = trail_sl
    trade.notes = (
        (trade.notes or "")
        + f" | 2nd half risk-free (T1 filled {half_qty}), trail SL→{trail_sl:.1f}"
    )
    trade.save(update_fields=["half_exited", "trailing_sl_price", "notes"])


def _pnl_basis_note(trade) -> str:
    """Marker when live P&L is booked before the broker confirmed the entry
    fill price: that booking used the decision quote, so live_policy keeps
    new live entries refused until it is settled by hand."""
    from .services.live_policy import PNL_BASIS_MARK

    if trade.paper_trade or (trade.fill_price_actual is not None and float(trade.fill_price_actual) > 0):
        return ""
    return f" | {PNL_BASIS_MARK}: booked from the decision quote (entry fill price not confirmed)"


def _confirm_t1_fill(token, trade, expected_qty: int) -> str:
    """Poll the broker for the T1 exit order fill; persist broker-confirmed
    facts; book P&L ONLY from the confirmed fill; re-size the passive SL.

    Returns one of FILLED / PARTIALLY_FILLED / REJECTED / UNKNOWN.
    TIMEOUT/ERROR → UNKNOWN (position and SL untouched, reconcile later).
    """
    from .services.order_fill_verifier import verify_fill
    from .services.upstox_orders import UpstoxOrderService

    entry = float(trade.entry_price)
    try:
        result = verify_fill(
            UpstoxOrderService(token), trade.t1_exit_order_id, expected_qty
        )
    except Exception as exc:  # noqa: BLE001
        _t1_record(trade, "UNKNOWN", f"T1 fill verification error: {exc}")
        return "UNKNOWN"

    # ── FILLED (full intended half) ───────────────────────────────────
    if result.status == "FILLED":
        filled = int(result.filled_qty or expected_qty)
        # Broker reports complete but filled < expected (rare) → treat partial.
        if filled >= expected_qty:
            price = float(result.fill_price or 0)
            if price <= 0:
                # No broker avg price → use a gate-validated genuine quote, else
                # stay UNKNOWN (P&L must never be booked from a fabricated price).
                price = _t1_gate_ltp(trade)
                if price <= 0:
                    _t1_record(
                        trade, "UNKNOWN",
                        "T1 fill confirmed but no avg price & no genuine quote (P&L not booked)",
                    )
                    return "UNKNOWN"
                trade.notes = (trade.notes or "") + " (P&L at gate LTP)"
            trade.t1_exit_state = "FILLED"
            trade.t1_exit_verified = True
            trade.t1_exit_fill_qty_actual = filled
            trade.t1_exit_fill_price_actual = price
            trade.t1_exit_is_partial = False
            trade.pnl = round(float(trade.pnl) + (price - trade.pnl_entry_price()) * filled, 2)
            trade.notes = (trade.notes or "") + (
                f" | T1 FILLED {filled} @ ₹{price:.2f}"
            ) + _pnl_basis_note(trade)
            # Trail SL to cost + 5% BEFORE resizing so recreate_sl_order uses the
            # trailing level for the remaining half.
            trade.trailing_sl_price = round(entry * 1.05, 2)
            trade.save(
                update_fields=[
                    "t1_exit_state", "t1_exit_verified", "t1_exit_fill_qty_actual",
                    "t1_exit_fill_price_actual", "t1_exit_is_partial", "pnl",
                    "trailing_sl_price", "notes",
                ]
            )
            _resize_sl_after_t1(token, trade, "T1 full fill trail")
            return "FILLED"
        result.status = "PARTIAL"  # fallthrough

    # ── PARTIAL fill ──────────────────────────────────────────────────
    if result.status == "PARTIAL":
        filled = int(result.filled_qty or 0)
        price = float(result.fill_price or 0)
        if price <= 0 and filled > 0:
            price = _t1_gate_ltp(trade)
        trade.t1_exit_state = "PARTIALLY_FILLED"
        trade.t1_exit_verified = True
        trade.t1_exit_fill_qty_actual = filled
        trade.t1_exit_fill_price_actual = price
        trade.t1_exit_is_partial = True
        if filled > 0 and price > 0:
            trade.pnl = round(float(trade.pnl) + (price - trade.pnl_entry_price()) * filled, 2)
            trade.notes = (trade.notes or "") + (
                f" | T1 PARTIAL {filled}/{expected_qty} @ ₹{price:.2f}"
            ) + _pnl_basis_note(trade)
        else:
            trade.notes = (trade.notes or "") + (
                f" | T1 PARTIAL {filled}/{expected_qty} (no fill price facts)"
            )
        trade.save(
            update_fields=[
                "t1_exit_state", "t1_exit_verified", "t1_exit_fill_qty_actual",
                "t1_exit_fill_price_actual", "t1_exit_is_partial", "pnl", "notes",
            ]
        )
        # Resize SL to actual remaining at the ORIGINAL level — no trail.
        _resize_sl_after_t1(token, trade, "T1 partial fill")
        return "PARTIALLY_FILLED"

    # ── REJECTED (terminal — never auto-resubmit) ─────────────────────
    if result.status == "REJECTED":
        _t1_record(trade, "REJECTED", f"T1 REJECTED: {result.reject_reason}")
        return "REJECTED"

    # ── TIMEOUT / ERROR → UNKNOWN (reconcile; never book, never shrink) ──
    _t1_record(trade, "UNKNOWN", "T1 fill unconfirmed (will reconcile)")
    return "UNKNOWN"


def _handle_live_t1_exit(token, trade) -> str:
    """P0 live T1 half-exit: gate-stacked broker SELL + fill-confirmed booking.

    Returns:
      "FILLED"            → full intended half exited with a priced, confirmed fill
      "PARTIALLY_FILLED"  → confirmed partial fill booked (SL already resized)
      "REJECTED"          → terminal rejection (never auto-resubmit)
      "UNKNOWN"           → fill unconfirmed / ambiguous (position untouched)
      "SKIPPED"           → gate-deferred or already handled (no action this cycle)

    Invariants:
      * half_exited/T1 fields/P&L are set ONLY from broker-confirmed facts.
      * The passive SL is never reduced before a fill is confirmed.
      * One T1 SELL per trade — never re-submitted once t1_exit_order_id exists.
    """
    expected_qty = max(trade.quantity // 2, 1)

    # Order already exists → terminal/pending handling, never a second SELL.
    if trade.t1_exit_order_id:
        if trade.t1_exit_state in _T1_TERMINAL:
            return trade.t1_exit_state
        return _confirm_t1_fill(token, trade, expected_qty)

    profile = trade.user.autotrade_profile
    if profile is None or not getattr(profile, "is_connected", False):
        _t1_note(trade, "T1 DEFERRED: broker not connected")
        return "SKIPPED"

    # Gate 1 — execution guard (fail-closed circuit breakers / feed health).
    try:
        from .services.execution_guard import pre_trade_gate

        _g_ok, _g_reason = pre_trade_gate(trade.index, paper_trade=False)
        if not _g_ok:
            _t1_note(trade, f"T1 DEFERRED: execution guard: {_g_reason}")
            return "SKIPPED"
    except Exception as exc:  # noqa: BLE001
        _t1_note(trade, f"T1 DEFERRED (fail-closed execution guard): {exc}")
        return "SKIPPED"

    # Gate 2 — live readiness (token / risk agreement / kill switch).
    try:
        from .services.live_readiness import live_readiness

        _ready, _issues = live_readiness(trade.user, profile)
        if not _ready:
            _t1_note(
                trade,
                "T1 DEFERRED: readiness: " + ",".join(i["code"] for i in _issues),
            )
            return "SKIPPED"
    except Exception as exc:  # noqa: BLE001
        _t1_note(trade, f"T1 DEFERRED (fail-closed live readiness): {exc}")
        return "SKIPPED"

    # Gate 3 — instrument↔index context sanity.
    try:
        from .services.quote_gate import validate_execution_context

        _ctx_ok, _ctx_reason = validate_execution_context(
            trade.instrument_token, trade.index, trade.strike, trade.option_type
        )
        if not _ctx_ok:
            _t1_note(trade, f"T1 DEFERRED: execution context: {_ctx_reason}")
            return "SKIPPED"
    except Exception as exc:  # noqa: BLE001
        _t1_note(trade, f"T1 DEFERRED (fail-closed context): {exc}")
        return "SKIPPED"

    # Gate 4 — genuine, trusted, fresh quote (rejects synthetic/stale/missing).
    # Upstox keys validate through the quote gate; broker-native keys (Dhan
    # "SEGMENT:SECURITY_ID", Kite tradingsymbols) contain ":" not "|", so the
    # Upstox-prefixed Redis quote tier structurally can't serve them — the
    # genuine LIVE broker quote IS the provenance this gate exists to require.
    _broker_native = ":" in str(trade.instrument_token or "")
    if _broker_native:
        _g_ltp, _g_meta = _ltp_and_quote(trade)
        _quote_ok = bool(_g_ltp) and (_g_meta or {}).get("provenance") == "REAL_LIVE"
        _quote_reason = "" if _quote_ok else "no fresh broker quote"
    else:
        try:
            from .services.quote_gate import check_execution_quote

            _q = check_execution_quote(
                trade.instrument_token, trade.index, trade.strike, trade.option_type
            )
            _quote_ok, _quote_reason = _q.allowed, _q.reason
        except Exception as exc:  # noqa: BLE001
            _quote_ok, _quote_reason = False, f"fail-closed quote: {exc}"
    if not _quote_ok:
        _t1_note(trade, f"T1 DEFERRED: {_quote_reason}")
        return "SKIPPED"

    # Gate 5 — FastExec FULL-Q target bracket must be provably cancelled.
    if not _cancel_fast_target_bracket(trade, profile):
        return "SKIPPED"

    # Gate 5b — shared exit safety (services.live_exit.exit_preflight): broker
    # positions + order book readable, held ≥ the T1 quantity, no exit SELL of
    # this trade working, unresolved or already filled.
    try:
        from .services.broker_adapter import UpstoxAdapter, get_broker_adapter
        from .services.live_exit import exit_preflight

        _t1_adapter = get_broker_adapter(profile)
        if not isinstance(_t1_adapter, UpstoxAdapter):
            _t1_note(trade, "T1 DEFERRED: this broker's books can't be read — no T1 SELL")
            return "SKIPPED"
        _pf_ok, _pf_reason = exit_preflight(trade, _t1_adapter, expected_qty)
        if not _pf_ok:
            _t1_note(trade, f"T1 DEFERRED: {_pf_reason}")
            return "SKIPPED"
    except Exception as exc:  # noqa: BLE001
        _t1_note(trade, f"T1 DEFERRED (fail-closed exit preflight): {exc}")
        return "SKIPPED"

    # Gate 6 — idempotency: one T1 SELL per trade, ever.
    _idem = f"AUTOTRADET1:{trade.id}:filled{trade.t1_exit_fill_qty_actual or 0}"
    try:
        from .services.quote_gate import claim_idempotency

        if not claim_idempotency(str(trade.user_id), _idem):
            _t1_note(trade, f"T1 blocked: duplicate request ({_idem})")
            return "SKIPPED"
    except Exception as exc:  # noqa: BLE001
        _t1_note(trade, f"T1 DEFERRED (idempotency error): {exc}")
        return "SKIPPED"

    # Gate 7 — broker submission.
    try:
        from .services.broker_adapter import get_broker_adapter

        adapter = get_broker_adapter(profile)
        from .services.order_outcome import order_tag

        exit_order_id = adapter.place_market_sell(
            trade.instrument_token, expected_qty, product=trade.product_type or "MIS",
            tag=order_tag("T", trade.id),
        )
    except Exception as exc:  # noqa: BLE001
        # Ambiguous (broker may or may not have accepted) → UNKNOWN, no blind
        # resubmit; backstop reconciles. Never book anything.
        _t1_record(
            trade, "UNKNOWN", f"T1 submission ambiguous (no blind resubmit): {exc}"
        )
        return "UNKNOWN"

    if not exit_order_id:
        _t1_record(
            trade, "UNKNOWN", "T1 submission returned no order id (ambiguous)"
        )
        return "UNKNOWN"

    # ACCEPTED ≠ FILLED. Persist the order id so a worker restart / duplicate
    # cycle verifies THIS order instead of submitting a second one.
    trade.t1_exit_state = "ACCEPTED"
    trade.t1_exit_order_id = exit_order_id
    trade.t1_idempotency_key = _idem
    trade.t1_exit_submitted_at = timezone.now()
    trade.notes = (trade.notes or "") + f" | T1 SELL {exit_order_id}"
    try:
        trade.save(
            update_fields=[
                "t1_exit_state", "t1_exit_order_id", "t1_idempotency_key",
                "t1_exit_submitted_at", "notes",
            ]
        )
    except Exception as exc:  # noqa: BLE001
        # A concurrent worker already persisted the T1 order (unique key) —
        # withdraw our claim and let the surviving order be verified; never
        # double-sell.
        logger.error(
            "Trade %d — T1 ACCEPTED persistence failed: %s (no resubmit)",
            trade.id, exc,
        )
        trade.t1_exit_state = "UNKNOWN"
        try:
            trade.save(update_fields=["t1_exit_state"])
        except Exception:  # noqa: BLE001
            pass
        return "UNKNOWN"

    logger.info(
        "Trade %d — live T1 SELL submitted: %s (verifying fill)",
        trade.id, exit_order_id,
    )
    return _confirm_t1_fill(token, trade, expected_qty)


def _verify_pending_t1_exits() -> dict:
    """Backstop for the T1 exit leg (called by autotrade.verify_pending_fills).

    Verifies any SUBMITTING / ACCEPTED / UNKNOWN live T1 exit order against the
    broker so a pending fill is reconciled even if the price dropped back below
    T1 (the monitor no longer re-fires it) or a worker died between submit and
    confirm. Confirmed full fills also book the risk-free second half that the
    monitor path would have booked.
    """
    from .models import AutoTrade

    counts = {"FILLED": 0, "PARTIALLY_FILLED": 0, "REJECTED": 0, "UNKNOWN": 0}
    qs = (
        AutoTrade.objects.filter(status="OPEN", paper_trade=False)
        .exclude(t1_exit_order_id="")
        .select_related("user__autotrade_profile")
    )
    for trade in qs:
        try:
            expected = max(trade.quantity // 2, 1)
            if expected <= 0:
                continue
            if trade.t1_exit_state in _T1_TERMINAL:
                continue  # already resolved — don't re-poll / re-resize SL
            result = _confirm_t1_fill(
                trade.user.autotrade_profile.upstox_access_token, trade, expected
            )
            if result == "FILLED":
                _book_second_half(trade)
            counts[result if result in counts else "UNKNOWN"] += 1
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "T1 backstop verification failed for trade %d: %s", trade.id, exc
            )
    return counts


_LIVE_STATE_FIELDS = [
    "status", "half_exited", "trailing_sl_price", "trail_high_water", "pnl", "quantity",
    "exit_price", "exit_reason", "closed_at", "max_favorable_ltp", "max_adverse_ltp",
    "t1_exit_submitted_at", "sl_order_id", "notes",
]


def _check_trade(trade):
    """Evaluate one open trade (SL / T1 / T2 / trail / time-stop).

    Called by the 60 s monitor AND the 3 s fast_exit_check, so it holds a
    per-trade lock and re-reads the row: two runs can never book T1 twice or
    close the same trade twice.
    """
    from django.core.cache import cache as _lk

    key = f"chk_trade:{trade.pk}"
    if not _lk.add(key, 1, 30):
        return
    try:
        # Re-read only the state that changes while a trade is open, so a
        # caller holding an older copy can't re-book T1 / re-close; a full
        # refresh would also drop the cached user/profile objects.
        try:
            trade.refresh_from_db(fields=_LIVE_STATE_FIELDS)
        except Exception:
            return
        if trade.status != "OPEN":
            return
        _check_trade_inner(trade)
    finally:
        _lk.delete(key)


def _check_trade_inner(trade):
    ltp, quote_meta = _ltp_and_quote(trade)

    if not ltp:
        return

    ltp = float(ltp)

    # ── Move-extremes telemetry (MAX FAVORABLE / MAX ADVERSE premium) ──
    # Pure observation while the position is open: the closest LTP got to
    # target vs the worst it printed. Persisted only on a new extreme so the
    # 60s monitor never churns the DB on unchanged values.
    try:
        fav = float(trade.max_favorable_ltp) if trade.max_favorable_ltp else None
        adv = float(trade.max_adverse_ltp) if trade.max_adverse_ltp else None
        if (fav is None or ltp > fav) or (adv is None or ltp < adv):
            trade.max_favorable_ltp = _dec_or_0(max(ltp, fav or ltp))
            trade.max_adverse_ltp = _dec_or_0(min(ltp, adv or ltp))
            trade.save(
                update_fields=["max_favorable_ltp", "max_adverse_ltp"]
            )
    except Exception as _mx_exc:
        logger.debug("Move-extreme tracking failed for trade %d: %s", trade.id, _mx_exc)

    # Push live position data via WebSocket
    try:
        from .position_publisher import publish_positions_for_user

        publish_positions_for_user(trade.user_id)
    except Exception:
        pass
    # Exit v2: a trade that has been up 15% gets its stop lifted to entry
    # before the time-stop / SL checks below read it (services/trailing_sl.py).
    try:
        from .services.trailing_sl import protect_winner

        protect_winner(trade, ltp)
    except Exception as _pw_exc:
        logger.debug("protect_winner failed for trade %d: %s", trade.id, _pw_exc)

    sl = float(trade.trailing_sl_price or trade.sl_price)
    tgt = float(trade.target_price)
    entry = float(trade.entry_price)
    t1 = float(trade.t1_price or tgt)  # T1 = first target; tgt is T2

    # ── Time-stop: exit stagnant positions (theta bleed) ─────────────
    # A long option that has gone nowhere for TIME_STOP_MINUTES is a slow
    # loss — theta decays it the whole time even though SL never triggers.
    # Only fires while the trade is still in no-man's land: not yet at T1,
    # premium below entry + TIME_STOP_MIN_GAIN_PCT, and above the SL (SL/
    # trailing logic below owns everything at or under the stop).
    # NRML overnight swings are exempt — a 45-minute stagnation rule makes
    # no sense on a multi-day hold.
    _exit_attempted = False
    if not trade.half_exited and ltp > sl and trade.product_type != "NRML":
        try:
            _age_min = (timezone.now() - trade.created_at).total_seconds() / 60.0
            if (
                _age_min >= TIME_STOP_MINUTES
                and ltp < entry * (1 + TIME_STOP_MIN_GAIN_PCT / 100.0)
            ):
                # Trend-aware stagnation: a flat option in a SUPPORTIVE trend
                # is consolidation, not failure. 2026-07-10: four CE positions
                # were time-stopped 10:36-11:06 on a +1% trend day — the same
                # strike hit T2 twice within the next 3 hours. When the 5m+15m
                # tape agrees with the position, give it 2× the window and cut
                # only if it's actually RED (below entry, theta bleeding).
                _tape = _mtf_tape(trade.index)
                _aligned = _tape_supports(trade)
                if _aligned and (_age_min < TIME_STOP_MINUTES * 2 or ltp >= entry):
                    logger.info(
                        "Trade %d — time-stop DEFERRED (trend %s supports %s, "
                        "age %.0fm, LTP ₹%.1f vs entry ₹%.1f)",
                        trade.id, _tape, trade.option_type, _age_min, ltp, entry,
                    )
                else:
                    _exit_attempted = not trade.paper_trade
                    _live = _execute_live_market_exit(trade, ltp) if not trade.paper_trade else None
                    # "TIMESTOP" (8 chars): AutoTrade.exit_reason is max_length=8
                    _close_trade(trade, _live_exit_price(_live, ltp), "TIMESTOP", quote_meta=quote_meta)
                    logger.info(
                        "Trade %d — TIME_STOP after %.0f min: LTP ₹%.1f vs entry ₹%.1f (< +%d%%)",
                        trade.id, _age_min, ltp, entry, TIME_STOP_MIN_GAIN_PCT,
                    )
                    return
        except Exception as _ts_exc:
            if _exit_attempted:
                # A live exit was attempted and is not confirmed (or failed):
                # nothing else may SELL this tick — T1 / target / stop logic
                # below would send a second SELL next to it.
                logger.error("Trade %d — time-stop exit not confirmed (%s); no further exit logic this cycle",
                             trade.id, _ts_exc)
                return
            logger.debug("Time-stop check failed for trade %d: %s", trade.id, _ts_exc)

    # ── Partial booking at T1 (50% exit, SL trails to cost) ──────────
    if not trade.half_exited and ltp >= t1:
        half_qty = trade.quantity // 2
        if half_qty > 0:
            if trade.paper_trade:
                # ── PAPER T1: exact legacy simulated booking (strategy unchanged) ──
                trade.half_exited = True
                # When the half was booked — the Orders ledger showed the
                # paper T1 leg at the ENTRY time because nothing recorded it.
                trade.t1_exit_submitted_at = timezone.now()
                # Trail SL to cost + 5% buffer so the second half is risk-free
                trail_sl = round(entry * 1.05, 2)
                trade.trailing_sl_price = trail_sl
                from .services.paper_fill import exit_fill as _paper_exit_fill

                _t1_px = _paper_exit_fill(ltp, quote_meta, "T1") or ltp     # sells at the bid
                trade.pnl = round(float(trade.pnl) + (_t1_px - entry) * half_qty, 2)
                trade.notes = (
                    (trade.notes or "")
                    + f" | T1 HIT @{ltp:.1f} (filled {_t1_px:.1f}): booked {half_qty} lots, trail SL→{trail_sl:.1f}"
                )
                trade.save(
                    update_fields=[
                        "half_exited", "t1_exit_submitted_at",
                        "trailing_sl_price", "pnl", "notes",
                    ]
                )
                logger.info(
                    "Trade %d — T1 partial exit: %d lots at ₹%.1f, trail SL→%.1f",
                    trade.id,
                    half_qty,
                    ltp,
                    trail_sl,
                )
            else:
                # ── LIVE T1: real broker SELL + authoritative fill (P0) ──
                # half_exited / trail SL / P&L are only ever derived from
                # broker-confirmed fill facts inside _handle_live_t1_exit.
                _profile = trade.user.autotrade_profile
                _token = _profile.upstox_access_token if _profile else None
                # Dhan/Kite trades carry their own broker identity (no Upstox
                # token needed) — the SELL goes through the broker adapter and
                # Upstox-specific fill verification simply records UNKNOWN.
                _broker_native = ":" in str(trade.instrument_token or "")
                try:
                    if not _token and not _broker_native:
                        _t1_note(trade, "T1 DEFERRED: broker token unavailable")
                    elif _handle_live_t1_exit(_token, trade) == "FILLED":
                        _book_second_half(trade)
                        logger.info(
                            "Trade %d — LIVE T1 fill confirmed: %d lots sold, "
                            "2nd half risk-free trail SL→%.2f",
                            trade.id,
                            half_qty,
                            float(trade.trailing_sl_price or 0),
                        )
                except Exception as _t1_exc:
                    # A crash mid-lifecycle must never fabricate a booking;
                    # _verify_pending_t1_exits reconciles by order id.
                    logger.error(
                        "Trade %d — live T1 handler exception: %s", trade.id, _t1_exc
                    )

        # Phase 8: snapshot T1 facts into TradeMemory when the T1 half-exit
        # actually booked. Idempotent + fail-soft; the _close_trade hook later
        # applies the final exit facts to the same source-linked record.
        if trade.half_exited:
            try:
                from .trade_memory_bridge import capture_autotrade

                capture_autotrade(trade)
            except Exception:
                pass

        # Check if remaining half hits T2
        if ltp >= tgt:
            _t2_exit_or_ride(trade, ltp, t1, quote_meta)
            return

        # ── Continuous trailing SL after T1 ──────────────────────
        try:
            from .services.trailing_sl import update_trailing_sl
            update_trailing_sl(trade, ltp)
        except Exception as exc:
            logger.debug("Trail update failed for trade %d: %s", trade.id, exc)
        return

    # ── Continuous trailing SL after T1 (every tick, not only the T1 tick) ──
    # The block above only runs on the tick T1 is first hit; without this the
    # 20%-below-HWM trail in services/trailing_sl.py never ran again.
    if trade.half_exited:
        try:
            from .services.trailing_sl import update_trailing_sl
            update_trailing_sl(trade, ltp)
        except Exception as exc:
            logger.debug("Trail update failed for trade %d: %s", trade.id, exc)

    # ── T2 full exit ──────────────────────────────────────────────────
    if ltp >= tgt:
        _t2_exit_or_ride(trade, ltp, t1, quote_meta)
        return

    # ── SL / trailing SL ─────────────────────────────────────────────
    # For paper trades check SL directly; for live trades Upstox SL order handles it
    # but we also enforce trailing SL (which is updated above, not on Upstox)
    active_sl = float(trade.trailing_sl_price or trade.sl_price)
    if trade.paper_trade and ltp <= active_sl:
        reason = "TRAIL_SL" if trade.trailing_sl_price else "SL"
        _close_trade(trade, ltp, reason, quote_meta=quote_meta)
    elif (
        not trade.paper_trade
        and (trade.product_type == "NRML" or not trade.sl_order_id)
        and ltp <= active_sl
    ):
        # Live positions without a working broker-side stop need the SL
        # enforced in software:
        #  - NRML: broker SL orders are DAY validity — they die at close, so
        #    from the next session the position has no broker-side stop.
        #  - no sl_order_id: one-click quick-execute live trades never place
        #    a broker SL at all; without this branch they had NO stop.
        # (The market exit cancels any SL order that does still exist, so
        # there's no double-fill risk same-day.)
        try:
            _live = _execute_live_market_exit(trade, ltp)
            _close_trade(trade, _live_exit_price(_live, ltp), "TRAIL_SL" if trade.trailing_sl_price else "SL",
                         quote_meta=quote_meta)
        except Exception as exc:
            logger.error("NRML software SL exit failed for trade %d: %s", trade.id, exc)
    elif (
        not trade.paper_trade
        and trade.trailing_sl_price
        and ltp <= float(trade.trailing_sl_price)
    ):
        # Live trade: trailing SL breached — cancel SL order and close in DB
        try:
            _live = _execute_live_market_exit(trade, ltp)
            _close_trade(trade, _live_exit_price(_live, ltp), "TRAIL_SL", quote_meta=quote_meta)
        except Exception as exc:
            logger.error("Trail SL live exit failed for trade %d: %s", trade.id, exc)


def _t2_exit_or_ride(trade, ltp: float, t1: float, quote_meta=None) -> None:
    """LTP is at/above T2. Close as before, unless the half-exited runner is
    trend-aligned — then ratchet its trail (max of T1 and RUNNER_TRAIL_PCT
    below the high) and keep it open; exit as TRAIL_SL once LTP breaches it.

    Exit v2 trades (paper always; live with EXIT_V2_LIVE) ride past T2 without
    the tape check — reaching T2 is itself the trend. 21 Oct 2026 replay, 69
    signals / 9 sessions on 1-min premiums: closing at T2 −132 % summed vs
    riding +102 %; riding lost 1–8 % on 7 trades and gained 16–138 % on 6
    (21 Oct: SENSEX 74000PE closed at T2 ₹399 at 11:31, the fall ran 3 h more).
    The runner's stop never drops below T1, so the give-back is bounded."""
    from .services.trailing_sl import exit_v2_active

    if trade.half_exited and trade.product_type != "NRML" and (exit_v2_active(trade) or _tape_supports(trade)):
        from decimal import Decimal, ROUND_HALF_UP

        hwm = max(float(trade.trail_high_water or 0), ltp)
        cur = float(trade.trailing_sl_price or trade.sl_price)
        new_trail = round(max(cur, t1, hwm * (1 - RUNNER_TRAIL_PCT / 100.0)), 2)
        if ltp > new_trail:
            fields = []
            if hwm > float(trade.trail_high_water or 0):
                trade.trail_high_water = Decimal(str(hwm)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                fields.append("trail_high_water")
            if new_trail > cur:
                trade.trailing_sl_price = Decimal(str(new_trail)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                trade.notes = (trade.notes or "") + (
                    f" | RUNNER past T2 @{ltp:.1f}: trail →{new_trail:.1f}"
                )
                fields += ["trailing_sl_price", "notes"]
            if fields:
                trade.save(update_fields=fields)
            if "trailing_sl_price" in fields and not trade.paper_trade:
                from .services.trailing_sl import _promote_on_broker

                _promote_on_broker(trade, new_trail)
            return
        _ok, _px = _exit_trade_for_target(trade, ltp)
        if _ok:
            _close_trade(trade, _px, "TRAIL_SL", quote_meta=quote_meta)
        return
    _ok, _px = _exit_trade_for_target(trade, ltp)
    if _ok:
        _close_trade(trade, _px, "TARGET", quote_meta=quote_meta)


def _exit_trade_for_target(trade, ltp: float) -> tuple[bool, float | None]:
    """(exit confirmed, price to book). Paper: (True, ltp). Live: the
    broker-evidenced price once the exit is confirmed; (False, None) keeps
    the trade OPEN for the next cycle."""
    if trade.paper_trade:
        return True, ltp
    try:
        return True, _live_exit_price(_execute_live_market_exit(trade, ltp), ltp)
    except Exception as exc:
        logger.error("Target live exit failed for trade %d: %s", trade.id, exc)
        return False, None


def _execute_live_market_exit(trade, ltp: float | None = None):
    """Exit a live trade at the broker.

    Upstox: the shared routine (services.live_exit) — returns its ExitResult
    only when the broker proves the position closed (confirmed fill, or a
    listed zero position); anything else raises ExitNotConfirmed so every
    caller keeps the trade OPEN and retries. The result's exit_price is the
    broker-evidenced fill average (None = unresolved, never invented).

    Other brokers (no order-book / positions read here): nothing is sent;
    ExitNotConfirmed(BLOCKED) — the trade stays OPEN for manual action."""
    if trade.paper_trade:
        return ""

    profile = trade.user.autotrade_profile
    from .services.broker_adapter import UpstoxAdapter, get_broker_adapter

    adapter = get_broker_adapter(profile)
    if isinstance(adapter, UpstoxAdapter):
        from .services.live_exit import CLOSED, ExitNotConfirmed, exit_live_position

        result = exit_live_position(trade, adapter, kind="X")
        if result.state != CLOSED:
            raise ExitNotConfirmed(result)
        return result

    # Other brokers: this app can't read their order book or positions, so
    # an exit fill can never be confirmed — no SELL is sent and the trade is
    # never marked CLOSED on an accepted one. Live entry is blocked for them
    # (services.live_policy); this only fires for a position opened earlier.
    from .services.live_exit import BLOCKED, ExitNotConfirmed, ExitResult

    logger.critical("Trade %d: live exit for broker %s can't be confirmed — manual broker action",
                    trade.id, getattr(profile, "broker", "?"))
    raise ExitNotConfirmed(ExitResult(BLOCKED, detail=f"broker {getattr(profile, 'broker', '?')}: exit fills "
                                                      "can't be confirmed here — manual broker action"))


def _live_exit_price(result, ltp):
    """Price to book a live exit at: the broker-evidenced fill average for a
    shared-routine result (None = unresolved), else the caller's LTP (other
    brokers' accepted-sell path)."""
    from .services.live_exit import ExitResult

    return result.exit_price if isinstance(result, ExitResult) else ltp


def _close_trade(trade, exit_price: float | None, reason: str, quote_meta: dict | None = None):
    if exit_price is None:
        return _close_live_unpriced(trade, reason)
    # When T1 partial exit occurred, its P&L already sits in trade.pnl (booked
    # from the broker-confirmed fill quantity for live, or the simulated fill
    # for paper). Only the REMAINING open qty is still open — use
    # remaining_open_qty() so partial/exact fills are accounted precisely.
    if trade.paper_trade:
        # A real sell gets the bid; stop orders fill below the trigger
        from .services.paper_fill import exit_fill as _paper_exit_fill

        exit_price = _paper_exit_fill(exit_price, quote_meta, reason) or exit_price
    remaining_qty = trade.remaining_open_qty()
    remaining_pnl = round((exit_price - trade.pnl_entry_price()) * remaining_qty, 2)
    # trade.pnl already holds any first/T1-half P&L from booking
    pnl = round(float(trade.pnl) + remaining_pnl, 2)

    trade.status = "CLOSED"
    trade.exit_price = exit_price
    trade.exit_reason = reason
    trade.pnl = pnl
    trade.apply_net_pnl()
    trade.closed_at = timezone.now()
    if quote_meta:
        _apply_quote_telemetry(trade, quote_meta)
    trade.save()

    try:
        profile = trade.user.autotrade_profile
        # record_trade_result owns the daily_pnl update (it adds pnl itself).
        # A second manual add here DOUBLE-COUNTED every close — on 2026-07-10
        # a real -28.4k day read as -56.7k and the daily loss limit halted
        # auto-trading half a day early.
        profile.record_trade_result(pnl)
        if trade.paper_trade:
            # Return original capital + P&L to virtual balance
            cost = float(trade.entry_price) * trade.quantity
            profile.virtual_balance = round(
                float(profile.virtual_balance) + cost + pnl, 2
            )
            profile.save(
                update_fields=[
                    "daily_pnl",
                    "virtual_balance",
                    "consecutive_losses",
                    "trades_today",
                    "trades_today_date",
                ]
            )
        else:
            profile.save(
                update_fields=[
                    "daily_pnl",
                    "consecutive_losses",
                    "trades_today",
                    "trades_today_date",
                ]
            )
    except Exception:
        pass

    logger.info(
        "Trade %d closed: %s exit=%.2f pnl=%.2f", trade.id, reason, exit_price, pnl
    )

    # Auto-journal: every closed trade writes its own diary entry (fail-soft)
    try:
        from .services.auto_journal import journal_trade_close

        journal_trade_close(trade)
    except Exception:
        pass

    # Phase 8: deterministic trade memory capture (fail-soft, idempotent —
    # the bridge never raises and dedupes via the source-linked trade ID)
    try:
        from .trade_memory_bridge import capture_autotrade

        capture_autotrade(trade)
    except Exception:
        pass


def _close_live_unpriced(trade, reason: str):
    """The broker proves the live position closed but not at what price (no
    tagged fills covering the remainder). Record the position state — CLOSED
    — and leave exit_price empty and the remainder's P&L unbooked rather than
    invent a price. The daily P&L / loss limit does not include it until the
    price is reconciled by hand."""
    if trade.paper_trade:
        raise ValueError(f"trade {trade.id}: paper close needs a price")
    trade.status = "CLOSED"
    trade.exit_price = None
    trade.exit_reason = reason
    trade.closed_at = timezone.now()
    trade.notes = (trade.notes or "") + (
        " | EXIT PRICE UNRESOLVED: broker shows the position closed; the remaining "
        "quantity's fill price/P&L is not booked (not in daily P&L) — reconcile from the broker"
    )
    trade.save(update_fields=["status", "exit_price", "exit_reason", "closed_at", "notes"])
    logger.critical(
        "Trade %d closed (%s) with exit price UNRESOLVED — P&L for the remainder not booked; "
        "daily loss limit excludes it until reconciled", trade.id, reason,
    )


def _dec_or_0(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _apply_quote_telemetry(trade, meta: dict):
    """Persist the accepted trigger-quote snapshot as pure observation.

    These fields only document WHICH price/provenance caused the close —
    they never influence the exit decision, the exit price, P&L, or the
    close timestamp. Only present/valid values are written; anything the
    underlying feed did not carry stays NULL (never invented)."""
    ltp = meta.get("ltp")
    if ltp is not None:
        trade.exit_trigger_ltp = _dec_or_0(ltp)
    bid = meta.get("bid")
    if bid is not None and float(bid) > 0:
        trade.exit_trigger_bid = _dec_or_0(bid)
    ask = meta.get("ask")
    if ask is not None and float(ask) > 0:
        trade.exit_trigger_ask = _dec_or_0(ask)
    mid = meta.get("mid")
    if mid is not None and float(mid) > 0:
        trade.exit_trigger_mid = _dec_or_0(mid)
    if meta.get("source"):
        trade.exit_trigger_source = str(meta["source"])[:32]
    if meta.get("data_source"):
        trade.exit_trigger_data_source = str(meta["data_source"])[:32]
    if meta.get("instrument_key"):
        trade.exit_trigger_instrument_key = str(meta["instrument_key"])[:64]
    if meta.get("received_at"):
        trade.exit_trigger_received_at = str(meta["received_at"])[:64]
    if meta.get("age_s") is not None:
        trade.exit_trigger_age_s = float(meta["age_s"])
    if meta.get("provenance"):
        trade.exit_trigger_provenance = str(meta["provenance"])[:32]


def _ltp_for_trade(trade):
    ltp, _meta = _ltp_and_quote(trade)
    # Preserve the float-only public helper contract while letting read views
    # render provenance for this exact accepted quote without a second lookup.
    trade._last_quote_meta = _meta
    _record_position_pnl_diagnostic(trade, ltp, _meta)
    return ltp


def _stale_mark_for_trade(trade):
    """Last REAL mark this position already had, when no live quote exists.

    Returns ``(price, provenance)`` or ``(None, None)``.

    Used when a position must be squared off (EOD, manual) but the feed is
    gone. Booking ``0``/``entry`` P&L there silently deleted real losses from
    every stat — the old EOD path CANCELLED the row with ``pnl=0``, so a trade
    that bled out all session was reported as a flat ₹0 no-op. This reuses only
    marks the engine already observed for THIS trade, never an invented price,
    and the provenance is persisted so the ledger can flag it as stale.

    Preference order:
      1. ``exit_trigger_ltp``   — the last accepted quote that triggered logic
      2. ``max_adverse_ltp``    — worst price seen; conservative (never
                                 overstates profit, so a losing trade stays a
                                 losing trade)
    """
    ltp = trade.exit_trigger_ltp
    if ltp is not None and float(ltp) > 0:
        return float(ltp), "stale_trigger_quote"
    adverse = trade.max_adverse_ltp
    if adverse is not None and float(adverse) > 0:
        return float(adverse), "stale_worst_mark"
    return None, None


def _record_position_pnl_diagnostic(trade, ltp, meta):
    """Write a throttled audit mark for future open-position P&L diagnosis."""
    state = "accepted" if ltp is not None else str((meta or {}).get("reason") or "unavailable")
    cache_key = f"autotrade:pnl_quote_diag:{trade.pk}:{state[:40]}"
    try:
        from django.core.cache import cache

        should_log = cache.add(cache_key, True, timeout=300)
    except Exception:
        # Preserve useful diagnostics when Redis/cache is unavailable without
        # flooding logs from the five-second browser refresh loop.
        now = timezone.now().timestamp()
        recent = getattr(_record_position_pnl_diagnostic, "_recent", {})
        last = recent.get(cache_key, 0)
        should_log = now - last >= 300
        if should_log:
            if len(recent) > 1000:
                recent.clear()
            recent[cache_key] = now
            _record_position_pnl_diagnostic._recent = recent
    if not should_log:
        return

    entry = float(trade.entry_price or 0)
    quantity = int(trade.remaining_open_qty())
    if ltp is not None:
        ltp = float(ltp)
        pnl = round((ltp - entry) * quantity, 2)
        logger.info(
            "position_pnl_mark state=accepted trade_id=%s index=%s strike=%s "
            "option=%s expiry=%s instrument=%s quantity=%s entry=%.2f ltp=%.2f "
            "unrealized_pnl=%.2f source=%s provenance=%s quote_age_s=%s",
            trade.pk, trade.index, trade.strike, trade.option_type, trade.expiry,
            trade.instrument_token or "-", quantity, entry, ltp, pnl,
            (meta or {}).get("source") or "unknown",
            (meta or {}).get("provenance") or "unknown",
            (meta or {}).get("age_s"),
        )
        return

    logger.warning(
        "position_pnl_mark state=unavailable trade_id=%s index=%s strike=%s "
        "option=%s expiry=%s instrument=%s quantity=%s entry=%.2f reason=%s "
        "source=%s quote_age_s=%s",
        trade.pk, trade.index, trade.strike, trade.option_type, trade.expiry,
        trade.instrument_token or "-", quantity, entry, state,
        (meta or {}).get("source") or "unknown", (meta or {}).get("age_s"),
    )


def _ltp_and_quote(trade):
    """Mirror of _ltp_for_trade that also returns the provenance of the
    ACCEPTED price. The returned meta only ever describes the exact value
    that _check_trade uses for decisions — a single read, never an extra
    request/broker call. Stale or synthetic values never appear here, so
    trigger telemetry is only ever persisted as REAL_LIVE or FRESH_CACHE."""
    if trade.paper_trade:
        return _quote_from_paper_cache(
            trade.index, trade.strike, trade.option_type,
            instrument_key=trade.instrument_token or None,
        )

    try:
        profile = trade.user.autotrade_profile
        from .services.broker_adapter import get_broker_adapter

        adapter = get_broker_adapter(profile)
        ltp = adapter.get_ltp(trade.instrument_token)
        if ltp:
            import math

            ltp = float(ltp)
            if math.isfinite(ltp) and ltp > 0:
                meta = {
                    "source": "broker",
                    "data_source": "broker",
                    "instrument_key": str(trade.instrument_token or ""),
                    "ltp": ltp,
                    "bid": None,
                    "ask": None,
                    "mid": None,
                    "received_at": "",
                    "age_s": None,
                    "provenance": "REAL_LIVE",
                }
                return ltp, meta
    except Exception as exc:
        logger.debug("Broker LTP failed for trade %d: %s", trade.id, exc)

    return _quote_from_paper_cache(
            trade.index, trade.strike, trade.option_type,
            instrument_key=trade.instrument_token or None,
        )


def _entry_quote(index: str, strike: int, option_type: str, *, instrument_key=None):
    """Quote a PAPER ENTRY may fill at — REAL_LIVE only, the same bar live
    orders use (api_views: "Live quote unavailable or stale" → no trade).

    The data_cache tier (FRESH_CACHE) stays valid for display and exits, but
    not for entries: on 2026-10-14 09:45 the live gate rejected NSE_FO|47149
    and the cache row carried ₹244.5 while the contract traded ~₹120, so trade
    #213 booked a −51% "loss" (−₹8,117) the market never printed. A paper
    result is only evidence if it could have been filled live."""
    ltp, meta = _quote_from_paper_cache(index, strike, option_type, instrument_key=instrument_key)
    if ltp and (meta or {}).get("provenance") != "REAL_LIVE":
        return None, {**(meta or {}), "reason": "entry_requires_live_quote:" + str((meta or {}).get("provenance") or "unknown")}
    return ltp, meta


def _ltp_from_cache(index: str, strike: int, option_type: str):
    """Backward-compatible float-only view into _quote_from_paper_cache."""
    ltp, _meta = _quote_from_paper_cache(index, strike, option_type)
    return ltp


def _quote_from_paper_cache(index: str, strike: int, option_type: str, *, instrument_key=None):
    """Return (ltp, meta) from the genuine cache tiers used by _ltp_from_cache.

    Returns (None, reason metadata) when no genuine quote is available —
    positions stay stale, nothing is fabricated. Exact tier-1 provenance (quote gate /
    realtime Redis liveprice tick) is REAL_LIVE; the in-memory data_cache
    fallback is FRESH_CACHE (genuinely-sourced, fresh rows only).

    Contract identity: the tier-1 exact-tick path is used unconditionally
    (as it always was) so the generic strike-based read keeps working, but
    ``identity_verified`` is only True when the accepted immutable identity
    (trade.instrument_token) was provided AND matched. Without a stored
    identity we still resolve the nearest expiry for display/analytics reads
    but never claim exact-contract continuity — consumers of the accepted
    trade quote must use _ltp_and_quote(), which passes the stored identity.
    """
    expected_key = instrument_key or None
    meta = {"reason": "quote_unavailable"}
    # Exact instrument tick is the preferred genuine quote for live P&L —
    # and the precise source for generic strike-based reads. A fresh
    # get_instrument_key() lookup is never used to *claim* the accepted
    # contract: the trade-aware exit path (_ltp_and_quote) passes the stored
    # identity, while this branch only serves display/analytics reads.
    try:
        from .services.instrument_lookup import get_instrument_key
        from .services.quote_gate import get_live_quote

        if expected_key:
            resolved_key = expected_key
        else:
            resolved_key, _ = get_instrument_key(index, int(strike), option_type)
        if resolved_key:
            quote = get_live_quote(resolved_key, index)
            if quote.allowed:
                meta.update(
                    {
                        "source": quote.source,
                        "data_source": quote.source,  # gate enforces ==
                        "instrument_key": resolved_key,
                        "ltp": quote.ltp,
                        "bid": None,
                        "ask": None,
                        "mid": None,
                        "received_at": quote.received_at or "",
                        "age_s": quote.age_s,
                        "provenance": "REAL_LIVE",
                        "identity_verified": bool(expected_key),
                    }
                )
                return quote.ltp, meta
            meta = {
                "reason": "live_quote_rejected:" + str(quote.reason or "unknown"),
                "source": quote.source or "",
                "age_s": quote.age_s,
                "instrument_key": resolved_key,
            }
        else:
            meta = {"reason": "instrument_key_unresolved"}
    except Exception:
        meta = {"reason": "live_quote_lookup_error"}

    # Try in-memory data_cache first (populated by Upstox WS feed)
    # chain is a dict: {strike_int: {"ce": ltp, "pe": ltp, ...}}
    try:
        from optionchain.data_cache import get as dc_get, get_age as dc_age

        cached = dc_get(index)
        # Freshness guard: a cache the WS hasn't refreshed in 3+ minutes is
        # yesterday's tape wearing today's clothes. On 2026-07-09 a stale
        # evening LTP (₹705.05) crossed a trade's T1 at 9:16 AM and booked a
        # phantom TARGET exit the market never printed. Stale → next tier.
        try:
            _age = dc_age(index)
        except Exception:
            _age = float("inf")
        # Genuine-quote guard: the cache feed tags its provider. A "synthetic"
        # chain is Black-Scholes math (optionchain.services._build_synthetic_
        # chain), NOT a tradeable quote. Same failure class as the stale tape
        # above: a number that never traded driving P&L and exits. Only
        # accept genuinely-sourced, fresh rows here.
        if not cached:
            meta.setdefault("reason", "data_cache_missing")
        elif (_age or 0) > 180:
            meta = {"reason": "data_cache_stale", "source": cached.get("source"), "age_s": _age}
        elif cached.get("source") == "synthetic":
            meta = {"reason": "synthetic_quote_rejected", "source": "synthetic", "age_s": _age}
        if cached and (_age or 0) <= 180 and cached.get("source") in {"upstox", "angelone"}:
            chain = cached.get("chain") or {}
            if isinstance(chain, dict):
                row = chain.get(int(strike)) or chain.get(str(int(strike))) or {}
                row_key = row.get("call_instrument_key" if option_type.upper() == "CE" else "put_instrument_key")
                # When an immutable identity was provided it must match the
                # cache row exactly, else same-contract equality is unproven.
                identity_verified = bool(expected_key and row_key == expected_key)
                if expected_key and row_key != expected_key:
                    return None, {
                        "reason": "contract_identity_mismatch",
                        "source": cached.get("source"),
                        "age_s": _age,
                        "instrument_key": str(row_key or ""),
                    }
                key = "ce" if option_type.upper() == "CE" else "pe"
                ltp = row.get(key)
                if ltp:
                    _src = str(cached.get("source") or "").lower()
                    _dsrc = str(cached.get("data_source") or _src or "").lower()
                    bid = row.get("call_bid" if key == "ce" else "put_bid")
                    ask = row.get("call_ask" if key == "ce" else "put_ask")
                    _bid = float(bid) if bid not in (None, "") else None
                    _ask = float(ask) if ask not in (None, "") else None
                    if _bid is not None and _bid <= 0:
                        _bid = None
                    if _ask is not None and _ask <= 0:
                        _ask = None
                    _mid = (
                        round((_bid + _ask) / 2, 2)
                        if _bid is not None and _ask is not None
                        else None
                    )
                    meta.update(
                        {
                            "source": _src,
                            "data_source": _dsrc,
                            "instrument_key": str(row_key or ""),
                            "expiry": row.get("expiry") or cached.get("expiry"),
                            "ltp": float(ltp),
                            "bid": _bid,
                            "ask": _ask,
                            "mid": _mid,
                            "received_at": str(cached.get("observed_at") or ""),
                            "age_s": float(_age or 0),
                            "provenance": "FRESH_CACHE",
                            "identity_verified": identity_verified,
                        }
                    )
                    return float(ltp), meta
                meta = {
                    "reason": "contract_quote_missing",
                    "source": cached.get("source"),
                    "age_s": _age,
                    "instrument_key": str(row_key or ""),
                }
    except Exception:
        meta = {"reason": "data_cache_lookup_error"}

    # Legacy oc:* data has no reliable provenance and is never executable.
    # NO further fallback tiers. The generators this code used to reach
    # (optionchain.services.fetch_option_chain → synthetic chain, and direct
    # Black-Scholes pricing) can only produce THEORETICAL premiums — numbers
    # that never traded. Using one as a position LTP risks both a wrong P&L
    # display and a phantom SL/T1 exit (2026-07-09 stale-tape T1 fire was
    # precisely this failure class). If no genuine quote is available the
    # position must be marked stale, never fabricated:
    #   - _check_trade() already bails on a None LTP (60s monitor loop skips)
    #   - api_live_positions / position_publisher emit is_stale + ltp=None
    return None, meta


# ── EOD close all open paper trades ──────────────────────────────────────────


@shared_task(name="autotrade.refresh_vault_live_stats", bind=True, max_retries=0)
def refresh_vault_live_stats(self):
    """
    Daily 4:10 PM: recompute Algo Vault performance from REAL closed live
    trades only. The vault's seeded marketing numbers were purged on
    2026-07-03 (fabricated multi-year returns); the cards now show stats
    only when this task writes them, and it writes only:
      - win_rate / profit_factor / max_drawdown: from closed LIVE AutoTrades
        of the algo's deployments, published at >= MIN_TRADES samples
      - deployed_users: real distinct active deployers (always updated)
    Multi-year return fields stay 0 until the platform genuinely has that
    history — the templates render them only when non-zero.
    """
    MIN_TRADES = 10
    from .models import AutoTrade, PreBuiltAlgo, StrategyDeployment

    updated = published = 0
    for algo in PreBuiltAlgo.objects.all():
        try:
            deps = list(
                StrategyDeployment.objects.filter(algo=algo).values_list("id", flat=True)
            )
            # Real deployer count (active states), regardless of trade volume
            real_users = (
                StrategyDeployment.objects.filter(
                    algo=algo, state__in=["WAITING", "RUNNING"]
                ).values("user").distinct().count()
            )
            # Unverified figures are cleared every run: the seed script once
            # wrote marketing numbers (60 % WR, +265 % 1y) that the cards then
            # labelled "(live)". Only the block below may set them again.
            fields = {
                "deployed_users": real_users,
                "win_rate": 0, "profit_factor": 0, "max_drawdown": 0,
                "return_6m": 0, "return_1y": 0, "return_2y": 0, "return_3y": 0, "dm_return": 0,
                "is_highest_win_rate": False, "is_most_profitable": False, "is_most_deployed": False,
            }

            closed = list(
                AutoTrade.objects.filter(
                    deployment_id__in=deps, status="CLOSED", paper_trade=False
                ).order_by("closed_at")
            ) if deps else []

            if len(closed) >= MIN_TRADES:
                pnls = [float(t.pnl or 0) for t in closed]
                wins = [p for p in pnls if p > 0]
                losses = [p for p in pnls if p < 0]
                decided = len(wins) + len(losses)
                if decided:
                    fields["win_rate"] = round(len(wins) / decided * 100, 2)
                if losses and wins:
                    fields["profit_factor"] = round(sum(wins) / abs(sum(losses)), 2)
                # Max drawdown on the cumulative P&L curve, as % of peak
                cum = peak = 0.0
                max_dd = 0.0
                for p in pnls:
                    cum += p
                    peak = max(peak, cum)
                    if peak > 0:
                        max_dd = max(max_dd, (peak - cum) / peak * 100)
                fields["max_drawdown"] = round(max_dd, 2)
                published += 1

            PreBuiltAlgo.objects.filter(id=algo.id).update(**fields)
            updated += 1
        except Exception as exc:
            logger.debug("vault stats failed for %s: %s", algo.slug, exc)

    return f"updated {updated} listings, {published} with live stats"


@shared_task(name="autotrade.check_live_readiness", bind=True, max_retries=0)
def check_live_readiness(self):
    """
    8:50 AM: for every LIVE-enabled user, verify they can actually trade
    today (subscription, risk agreement, broker token — Upstox tokens died
    at midnight). Not-ready users are told exactly what to fix BEFORE the
    market opens instead of discovering a silently trade-less day.
    """
    from .models import AutoTradeProfile
    from .services.live_readiness import live_readiness, notify_not_ready

    checked = ready = 0
    blocked = []
    for profile in AutoTradeProfile.objects.filter(
        enabled=True, paper_mode=False
    ).select_related("user"):
        checked += 1
        ok, issues = live_readiness(profile.user, profile)
        if ok:
            ready += 1
        else:
            blocked.append(f"{profile.user.username}: {', '.join(i['code'] for i in issues)}")
            notify_not_ready(profile.user, issues, context="morning check")

    # Owner summary when anyone is blocked
    if blocked:
        try:
            import os

            owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
            if owner:
                from accounts.telegram_service import send

                send(
                    owner,
                    "🌅 <b>Live readiness (8:50)</b>\n"
                    f"{ready}/{checked} live users ready\n\nBlocked:\n"
                    + "\n".join("• " + b for b in blocked[:15]),
                )
        except Exception:
            pass

    return f"{ready}/{checked} live users ready, {len(blocked)} blocked"


def _nrml_trades_expiring_today():
    """
    IDs of OPEN NRML trades that must be squared off today after all:
    the option expires today (per the instrument cache), or the instrument
    can't be resolved and the trade is past a 4-day max hold. Carrying a
    long option into settlement means it either expires worthless or gets
    physically settled — never what a premium swing trade wants.
    """
    from .models import AutoTrade, UpstoxInstrumentCache
    import datetime as _dt

    today = timezone.localdate()
    ids = []
    for t in AutoTrade.objects.filter(status="OPEN", product_type="NRML"):
        expiry = None
        if t.instrument_token:
            row = UpstoxInstrumentCache.objects.filter(
                instrument_key=t.instrument_token
            ).only("expiry").first()
            expiry = row.expiry if row else None
        if expiry is not None:
            if expiry <= today:
                ids.append(t.id)
        elif (today - t.created_at.date()) >= _dt.timedelta(days=4):
            ids.append(t.id)
    return ids


def _eod_skip_user_ids():
    """
    Users whose positions eod_close_all must leave alone:
    - carry_forward=True (asked to hold past the session), or
    - eod_close_skip_date == today (cancelled today's 10-second close popup).

    Expiring NRML options are still force-closed regardless (see caller) —
    a long option cannot be carried into settlement.
    """
    from django.db.models import Q
    from .models import AutoTradeProfile

    return set(
        AutoTradeProfile.objects.filter(
            Q(carry_forward=True) | Q(eod_close_skip_date=timezone.localdate())
        ).values_list("user_id", flat=True)
    )


@shared_task(name="autotrade.eod_close_all", acks_late=True)
def eod_close_all():
    from .models import AutoTrade
    from django.db import models

    # NRML trades (Night Plan overnight swings) are excluded — carrying
    # overnight is their whole purpose. They exit via SL/target/manual only.
    # EXCEPTION: an NRML option must not be carried into settlement — on its
    # expiry day (or if the instrument is unknown, after a 4-day max hold)
    # it is force-closed with everything else.
    _nrml_expiring_ids = _nrml_trades_expiring_today()
    _skip_user_ids = _eod_skip_user_ids()

    def _eod_queryset(paper):
        # NRML carries overnight (except on its expiry day). Users who chose
        # carry-forward, or cancelled today's 10-second close popup, are left
        # alone — but an expiring NRML option is still closed no matter what,
        # because it cannot be carried into settlement.
        base = AutoTrade.objects.filter(status="OPEN", paper_trade=paper).filter(
            ~models.Q(product_type="NRML") | models.Q(id__in=_nrml_expiring_ids)
        )
        must_close = list(base.filter(id__in=_nrml_expiring_ids))
        optional = list(
            base.exclude(id__in=_nrml_expiring_ids).exclude(user_id__in=_skip_user_ids)
        )
        return must_close + optional

    open_trades = _eod_queryset(True)
    closed = 0
    for trade in open_trades:
        ltp = _ltp_for_trade(trade)
        if ltp:
            _close_trade(trade, float(ltp), "EOD")
            closed += 1
            continue
        # Feed is gone at 3:28 PM. The position is still gone (MIS auto-
        # squares at the broker), so book it at the last mark we really
        # observed rather than writing pnl=0 and erasing the loss.
        mark, mark_source = _stale_mark_for_trade(trade)
        if mark:
            trade.notes = (
                (trade.notes or "")
                + f" | EOD close at stale mark {mark:.2f} ({mark_source}) — no live quote"
            ).strip()
            _close_trade(
                trade,
                mark,
                "EOD",
                quote_meta={
                    "ltp": mark,
                    "source": mark_source,
                    "data_source": "stale_mark",
                    "provenance": "STALE_MARK",
                },
            )
            closed += 1
            logger.warning(
                "Trade %d [EOD]: no live quote — closed at stale mark %.2f (%s)",
                trade.id, mark, mark_source,
            )
        else:
            # No quote and no recorded mark: there is no defensible price.
            # Keep the row CANCELLED (nothing was ever priced) but shout, so
            # it is reconciled by hand instead of passing as a ₹0 close.
            trade.status = "CANCELLED"
            trade.notes = (
                (trade.notes or "")
                + " | EOD close — no LTP and no recorded mark; needs reconciliation"
            ).strip()
            trade.closed_at = timezone.now()
            trade.save()
            logger.critical(
                "Trade %d [EOD]: no quote and no recorded mark — CANCELLED at "
                "pnl=0. Open-position accounting for this trade is UNVERIFIED.",
                trade.id,
            )

    # Close live positions via each user's active broker (NRML carries
    # overnight, except on its expiry day — same rule as the paper loop).
    # Carry-forward users and today's popup-cancellers are skipped too.
    live_trades = _eod_queryset(False)
    live_closed = 0
    for trade in live_trades:
        try:
            profile = trade.user.autotrade_profile
            from .services.broker_adapter import get_broker_adapter
            from .services.upstox_orders import UpstoxOrderService
            from .services.order_fill_verifier import verify_fill

            adapter = get_broker_adapter(profile)
            # ── EOD live exit: an actual broker SELL, not a local bookkeeping flip.
            # The previous code cancelled the SL and then wrote status=CLOSED
            # WITHOUT ever sending an exit order, so the position stayed open at
            # the broker while the app reported the trade flat. It also fell back
            # to `entry_price` when no LTP was available, which booked a fake
            # 0% P&L on a position that was never actually closed.
            from .services.broker_adapter import UpstoxAdapter

            if not isinstance(adapter, UpstoxAdapter):
                # No SELL through another broker's account and never CLOSED on
                # an accepted one: this app can't read their books.
                raise RuntimeError(
                    f"broker {profile.broker}: EOD exit fills can't be confirmed here — manual broker action"
                )
            # Shared routine (prices from broker fills, no quote needed): broker-held
            # quantity, no second SELL after an unclear one, fill confirmed before
            # CLOSED; a record with nothing open only retires its resting orders.
            from .services.live_exit import CLOSED, exit_live_position

            res = exit_live_position(trade, adapter, kind="X")
            if res.state != CLOSED:
                raise RuntimeError(f"EOD live exit {res.state}: {res.detail}")
            _close_trade(trade, res.exit_price, "EOD")
            live_closed += 1
        except Exception as exc:
            logger.error("EOD close live trade %d: %s", trade.id, exc)
            # Use BROKER_FAILED status to indicate position may still be open at broker.
            # CANCELLED implies the position is closed, which may not be true.
            # closed_at is deliberately NOT set: the position may still be live,
            # and stamping a close time would hide that from the reconciler.
            try:
                trade.status = "BROKER_FAILED"
                trade.notes = (
                    (trade.notes or "") +
                    f" | EOD close FAILED at {timezone.now().strftime('%H:%M')}: {str(exc)[:200]}. "
                    "CHECK BROKER MANUALLY — position may still be OPEN."
                )
                trade.save(update_fields=["status", "notes"])
                logger.critical(
                    "EMERGENCY: trade %d EOD close failed — marked BROKER_FAILED. "
                    "Position may still be OPEN at broker. Manual action required for user %s.",
                    trade.id, trade.user.username,
                )
            except Exception:
                pass

    return f"EOD closed {closed} paper + {live_closed}/{len(live_trades)} live options"


# ── Push live position updates via WebSocket ─────────────────────────────────


@shared_task(name="autotrade.push_position_updates")
def push_position_updates():
    """Push current P&L for all users with open trades via WebSocket every 2s."""
    try:
        from .position_publisher import publish_all_positions

        publish_all_positions()
    except Exception as e:
        logger.warning("push_position_updates failed: %s", e)


# ── Daily instrument refresh ──────────────────────────────────────────────────


@shared_task(name="autotrade.refresh_instruments")
def refresh_instruments():
    from .services.instrument_lookup import refresh_instruments as _refresh

    count = _refresh()
    # Dhan scrip master (no auth, public CSV) — refreshed on the same schedule
    # so Dhan order security_id resolution always has a current contract set.
    try:
        from .services.dhan_instrument import refresh_dhan_master

        refresh_dhan_master(force=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Dhan master refresh failed in beat task: %s", exc)
    return f"Instrument cache refreshed: {count} records"


# ── Strategy deployment respect (PAUSED/STOPPED gate) ─────────────────────────
# fast_orders.py checks AutoTradeProfile.enabled — we also need to gate on
# StrategyDeployment.state so PAUSED/STOPPED strategies skip execution.
# This helper is called inside fast_orders.run_fast_execute per-user gate.


def deployment_allows_trade(user_id, index):
    """Return True if at least one RUNNING/WAITING deployment exists for this user+index."""
    try:
        from .models import StrategyDeployment

        return StrategyDeployment.objects.filter(
            user_id=user_id, index__iexact=index, state__in=["RUNNING", "WAITING"]
        ).exists()
    except Exception:
        return True  # if no deployments at all, let legacy behaviour decide


# ── Auto-resume PAUSED deployments when paused_until date passes ───────────────


@shared_task(name="autotrade.auto_resume_paused")
def auto_resume_paused():
    from .models import StrategyDeployment
    from django.utils import timezone

    today = timezone.now().date()
    resumed = 0
    for dep in StrategyDeployment.objects.filter(state="PAUSED"):
        if dep.paused_until and dep.paused_until <= today:
            dep.state = "WAITING"
            dep.paused_at = None
            dep.paused_until = None
            dep.save(update_fields=["state", "paused_at", "paused_until"])
            resumed += 1
    return f"Auto-resumed {resumed} deployments"


# ── Daily P&L snapshot for all users ──────────────────────────────────────────


@shared_task(name="autotrade.daily_pnl_snapshot")
def daily_pnl_snapshot():
    from django.contrib.auth.models import User
    from .analytics import compute_daily_snapshot
    from django.utils import timezone

    today = timezone.now().date()
    count = 0
    for user in User.objects.filter(auto_trades__isnull=False).distinct():
        for paper_mode in [True, False]:
            compute_daily_snapshot(user, date=today, paper_mode=paper_mode)
            count += 1
    return f"Daily P&L snapshots written for {count} user/mode combos"


# ── Refresh live margin for all connected LIVE profiles ───────────────────────


@shared_task(name="autotrade.refresh_live_margins")
def refresh_live_margins():
    from .models import AutoTradeProfile
    from django.utils import timezone

    updated = 0
    # Every connected Upstox account, not only enabled LIVE ones — a user who
    # connected but trades manually still needs a current balance on the page.
    from .services.broker_account import is_connected, refresh_funds

    for profile in AutoTradeProfile.objects.filter(broker="upstox").select_related("user"):
        if not is_connected(profile):
            continue
        try:
            if refresh_funds(profile, force=True)["ok"]:
                updated += 1
        except Exception as exc:
            logger.warning("Margin refresh failed for %s: %s", profile.user.username, exc)
    for profile in AutoTradeProfile.objects.filter(
        paper_mode=False, enabled=True
    ).exclude(broker="upstox").select_related("user"):
        try:
            from .services.broker_adapter import get_broker_adapter

            adapter = get_broker_adapter(profile)
            margins = adapter.get_margins()
            margin = margins.get("available")
            if margin:   # adapters return 0 on failure — never store that as a balance
                profile.margin_available = margin
                profile.margin_refreshed_at = timezone.now()
                profile.save(update_fields=["margin_available", "margin_refreshed_at"])
                updated += 1
        except Exception as exc:
            logger.warning(
                "Margin refresh failed for %s: %s", profile.user.username, exc
            )
    return f"Margin refreshed for {updated} live profiles"


@shared_task(name="autotrade.retrain_ml_weights")
def retrain_ml_weights():
    """
    Phase 5: Retrain ML feature weights from the last 90 days of resolved signals.

    Runs every Sunday at 7 AM. For each index, calls learn_from_signals() which:
      - Scans resolved TradeSignal rows (WIN/LOSS/EXPIRED)
      - Buckets signals by VIX, PCR, regime, grade, time-of-day, direction
      - Computes win rate per bucket
      - Updates/creates MLFeatureWeight rows
      - Confidence deltas range -10 to +5 based on win rate vs 50% baseline

    No external ML library — pure DB aggregation. Auditable and SEBI-explainable.
    """
    try:
        from marketdata.services.ml_signal_enhancer import learn_from_signals

        results = []
        for index in ("NIFTY", "BANKNIFTY", "SENSEX"):
            result = learn_from_signals(index, lookback_days=90)
            results.append(result)
            logger.info("[ML RETRAIN] %s: %s", index, result)

        total_weights = sum(r.get("weights_updated", 0) for r in results)
        logger.info("[ML RETRAIN] Complete. Total feature weights updated: %d", total_weights)
        return f"retrain_ml_weights: {total_weights} weights updated across 3 indices"

    except Exception as exc:
        logger.error("[ML RETRAIN] retrain_ml_weights failed: %s", exc, exc_info=True)
        return f"retrain_ml_weights failed: {exc}"


@shared_task(name="autotrade.refresh_risk_snapshot")
def refresh_risk_snapshot():
    """
    Phase 6: Refresh PortfolioRiskSnapshot for all users with open positions.
    Runs every 30 min during market hours + at EOD (4:00 PM).
    Creates one snapshot row per user per run.
    """
    try:
        from autotrade.models import AutoTrade, PortfolioRiskSnapshot
        from autotrade.services.risk_engine import get_risk_summary
        from django.contrib.auth.models import User

        # Users with open option positions (futures trading removed 20 Oct 2026)
        user_ids = (
            AutoTrade.objects.filter(status="OPEN")
            .values_list("user_id", flat=True)
            .distinct()
        )
        users = User.objects.filter(id__in=user_ids)

        count = 0
        for user in users:
            try:
                summary = get_risk_summary(user)
                PortfolioRiskSnapshot.objects.create(
                    user=user,
                    net_delta=summary.get("net_delta", 0),
                    net_theta=summary.get("net_theta", 0),
                    net_vega=summary.get("net_vega", 0),
                    net_gamma=summary.get("net_gamma", 0),
                    var_99=summary.get("var_99", 0),
                    var_95=summary.get("var_95", 0),
                    stress_nifty_down_3pct=summary.get("stress_nifty_down_3pct", 0),
                    stress_nifty_down_2pct=summary.get("stress_nifty_down_2pct", 0),
                    stress_nifty_down_1pct=summary.get("stress_nifty_down_1pct", 0),
                    stress_nifty_up_1pct=summary.get("stress_nifty_up_1pct", 0),
                    stress_nifty_up_2pct=summary.get("stress_nifty_up_2pct", 0),
                    stress_nifty_up_3pct=summary.get("stress_nifty_up_3pct", 0),
                    stress_vix_spike=summary.get("stress_vix_spike", 0),
                    open_positions=summary.get("open_positions", 0),
                    total_margin_used=summary.get("total_margin_used", 0),
                    total_unrealized_pnl=summary.get("total_unrealized_pnl", 0),
                )
                count += 1
            except Exception as _user_exc:
                logger.warning("[RISK SNAP] Failed for user %s: %s", user.username, _user_exc)

        logger.info("[RISK SNAP] refresh_risk_snapshot: %d users snapshotted", count)
        return f"refresh_risk_snapshot: {count} users"
    except Exception as exc:
        logger.error("[RISK SNAP] refresh_risk_snapshot failed: %s", exc)
        return f"refresh_risk_snapshot failed: {exc}"


@shared_task(name="autotrade.run_scalp_scan")
def run_scalp_scan():
    """
    Phase 7: Scan all active instruments via scalp_scanner.
    Writes ScanResult rows. Runs every 5 min during market hours (9:15–15:30).
    """
    try:
        from autotrade.services.scalp_scanner import run_scan
        results = run_scan()
        buy_signals = sum(1 for r in results if r.get("direction") in ("LONG", "SHORT"))
        logger.info("[SCANNER] run_scalp_scan: %d instruments, %d actionable", len(results), buy_signals)
        return f"run_scalp_scan: {len(results)} instruments, {buy_signals} signals"
    except Exception as exc:
        logger.error("[SCANNER] run_scalp_scan failed: %s", exc)
        return f"run_scalp_scan failed: {exc}"


@shared_task(name="autotrade.check_smart_alerts")
def check_smart_alerts():
    """
    Phase 7: Evaluate all active SmartAlert rows for all users.
    Delivers via Telegram/email/webhook when conditions are met.
    Runs every 2 min during market hours (9:15–15:30).
    """
    try:
        from autotrade.services.smart_alert_engine import check_all_active
        n = check_all_active()
        if n:
            logger.info("[SMART ALERTS] %d alert(s) fired", n)
        return f"check_smart_alerts: {n} fired"
    except Exception as exc:
        logger.error("[SMART ALERTS] check_smart_alerts failed: %s", exc)
        return f"check_smart_alerts failed: {exc}"


@shared_task(name="autotrade.reset_api_key_quotas")
def reset_api_key_quotas():
    """
    Phase 7: Reset daily request counters for all API keys at midnight.
    """
    try:
        from publicapi.models import APIKey
        from django.utils import timezone
        today = timezone.now().date()
        stale = APIKey.objects.exclude(last_reset_date=today)
        count = stale.count()
        stale.update(requests_today=0, last_reset_date=today)
        logger.info("[API KEYS] reset_api_key_quotas: %d keys reset", count)
        return f"reset_api_key_quotas: {count} keys"
    except Exception as exc:
        logger.error("[API KEYS] reset_api_key_quotas failed: %s", exc)
        return f"reset_api_key_quotas failed: {exc}"


# ── Per-user order alerts (Trader Profile → Notifications) ───────────────────
@shared_task(name="autotrade.notify_trade_event", max_retries=0, ignore_result=True)
def notify_trade_event(trade_id: int, event: str):
    """Telegram the trade's owner when their AutoTrade opens or closes.
    Honours UserProfile.notify_telegram / notify_order_alerts; sent once per
    (trade, event) even if the row is saved repeatedly."""
    from django.core.cache import cache

    from accounts.telegram_service import notify_user

    from .models import AutoTrade

    if not cache.add(f"trade_notified:{trade_id}:{event}", 1, 60 * 60 * 24 * 3):
        return "duplicate"
    t = AutoTrade.objects.select_related("user").filter(pk=trade_id).first()
    if not t:
        return "missing"
    from accounts.telegram_format import fmt_trade_event

    msg = fmt_trade_event(t, event)
    return "sent" if notify_user(t.user, msg, kind="order") else "skipped"


@shared_task(name="autotrade.end_paper_algo_test")
def end_paper_algo_test():
    """Stop the one-month paper test of every pre-built algo (settings.PAPER_ALGO_TEST).

    Runs daily after the close; a no-op until the end date. Only touches PAPER
    deployments of pre-built algos made on/after the test start — the bots stay
    listed (STOPPED) with their trades and P&L for review.
    """
    import datetime as _d

    from django.conf import settings as _s

    from .models import StrategyDeployment

    cfg = getattr(_s, "PAPER_ALGO_TEST", None)
    if not cfg:
        return "no paper algo test configured"
    today = timezone.localdate()
    end = _d.date.fromisoformat(cfg["end"])
    if today < end:
        return f"paper algo test running until {end}"
    n = StrategyDeployment.objects.filter(
        user__username=cfg["user"],
        paper_mode=True,
        algo__isnull=False,
        deployed_at__date__gte=_d.date.fromisoformat(cfg["start"]),
        state__in=["WAITING", "RUNNING", "PAUSED"],
    ).update(state="STOPPED", stopped_at=timezone.now())
    logger.warning("[PAPER ALGO TEST] ended %s — stopped %d deployments", end, n)
    return f"stopped {n} paper test deployments"


# Read-only Telegram warnings for Upstox positions (no stop / drawdown / day loss).
from autotrade.services.position_guardian import position_guardian  # noqa: E402,F401
