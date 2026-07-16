"""
marketdata/secondary_signal_tasks.py

Scheduled persistence for the five secondary signal engines: SCALP,
VOLPROFILE, SMARTMONEY, NIGHTPLAN, HARMONICS.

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
        logger.debug("[SECONDARY] tape guard failed open for %s: %s", index, exc)
    return True


def _gated_create(
    index, side, strike, prem, entry_lo, entry_hi, sl, t1, t2,
    vix, pcr, spot, atm, confidence, confidence_score,
    signal_type, strategy_source, label, reason,
):
    """Quality gate + TradeSignal create — mirrors the view's save blocks."""
    from accounts.models import TradeSignal
    from marketdata.signal_quality_gate import confirm_signal_quality

    if not _tape_alignment_ok(index, side):
        return False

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
    )
    logger.info("[SECONDARY] %s saved %s %s %s @ %.1f", strategy_source, index, side, strike, prem)

    # ── Fully-automatic execution for enabled users ──────────────────────
    # Same trigger contract as the TREND engine: HIGH/MEDIUM confidence
    # fans out through execute_auto_trade, where every per-user protection
    # applies — can_trade caps, buyer gates, risk sizing, live readiness
    # (subscription/token), per-user strike dedup, and this ENGINE'S OWN
    # win-rate weight (a <35% engine auto-disables itself).
    if confidence in ("HIGH", "MEDIUM"):
        try:
            from autotrade.tasks import execute_auto_trade

            execute_auto_trade.delay(
                index=index,
                strike=int(strike),
                option_type=side,
                entry_price=float(entry_lo),
                sl_price=float(sl),
                target_price=float(t1),
                confidence=confidence,
                signal_ref=f"{strategy_source}:{index}:{side}",
                strategy_source=strategy_source,
            )
        except Exception as exc:
            logger.warning("[SECONDARY] auto-execute trigger failed: %s", exc)
    return True


def _run_index(index: str, now_ist) -> list[str]:
    saved = []
    from optionchain import data_cache

    dc = data_cache.get(index) or {}
    spot = float(dc.get("spot", 0) or 0)
    if not spot:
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
        # 2. Never on a contract expiring today (dte==0) — nothing to hold
        #    overnight; the option is worthless at 3:30.
        # 3. Never on a formula-estimated premium — estimated entries produced
        #    incoherent SL/target levels and guaranteed paper losses.
        _np_ok = (
            (now_ist.hour * 60 + now_ist.minute) >= 840  # 14:00 IST
            and dte >= 1
            and not st.get("prem_est")
        )
        if sig.get("trade_permission") in ("BUY_CE", "BUY_PE") and st and _np_ok:
            side = "CE" if sig["trade_permission"] == "BUY_CE" else "PE"
            prem = st.get("prem", 0)
            strike = st.get("strike", atm)
            if prem and strike and not _dup_exists(index, side, "NIGHTPLAN", now_ist, h6):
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
                ):
                    saved.append(f"{index}:HARMONICS")
    except Exception as e:
        logger.debug("[SECONDARY] harmonics failed for %s: %s", index, e)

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
