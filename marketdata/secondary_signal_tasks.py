"""
marketdata/secondary_signal_tasks.py

Scheduled persistence for the six secondary signal engines: SCALP,
VOLPROFILE, SMARTMONEY, NIGHTPLAN, HARMONICS, OCCHAIN.

Why: these engines were computed AND saved only inside the war-room page
view (unified_daily_setup). On any 5-minute window nobody had the page open,
their signals were never persisted — no war-room signal log entry, no
outcome resolution, no win-rate stats, and nothing for auto-paper-execute to
pick up. Only TREND ran purely on Celery. A fully-automatic platform can't
have signal persistence that depends on page traffic (same class of bug as
the sniper-levels page dependency, fixed the same day).

Design:
- Uses the SAME cache keys as unified_daily_setup and get_live_signal_cards,
  so whichever of page/task computes first, the other gets a free cache hit
  (this also pre-warms the war-room page).
- Uses the same dedup windows as the view (SCALP/VP/SM 30 min, NP/HM 6 h),
  keyed on (index, direction, strategy_source) — the view's own dedup checks
  make double-saving impossible regardless of which side runs first.
- Same AI quality gate (advisory, fail-open) before every save.
- Fail-soft everywhere: one engine or index failing never stops the rest.
"""

from __future__ import annotations

import datetime
import logging

import pytz
from celery import shared_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

_IST = pytz.timezone("Asia/Kolkata")
_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")


def _market_save_ok(now_ist) -> bool:
    """Same window the view uses: weekdays 9:30 – 15:15 IST."""
    mins = now_ist.hour * 60 + now_ist.minute
    return now_ist.weekday() < 5 and 570 <= mins <= 915


def _dte_from_cache(dc) -> int:
    try:
        exp = dc.get("expiry")
        if exp:
            for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
                try:
                    d = datetime.datetime.strptime(str(exp), fmt).date()
                    return max((d - datetime.date.today()).days, 0)
                except ValueError:
                    continue
    except Exception:
        pass
    return 5


def _dup_exists(index, side, strategy_source, now_ist, window):
    from accounts.models import TradeSignal

    return TradeSignal.objects.filter(
        index=index,
        direction=side,
        strategy_source=strategy_source,
        generated_at__gte=(now_ist - window).astimezone(pytz.utc),
    ).exists()


def _engine_cold_today(index, side, strategy_source, now_ist, max_fails=3):
    """
    Daily circuit breaker: True when this engine's last `max_fails` resolved
    signals TODAY for the same index+direction all failed to reach T1
    (LOSS or EXPIRED). Firing the same idea a 4th…13th time into the same
    tape just stacks losses (2026-07-09: 13 identical CE scalps, 0 wins).
    A direction flip or the next trading day resets the breaker.
    """
    from accounts.models import TradeSignal

    day_start = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    outcomes = list(
        TradeSignal.objects.filter(
            index=index,
            direction=side,
            strategy_source=strategy_source,
            generated_at__gte=day_start.astimezone(pytz.utc),
        )
        .exclude(outcome="PENDING")
        .order_by("-generated_at")
        .values_list("outcome", flat=True)[:max_fails]
    )
    is_cold = len(outcomes) >= max_fails and all(
        o in ("LOSS", "EXPIRED") for o in outcomes
    )
    if is_cold:
        logger.info(
            "[SECONDARY] circuit breaker: %s %s %s — last %d signals today all "
            "failed, no more persists for this combo today",
            strategy_source, index, side, max_fails,
        )
    return is_cold


def _identity_from_cache(index, dc, strike, side):
    """Extract immutable contract identity from a data_cache payload.

    Returns (expiry_date, instrument_key, exchange_segment, lot_size).
    All values may be None/empty when the cache lacks identity data —
    this is explicit unknown, NOT a fabricated identity.
    """
    from datetime import datetime as _dt
    from marketdata.models import get_index_config

    expiry_date = None
    instrument_key = ""
    exchange_segment = ""
    lot_size = None
    try:
        _exp_str = (dc or {}).get("expiry") or ""
        if _exp_str:
            for _fmt in ("%d-%b-%Y", "%Y-%m-%d"):
                try:
                    expiry_date = _dt.strptime(_exp_str, _fmt).date()
                    break
                except ValueError:
                    continue
        _crow = ((dc or {}).get("chain") or {}).get(int(strike)) or {}
        instrument_key = (
            _crow.get("call_instrument_key") if side == "CE"
            else _crow.get("put_instrument_key")
        ) or ""
        if instrument_key and "|" in instrument_key:
            exchange_segment = instrument_key.split("|")[0]
        lot_size = get_index_config(index).get("lot_size")
    except Exception:
        pass
    return expiry_date, instrument_key, exchange_segment, lot_size


def _tape_alignment_ok(index, side):
    """
    Block signals that fight the multi-timeframe tape: no CE when BOTH the 5m
    and 15m EMA stacks are bearish, no PE when both are bullish. MIXED tape
    passes (the engine's own logic decides). This is the central guard that
    stopped the 76-CE-vs-7-PE flood while NIFTY fell 2.2% (Jul 6-9): every
    engine's blind spot is covered in one place. Result is cached 3 min —
    _trend_from_mtf costs two yfinance downloads.
    """
    try:
        ck = f"mtf_tape:{index}"
        bias = cache.get(ck)
        if bias is None:
            from marketdata.scalp_engine import _trend_from_mtf

            bias, _count = _trend_from_mtf(index)
            cache.set(ck, bias, 180)
        if side == "CE" and bias == "BEARISH":
            logger.info("[SECONDARY] tape guard: %s CE blocked — 5m+15m EMA bearish", index)
            return False
        if side == "PE" and bias == "BULLISH":
            logger.info("[SECONDARY] tape guard: %s PE blocked — 5m+15m EMA bullish", index)
            return False
    except Exception as exc:
        # Owner decision: required market-data gate -> missing data FAILS.
        logger.warning("[SECONDARY] tape guard failed CLOSED for %s: %s", index, exc)
        return False
    return True


# Intraday directional engines must wait for a LIVE 5m impulse to confirm the
# side they are about to persist. Without this, engines kept buying CE the very
# moment the 5m impulse died at the top (2026-09-22 10:15 SMARTMONEY CE fired on
# 5m momentum of −0.009%) and buying PE as price bounced (14:30 top-chase). The
# EMA guard cannot see this — a fresh top keeps the 15m EMA stack bullish, so
# "both 5m+15m bearish" is false exactly when the reversal starts.
_MOMENTUM_TIDE_MIN = 0.05  # min 15-min % impulse required for CE / PE respectively


_REVERSAL_OFF_EXTREME_PCT = 0.30   # counter-trend side blocked this far off the day's extreme
_CONFLICT_WINDOW_MIN = 10          # no opposite-side signal on the same index within this window


def _counter_trend_reversal_blocked(index, side):
    """2026-09-30 SENSEX: spot 2.4% below daily EMA20, top at 73,062 (12:45),
    then CE signals kept firing at 14:00/14:15 while price fell 0.3-0.45% off
    the high — all stopped out. Counter-trend (CE below EMA20 / PE above EMA20)
    is allowed only while the intraday move still supports it; once price is
    >=0.3% off the day's extreme against the side, the reversal is underway.
    With-trend signals are never touched. Missing data -> not blocked here
    (the other layers still apply)."""
    try:
        from django.utils import timezone as _tzl

        from marketdata.models import MarketRecord
        from marketdata.night_engine import _compute_technicals, get_daily_candles
        from optionchain.data_cache import get as _dc_get

        tech = get_daily_candles(index)
        ema20 = _compute_technicals(tech).get("ema20") if tech else None
        spot = float((_dc_get(index) or {}).get("spot") or 0)
        if not ema20 or not spot:
            return False
        ema20 = float(ema20)
        counter = (side == "CE" and spot < ema20 * 0.998) or (
            side == "PE" and spot > ema20 * 1.002
        )
        if not counter:
            return False
        bars = MarketRecord.objects.filter(
            index=index, interval="5m", date=_tzl.localdate()
        ).values_list("high", "low")
        highs = [float(h) for h, _ in bars if h] + [spot]
        lows = [float(lo) for _, lo in bars if lo] + [spot]
        if side == "CE":
            off = (max(highs) - spot) / max(highs) * 100
        else:
            off = (spot - min(lows)) / min(lows) * 100
        if off >= _REVERSAL_OFF_EXTREME_PCT:
            logger.info(
                "[SECONDARY] reversal guard: %s %s blocked — counter-trend "
                "(spot %.0f vs EMA20 %.0f) and %.2f%% off the day's %s",
                index, side, spot, ema20, off, "high" if side == "CE" else "low",
            )
            return True
    except Exception as exc:
        logger.debug("[SECONDARY] reversal guard skipped for %s: %s", index, exc)
    return False


_CHASE_EXTREME_FRAC = 0.20   # top/bottom fifth of the day's range counts as "at the extreme"


def _counter_trend_chase_blocked(index, side):
    """Counter-trend side bought INTO the day's extreme.

    Complements _counter_trend_reversal_blocked (counter-trend once price is
    >=0.3% OFF the extreme). Loss audit 2026-10-02 over 157 resolved signals
    (real 1-min candles): a CE bought in the top 20% of the day's range while
    the index sits below its daily EMA20 (or PE in the bottom 20% while above
    it) went 2W / 13L / 21 expired, sum P&L -169%; the same chase WITH the
    daily trend went 64% WR. Typical case: 2026-10-01 10:35 BANKNIFTY +0.9%
    from the open at the day high, four CE signals, three stopped out as the
    index faded to -0.24%. With-trend signals are never touched. Missing data
    -> not blocked here (the other layers still apply)."""
    try:
        from marketdata.night_engine import _compute_technicals, get_daily_candles
        from optionchain.data_cache import get as _dc_get

        ema20 = _compute_technicals(get_daily_candles(index)).get("ema20")
        live = _dc_get(index) or {}
        spot = float(live.get("spot") or 0)
        hi = float(live.get("day_high") or 0)
        lo = float(live.get("day_low") or 0)
        if not ema20 or not spot or not hi or not lo or hi <= lo:
            return False
        ema20 = float(ema20)
        counter = (side == "CE" and spot < ema20 * 0.998) or (
            side == "PE" and spot > ema20 * 1.002
        )
        if not counter:
            return False
        pos = (spot - lo) / (hi - lo)
        at_extreme = pos >= 1 - _CHASE_EXTREME_FRAC if side == "CE" else pos <= _CHASE_EXTREME_FRAC
        if at_extreme:
            logger.info(
                "[SECONDARY] chase guard: %s %s blocked — counter-trend (spot %.0f vs "
                "EMA20 %.0f) and at %.0f%% of the day range",
                index, side, spot, ema20, pos * 100,
            )
            return True
    except Exception as exc:
        logger.debug("[SECONDARY] chase guard skipped for %s: %s", index, exc)
    return False


def _opposite_side_recent(index, side):
    """Never issue CE and PE on the same index within minutes of each other
    (2026-09-30 14:00:08 SCALP PE and 14:00:09 NIGHTPLAN CE, same strike)."""
    try:
        import datetime as _dt

        from accounts.models import TradeSignal
        from django.utils import timezone as _tz

        opp = "PE" if side == "CE" else "CE"
        if TradeSignal.objects.filter(
            index=index,
            direction=opp,
            generated_at__gte=_tz.now() - _dt.timedelta(minutes=_CONFLICT_WINDOW_MIN),
        ).exists():
            logger.info(
                "[SECONDARY] conflict guard: %s %s blocked — %s signal in last %d min",
                index, side, opp, _CONFLICT_WINDOW_MIN,
            )
            return True
    except Exception as exc:
        logger.debug("[SECONDARY] conflict guard skipped for %s: %s", index, exc)
    return False


def gate_allows_signal(index, side, strategy_source):
    """Central entry gate for EVERY secondary-engine save path.

    Layer 1 — EMA tape alignment (all engines).
    Layer 2 — 5m momentum tide: SCALP / VOLPROFILE / SMARTMONEY additionally need
      the live 5m impulse matching the side (CE rising, PE falling). NIGHTPLAN and
      HARMONICS are multi-bar / overnight theses so they are exempt from the
      current-candle tide.
    Fails CLOSED on any data/exception (owner decision): a signal we don't fire
    is free; one fired on missing data is not. Secondary rows are evidence only.
    """
    if not _tape_alignment_ok(index, side):
        return False
    # Layer 0 — all engines (NIGHTPLAN/HARMONICS included).
    if _counter_trend_reversal_blocked(index, side):
        return False
    if _opposite_side_recent(index, side):
        return False
    if strategy_source in ("NIGHTPLAN", "HARMONICS"):
        return True
    # Intraday engines only — the loss audit behind it covered SCALP /
    # VOLPROFILE / SMARTMONEY / OCCHAIN; overnight theses were not in it.
    if _counter_trend_chase_blocked(index, side):
        return False
    try:
        from marketdata.scalp_engine import _short_term_pct

        pct5 = _short_term_pct(index)
        if side == "CE" and pct5 < _MOMENTUM_TIDE_MIN:
            logger.info(
                "[SECONDARY] tide guard: %s CE blocked - 5m momentum %+.2f%% "
                "not confirming an up-impulse (need >= +%.2f%%)",
                index, pct5, _MOMENTUM_TIDE_MIN,
            )
            return False
        if side == "PE" and pct5 > -_MOMENTUM_TIDE_MIN:
            logger.info(
                "[SECONDARY] tide guard: %s PE blocked - 5m momentum %+.2f%% "
                "not confirming a down-impulse (need <= -%.2f%%)",
                index, pct5, _MOMENTUM_TIDE_MIN,
            )
            return False
    except Exception as exc:
        logger.warning("[SECONDARY] tide guard failed CLOSED for %s: %s", index, exc)
        return False
    return True


def _clamp_intraday_targets(strategy_source, entry_lo, entry_hi, sl, t1, t2):
    """Target reality clamp (intraday engines only; NIGHTPLAN holds overnight
    and legitimately needs room). 30-day tracking showed far-strike targets
    never resolve: SMARTMONEY T1 +40% → 0/34 wins, VOLPROFILE +35% → 8%.
    Cap T1 at ~+22% and T2 at ~+50% above the entry mid, keep coherence
    (T1 above the entry zone, T2 above T1, SL below entry lo).
    Returns (sl, t1, t2) — never touches NIGHTPLAN.
    """
    if strategy_source == "NIGHTPLAN":
        return sl, t1, t2
    try:
        e_lo, e_hi = float(entry_lo or 0), float(entry_hi or 0)
        s_l, t_1, t_2 = float(sl or 0), float(t1 or 0), float(t2 or 0)
    except (TypeError, ValueError):
        return sl, t1, t2
    _mid = (e_lo + e_hi) / 2
    if _mid <= 0:
        return sl, t1, t2
    t1 = min(t_1, round(_mid * 1.22, 1))
    if t1 <= e_hi:
        t1 = round(e_hi * 1.05, 1)
    t2 = min(t_2, round(_mid * 1.50, 1))
    if t2 <= t1:
        t2 = round(t1 * 1.20, 1)
    if not s_l or s_l >= e_lo:
        sl = round(e_lo * 0.80, 1)
    else:
        sl = s_l
    return sl, t1, t2


def _gated_create(
    index, side, strike, prem, entry_lo, entry_hi, sl, t1, t2,
    vix, pcr, spot, atm, confidence, confidence_score,
    signal_type, strategy_source, label, reason,
    expiry=None, instrument_key="", exchange_segment="", lot_size=None,
):
    """Quality gate + TradeSignal create — mirrors the view's save blocks."""
    from accounts.models import TradeSignal
    from marketdata.signal_quality_gate import confirm_signal_quality

    if not gate_allows_signal(index, side, strategy_source):
        return False

    from marketdata.signal_tier_gate import tier_blocked

    _blocked, _why = tier_blocked(strategy_source, confidence)
    if _blocked:
        logger.info("[SECONDARY] %s %s skipped by tier gate: %s", strategy_source, index, _why)
        return False

    # Target reality clamp (intraday engines only; NIGHTPLAN exempt — it
    # holds overnight and legitimately needs room). 30-day tracking showed
    # far-strike targets never resolve: SMARTMONEY T1 +40% → 0/34 wins,
    # VOLPROFILE +35% → 8%. Cap T1 at ~+22% and T2 at ~+50% above the entry
    # mid, keeping T1 > entry_hi, T2 > T1, SL < entry_lo (see helper).
    sl, t1, t2 = _clamp_intraday_targets(strategy_source, entry_lo, entry_hi, sl, t1, t2)
    if strategy_source != "NIGHTPLAN":
        from marketdata.target_reach import CONFLUENCE_MIN, cap_targets_to_range, confluence_engines

        _n_eng = confluence_engines(index, side, strategy_source, confidence)
        t1, t2 = cap_targets_to_range(entry_lo, entry_hi, t1, t2, spot, vix, confluence=_n_eng >= CONFLUENCE_MIN)
        if _n_eng >= CONFLUENCE_MIN:
            reason += f" | very high quality: {_n_eng} engines agree"

    qc = confirm_signal_quality(
        index, label, side, strike, entry_lo, entry_hi, sl, t1, vix, pcr or 1.0, reason
    )
    if qc["verdict"] == "REJECT":
        logger.info("[SECONDARY] %s %s REJECTED by quality gate: %s", label, index, qc["note"])
        return False
    if qc["verdict"] == "CAUTION":
        reason += f" | AI caution: {qc['note']}"

    TradeSignal.objects.create(
        index=index,
        direction=side,
        confidence=confidence,
        confidence_score=confidence_score,
        spot=round(spot, 2) if spot else 0,
        atm=atm,
        strike=strike,
        entry_lo=entry_lo,
        entry_hi=entry_hi,
        target1=t1,
        target2=t2,
        stop_loss=sl,
        pcr=pcr or 1.0,
        vix=vix,
        outcome="PENDING",
        signal_type=signal_type,
        strategy_source=strategy_source,
        reason=reason,
        expiry=expiry,
        instrument_key=instrument_key,
        exchange_segment=exchange_segment,
        lot_size=lot_size,
    )
    logger.info("[SECONDARY] %s saved %s %s %s @ %.1f", strategy_source, index, side, strike, prem)

    # Secondary rows are evidence for the War Room, Signal Log, analytics,
    # and AI context only.  The primary master signal path is the sole source
    # allowed to enter AutoTrade; keeping this boundary here prevents a
    # supporting engine from creating an independent order intent.
    return True


def _run_index(index: str, now_ist) -> list[str]:
    saved = []
    from optionchain import data_cache

    dc = data_cache.get(index) or {}
    spot = float(dc.get("spot", 0) or 0)
    if not spot:
        return saved
    # Secondary engines create executable option levels. They must use a
    # broker-backed chain that is still fresh; synthetic or stale premiums can
    # be shown as context but cannot produce a buyer signal.
    source = str(dc.get("source") or dc.get("data_source") or "").lower()
    try:
        data_age = float(data_cache.get_age(index))
    except Exception:
        data_age = 999.0
    if source not in {"upstox", "angelone"} or data_age > 60:
        logger.warning(
            "[SECONDARY] %s skipped — option chain is not fresh genuine data "
            "(source=%s age=%.1fs)",
            index, source or "unknown", data_age,
        )
        return saved
    vix = float(dc.get("vix", 15) or 15)
    pcr = float(dc.get("pcr", 1.0) or 1.0)
    live_pct = float(dc.get("change_pct", 0) or 0)
    atm_ce = float(dc.get("atm_ce", 0) or 0)
    atm_pe = float(dc.get("atm_pe", 0) or 0)
    # No live ATM premiums (WS feed down / stale cache) — every engine below
    # would fall back to formula-ESTIMATED premiums, and signals built on
    # estimates carry incoherent entry/SL/target levels (guaranteed losses).
    # A signal we don't fire is free; one fired on made-up premiums is not.
    if not atm_ce and not atm_pe:
        logger.warning(
            "[SECONDARY] %s skipped — no live ATM premiums in cache (spot=%s)",
            index, spot,
        )
        return saved
    ce_wall = float(dc.get("ce_wall", 0) or 0)
    pe_wall = float(dc.get("pe_wall", 0) or 0)
    max_pain = float(dc.get("max_pain", 0) or 0)
    dte = _dte_from_cache(dc)

    try:
        from marketdata.models import get_index_config

        step = get_index_config(index).get("strike_step", 50)
    except Exception:
        step = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(index, 50)
    atm = round(spot / step) * step

    m30 = datetime.timedelta(minutes=30)
    h6 = datetime.timedelta(hours=6)

    # ── SCALP ────────────────────────────────────────────────────────────
    try:
        ck = f"ds_scalp:{index}:{now_ist.hour}:{now_ist.minute // 5}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.scalp_engine import compute_scalp_signal

            sig = compute_scalp_signal(
                index=index, spot=spot, vix=vix, pcr=pcr, live_pct=live_pct,
                atm_ce_ltp=atm_ce, atm_pe_ltp=atm_pe, dte=dte,
                ist_hour=now_ist.hour, ist_min=now_ist.minute,
                ce_wall=ce_wall, pe_wall=pe_wall, max_pain=max_pain,
            )
            cache.set(ck, sig, 60)
        if sig and sig.get("action") in ("BUY_CE", "BUY_PE"):
            side = sig["side"]
            st = (sig.get("trade") or {})
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if (
                prem
                and not _dup_exists(index, side, "SCALP", now_ist, m30)
                and not _engine_cold_today(index, side, "SCALP", now_ist)
            ):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    round(prem * 0.99, 1), round(prem * 1.01, 1),
                    st.get("sl", round(prem * 0.93, 1)),
                    st.get("t1", round(prem * 1.10, 1)),
                    st.get("t2", round(prem * 1.20, 1)),
                    vix, pcr, spot, atm,
                    "HIGH" if sig.get("score", 0) >= 7 else "MEDIUM",
                    sig.get("confidence", 0),
                    "SCALP", "SCALP", "Quick Scalp Signal",
                    f"Scalp {sig.get('score', 0)}/10 — {sig.get('window', '')}",
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:SCALP")
    except Exception as e:
        logger.debug("[SECONDARY] scalp failed for %s: %s", index, e)

    # ── VOLPROFILE ───────────────────────────────────────────────────────
    try:
        ck = f"ds_pdvp:{index}:{now_ist.date()}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.pdvp_signal_engine import get_pdvp_signal

            sig = get_pdvp_signal(
                index=index, spot=spot, vix=vix, dte=dte,
                atm_ce_ltp=atm_ce, atm_pe_ltp=atm_pe,
            )
            cache.set(ck, sig, 300)
        if sig and sig.get("action") in ("BUY_CE", "BUY_PE"):
            st = sig.get("trade") or {}
            side = st.get("side")
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if (
                side
                and prem
                and not _dup_exists(index, side, "VOLPROFILE", now_ist, m30)
                and not _engine_cold_today(index, side, "VOLPROFILE", now_ist)
            ):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    st.get("entry_lo", round(prem * 0.97, 1)),
                    st.get("entry_hi", round(prem * 1.03, 1)),
                    st.get("sl", round(prem * 0.80, 1)),
                    st.get("t1", round(prem * 1.35, 1)),
                    st.get("t2", round(prem * 1.65, 1)),
                    vix, pcr, spot, atm,
                    "HIGH" if sig.get("confidence", 0) >= 65 else "MEDIUM",
                    sig.get("confidence", 0),
                    "SCALP", "VOLPROFILE", "Volume Profile Signal",
                    f"Volume Profile — {sig.get('trigger', '')}",
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:VOLPROFILE")
    except Exception as e:
        logger.debug("[SECONDARY] pdvp failed for %s: %s", index, e)

    # ── SMARTMONEY ───────────────────────────────────────────────────────
    try:
        ck = f"ds_trap_signal_only:{index}"
        sig = cache.get(ck)
        if sig is None:
            from traps.signal_composer import get_trading_signal

            sig = get_trading_signal(index) or {}
            cache.set(ck, sig, 30)
        if sig and sig.get("action") in ("BUY_CE", "BUY_PE"):
            side = "CE" if sig["action"] == "BUY_CE" else "PE"
            prem = float(sig.get("premium", 0) or 0)
            strike = sig.get("strike", atm)
            if (
                prem
                and not _dup_exists(index, side, "SMARTMONEY", now_ist, m30)
                and not _engine_cold_today(index, side, "SMARTMONEY", now_ist)
            ):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    sig.get("entry_lo", round(prem * 0.97, 1)),
                    sig.get("entry_hi", round(prem * 1.03, 1)),
                    sig.get("sl", round(prem * 0.80, 1)),
                    sig.get("t1", round(prem * 1.40, 1)),
                    sig.get("t2", round(prem * 1.80, 1)),
                    vix, pcr, spot, atm,
                    sig.get("confidence", "MEDIUM") or "MEDIUM",
                    int(sig.get("score", 0) or 0) * 20,
                    "SCALP", "SMARTMONEY", "Smart Money Signal",
                    f"Smart Money — {sig.get('reason', '')}",
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:SMARTMONEY")
    except Exception as e:
        logger.debug("[SECONDARY] smartmoney failed for %s: %s", index, e)

    # ── NIGHTPLAN ────────────────────────────────────────────────────────
    try:
        ck = f"ds_nightplan_sig:{index}:{now_ist.date()}:{now_ist.hour}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.night_engine import compute_night_plan

            sig = compute_night_plan(index) or {}
            cache.set(ck, sig, 1800)
        st = sig.get("trade") or {}
        # NIGHTPLAN guards — this is an OVERNIGHT-hold strategy:
        # 1. Persist only from 14:00 IST (its design window is the 3 PM plan).
        #    Morning persists (09:41 etc.) were day-traded against its design
        #    and went 0-for-6 over Jul 7-9 at -25% SL each.
        # 2. Never on a contract expiring today or tomorrow (dte<=1) — an
        #    overnight hold into expiry day is pure theta (2026-09-30: SENSEX
        #    72800 CE saved 14:00 on the eve of its 01-Oct expiry, -25% SL).
        # 3. Never on a formula-estimated premium — estimated entries produced
        #    incoherent SL/target levels and guaranteed paper losses.
        _np_ok = (
            (now_ist.hour * 60 + now_ist.minute) >= 840  # 14:00 IST
            and dte >= 2
            and not st.get("prem_est")
        )
        if sig.get("trade_permission") in ("BUY_CE", "BUY_PE") and st and _np_ok:
            side = "CE" if sig["trade_permission"] == "BUY_CE" else "PE"
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if prem and strike and not _dup_exists(index, side, "NIGHTPLAN", now_ist, h6):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    st.get("entry_lo", round(prem * 0.97, 1)),
                    st.get("entry_hi", round(prem * 1.03, 1)),
                    st.get("sl", round(prem * 0.75, 1)),
                    st.get("t1", round(prem * 1.35, 1)),
                    st.get("t2", round(prem * 1.65, 1)),
                    vix, pcr, spot, atm,
                    sig.get("confidence_label", "MEDIUM"),
                    sig.get("confidence", 0),
                    "MAIN", "NIGHTPLAN", "Long-Time Signal",
                    f"Night Plan — {sig.get('session_context', '')}",
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:NIGHTPLAN")
    except Exception as e:
        logger.debug("[SECONDARY] nightplan failed for %s: %s", index, e)

    # ── HARMONICS ────────────────────────────────────────────────────────
    try:
        ck = f"ds_harmonics_sig:{index}:{now_ist.date()}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.harmonics_engine import detect_harmonic_pattern

            sig = detect_harmonic_pattern(index) or {}
            cache.set(ck, sig, 3600)
        st = sig.get("trade") or {}
        if sig.get("action") in ("BUY_CE", "BUY_PE") and st:
            side = sig["side"]
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if prem and strike and not _dup_exists(index, side, "HARMONICS", now_ist, h6):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    st.get("entry_lo", round(prem * 0.97, 1)),
                    st.get("entry_hi", round(prem * 1.03, 1)),
                    st.get("sl", round(prem * 0.80, 1)),
                    st.get("t1", round(prem * 1.35, 1)),
                    st.get("t2", round(prem * 1.65, 1)),
                    vix, pcr, spot, atm,
                    "HIGH" if sig.get("confidence", 0) >= 75 else "MEDIUM",
                    sig.get("confidence", 0),
                    "MAIN", "HARMONICS", "Harmonics Signal",
                    sig.get("reason", ""),
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:HARMONICS")
    except Exception as e:
        logger.debug("[SECONDARY] harmonics failed for %s: %s", index, e)

    # ── OPTION CHAIN (OCCHAIN) — structural OI-wall read ─────────────────
    # Pure option-chain structure: OI walls, max pain, PCR, ATM OI flow,
    # ATM OI imbalance, IV regime. Same 30-min dedup + cold-breaker + tide
    # gate as SCALP; persisted for the 30-day success-ratio trial.
    try:
        ck = f"ds_occhain:{index}:{now_ist.hour}:{now_ist.minute // 5}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.oc_chain_engine import compute_oc_signal

            _atm_row = (dc.get("chain") or {}).get(int(atm)) or {}
            sig = compute_oc_signal(
                index=index, spot=spot, vix=vix, pcr=pcr, live_pct=live_pct,
                atm_ce_ltp=atm_ce, atm_pe_ltp=atm_pe, dte=dte,
                ist_hour=now_ist.hour, ist_min=now_ist.minute,
                ce_wall=ce_wall, pe_wall=pe_wall, max_pain=max_pain,
                atm_oi_ce=int(_atm_row.get("ce_oi") or 0),
                atm_oi_pe=int(_atm_row.get("pe_oi") or 0),
                atm_iv=float(_atm_row.get("ce_iv") or _atm_row.get("put_iv") or 0),
            )
            cache.set(ck, sig, 60)
        if sig and sig.get("action") in ("BUY_CE", "BUY_PE"):
            side = sig["side"]
            st = sig.get("trade") or {}
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if (
                prem
                and not _dup_exists(index, side, "OCCHAIN", now_ist, m30)
                and not _engine_cold_today(index, side, "OCCHAIN", now_ist)
            ):
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, strike, side)
                if _gated_create(
                    index, side, strike, prem,
                    st.get("entry_lo", round(prem * 0.99, 1)),
                    st.get("entry_hi", round(prem * 1.01, 1)),
                    st.get("sl", round(prem * 0.90, 1)),
                    st.get("t1", round(prem * 1.20, 1)),
                    st.get("t2", round(prem * 1.45, 1)),
                    vix, pcr, spot, atm,
                    "HIGH" if sig.get("score", 0) >= 8 else "MEDIUM",
                    sig.get("confidence", 0),
                    "SCALP", "OCCHAIN", "Option Chain Signal",
                    f"OC {sig.get('score', 0)}/10 — ATM OI {int(sig.get('ce_oichg', 0)):+}/{int(sig.get('pe_oichg', 0)):+}",
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:OCCHAIN")
    except Exception as e:
        logger.debug("[SECONDARY] occhain failed for %s: %s", index, e)

    # ── NEWS ─────────────────────────────────────────────────────────────
    # The NEWS x FUTURES card was a Redis-only prediction: it computed a
    # direction, a confidence and a full trade setup, showed it in the war
    # room, and then threw it away, so "News" could never appear against a
    # real engine in the P&L book. Same gating as the other intraday engines
    # (live premium required, 30-min dedup, cold-start circuit breaker).
    try:
        ck = f"ds_news:{index}:{now_ist.hour}:{now_ist.minute // 15}"
        sig = cache.get(ck)
        if sig is None:
            from marketdata.news_predict_engine import predict_signal

            sig = predict_signal(index=index)
            cache.set(ck, sig, 900)
        if sig and sig.get("ok") and sig.get("option") in ("BUY_CE", "BUY_PE"):
            side = "CE" if sig["option"] == "BUY_CE" else "PE"
            prem = atm_ce if side == "CE" else atm_pe
            # Confluence is the whole point of this engine — a 1-of-5 read is
            # noise, not a signal. GATES is futures/news/gift/score/friction, so
            # met >= 3 with friction separately required below means 3 of the 4
            # directional gates must agree.
            conf_pct = float(sig.get("conf_pct") or 0)
            met = int(sig.get("confluence_met") or 0)
            if (
                prem
                and sig.get("news_evidence")
                and met >= 3
                and conf_pct >= 55
                and not sig.get("friction")
                and not _dup_exists(index, side, "NEWS", now_ist, m30)
                and not _engine_cold_today(index, side, "NEWS", now_ist)
            ):
                # SL −30% / T1 +35% / T2 +50% are the engine's own published
                # setup levels; _gated_create clamps them to what far-strike
                # intraday targets can actually resolve to.
                _exp, _ikey, _eseg, _lot = _identity_from_cache(index, dc, atm, side)
                if _gated_create(
                    index, side, atm, prem,
                    round(prem * 0.99, 1), round(prem * 1.01, 1),
                    round(prem * 0.70, 1),
                    round(prem * 1.35, 1),
                    round(prem * 1.50, 1),
                    vix, pcr, spot, atm,
                    "HIGH" if conf_pct >= 75 else "MEDIUM",
                    int(conf_pct),
                    "NEWS", "NEWS", "News Signal",
                    (
                        f"News score {int(conf_pct)}/100 (uncalibrated) · {met}/5 gates · "
                        f"news {sig.get('news_score', 0)} ({sig.get('news_bias', '')}) · "
                        f"futures {sig.get('futures_delta', 0):+.2f}% · "
                        f"move {sig.get('predicted_move', 0):+.2f}% · "
                        f"SL −30% T1 +35% (clamped)"
                    ),
                    expiry=_exp, instrument_key=_ikey,
                    exchange_segment=_eseg, lot_size=_lot,
                ):
                    saved.append(f"{index}:NEWS")
    except Exception as e:
        logger.debug("[SECONDARY] news failed for %s: %s", index, e)

    return saved


@shared_task(name="marketdata.generate_secondary_signals", bind=True, max_retries=0)
def generate_secondary_signals(self):
    """Persist secondary-engine signals on schedule (see module docstring)."""
    now_ist = datetime.datetime.now(_IST)

    # Heartbeat for the pipeline watchdog — set even outside the save window
    # so the watchdog knows the task is scheduled and alive.
    try:
        import time as _time

        cache.set("hb:secondary_signals", _time.time(), 7200)
    except Exception:
        pass

    if not _market_save_ok(now_ist):
        return "outside save window"

    saved = []
    for index in _INDICES:
        try:
            saved.extend(_run_index(index, now_ist))
        except Exception as exc:
            logger.error("[SECONDARY] index %s failed: %s", index, exc)

    return f"saved {len(saved)}: {', '.join(saved)}" if saved else "no new secondary signals"
