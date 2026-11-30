"""
Per-user signal-source selection (AutoTradeProfile.signal_sources).

Automatic fan-outs (paper_trade_signal, legacy + fast execution, WS trigger)
only reach users who ticked the engine that produced the signal. The engine
is read from the canonical ``TradeSignal:<id>`` ref, so every path filters the
same way without each caller having to thread ``strategy_source`` through.

Non-canonical refs (manual order ticket, strategy builder, FastAPI calls,
copy-trade) are explicit user/strategy actions — never filtered here.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


UNKNOWN_SOURCE = "UNKNOWN"


def source_for_signal_ref(signal_ref) -> str | None:
    """strategy_source of a ``TradeSignal:<id>`` ref; None for other refs.

    UNKNOWN_SOURCE when the ref is canonical but the row is missing, the id is
    malformed, the source is blank or the lookup fails. It used to return
    TREND there (C-2), so a vanished signal fanned out and was graded as TREND.
    UNKNOWN fails closed: no profile ticks it and engine_stage shadows it.
    """
    ref = str(signal_ref or "")
    if not ref.startswith("TradeSignal:"):
        return None
    try:
        from accounts.models import TradeSignal

        src = (
            TradeSignal.objects.filter(pk=int(ref.split(":", 1)[1]))
            .values_list("strategy_source", flat=True)
            .first()
        )
    except Exception as exc:
        logger.warning("signal source lookup failed for %s: %s", ref, exc)
        return UNKNOWN_SOURCE
    if not str(src or "").strip():
        logger.warning("signal source unknown for %s (row missing or blank source)", ref)
        return UNKNOWN_SOURCE
    return str(src).strip().upper()


def confidence_for_signal_ref(signal_ref) -> str | None:
    """TradeSignal.confidence (HIGH/MEDIUM/LOW) of a canonical ref; None otherwise."""
    ref = str(signal_ref or "")
    if not ref.startswith("TradeSignal:"):
        return None
    try:
        from accounts.models import TradeSignal

        conf = (
            TradeSignal.objects.filter(pk=int(ref.split(":", 1)[1]))
            .values_list("confidence", flat=True)
            .first()
        )
        return (conf or "").upper() or None
    except Exception:
        return None


def paper_skip_reason(profile, index: str, confidence: str | None) -> str:
    """Per-user settings the automatic PAPER fan-out must honour, exactly as
    the live/fast paths already do: the user's indices, minimum confidence and
    the can_trade() master gate (kill switch, daily loss limit, loss streak,
    trades/day). '' means the user takes this signal."""
    if index.upper() not in profile.index_list():
        return f"{index} not in {profile.user.username}'s indices"
    if profile.min_confidence == "HIGH" and confidence and confidence != "HIGH":
        return f"confidence {confidence} below {profile.user.username}'s minimum HIGH"
    ok, why = profile.can_trade()
    if not ok:
        return why
    return ""


def profile_wants(profile, source: str | None) -> bool:
    """True when ``profile`` should receive an automatic trade from ``source``."""
    if source is None:
        return True
    try:
        return profile.accepts_source(source)
    except Exception:
        return source == "TREND"


def opted_in_profiles_exist(source: str) -> bool:
    """Any active user (paper or live) who ticked ``source``. Fail closed."""
    try:
        from autotrade.models import AutoTradeProfile

        src = (source or "").upper()
        return any(
            p.accepts_source(src)
            for p in AutoTradeProfile.objects.filter(user__is_active=True)
            .exclude(signal_sources="TREND")
            .only("signal_sources")
        )
    except Exception:
        return False


def dispatch_opted_in_signal(sig) -> bool:
    """
    Send a freshly saved NON-TREND TradeSignal into the paper + auto-trade
    fan-outs when at least one active user ticked its engine. TREND is
    dispatched by the master signal engine itself and is never sent here.
    The fan-outs then filter per user (profile_wants) and apply every normal
    gate: identity, engine weight (<35% win rate → blocked), buyer protection,
    min confidence, max open trades, daily loss limit, sizing.
    Returns True when dispatched.
    """
    src = (getattr(sig, "strategy_source", "") or "TREND").upper()
    if src == "TREND" or sig.direction not in ("CE", "PE") or sig.outcome != "PENDING":
        return False
    # Each skip below is logged: these returns used to be silent, so "why did
    # this War Room signal not execute?" needed a log/DB reconstruction.
    _tag = f"[SIGNAL SOURCES] {src} TradeSignal:{getattr(sig, 'pk', '?')} not dispatched"
    if not sig.expiry or not str(sig.instrument_key or "").strip():
        logger.info("%s — no exact contract identity", _tag)
        return False  # fan-outs fail closed without exact contract identity
    if str(sig.reason or "").startswith("[DUP-CONTRACT #"):
        logger.info("%s — duplicate contract: %s", _tag, str(sig.reason).split("]")[0].lstrip("["))
        return False  # same contract another engine already called (secondary_signal_tasks)
    from autotrade.services.engine_stage import allows as _stage_allows

    _stage_ok, _stage_why = _stage_allows(src, live=False)
    if not _stage_ok:
        logger.info("%s — engine stage: %s", _tag, _stage_why)
        return False  # shadow engine: graded, never traded (services/engine_stage.py)
    if not opted_in_profiles_exist(src):
        logger.info("%s — no active user has ticked %s", _tag, src)
        return False

    from autotrade.tasks import execute_auto_trade, paper_trade_signal

    ref = f"TradeSignal:{sig.pk}"
    common = dict(
        index=sig.index,
        strike=int(sig.strike),
        option_type=sig.direction,
        entry_price=float(sig.entry_lo),
        sl_price=float(sig.stop_loss),
        target_price=float(sig.target2),
        target1_price=float(sig.target1),
        signal_ref=ref,
        expiry=sig.expiry.isoformat(),
        instrument_key=sig.instrument_key,
        lot_size=sig.lot_size,
    )
    paper_trade_signal.delay(**common)
    if (sig.confidence or "").upper() in ("HIGH", "MEDIUM"):
        execute_auto_trade.delay(
            **common,
            confidence=sig.confidence,
            entry_lo=float(sig.entry_lo),
            entry_hi=float(sig.entry_hi),
            strategy_source=src,
        )
    logger.info("[SIGNAL SOURCES] %s %s dispatched to opted-in users", src, ref)
    return True
