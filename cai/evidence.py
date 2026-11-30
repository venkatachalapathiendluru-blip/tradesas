"""
cai.evidence — deterministic canonical evidence builders.

Every builder in this module reads ONLY canonical, already-trusted data
(TradeSignal + outcomes, TradeMemory executions, MarketRecord bars,
FiiDiiRecord, MarketNews, traps orderflow/OI snapshots, mbie
HistoricalMarketState, PredictionSnapshot) and returns compact JSON-safe
dictionaries.

These bundles are the ONLY input the AI reasoning layer may see.  The AI may
reason over them; it may never fabricate a fact that is not present here.
All functions are defensive — a missing dataset simply yields an empty entry,
never an exception.
"""
from __future__ import annotations

import datetime
import json
import logging

import pytz
from django.utils import timezone

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

INDEXES = ("NIFTY", "SENSEX", "BANKNIFTY")


# ── helpers ────────────────────────────────────────────────────────────────

def _ist(dt) -> datetime.datetime | None:
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def session_day(dt=None) -> datetime.date:
    """IST calendar day of *dt* (default now)."""
    return (_ist(dt) or _ist(timezone.now())).date()


def _safe(fn, default):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 — evidence must never crash the audit
        logger.debug("evidence builder failed: %s", exc)
        return default


def _compact(v, maxlen=None):
    if isinstance(v, dict) or isinstance(v, list):
        try:
            j = json.dumps(v, default=str)
            if maxlen and len(j) > maxlen:
                return j[:maxlen]
            return v
        except TypeError:
            return str(v)
    return v


# ── signal audit bundle ────────────────────────────────────────────────────

def _signal_row(sig) -> dict:
    return {
        "signal_id": sig.id,
        "generated_at": _ist(sig.generated_at).strftime("%H:%M") if sig.generated_at else "",
        "index": sig.index,
        "direction": sig.direction,
        "signal_type": getattr(sig, "signal_type", ""),
        "strategy_source": getattr(sig, "strategy_source", ""),
        "confidence": sig.confidence,
        "confidence_score": sig.confidence_score,
        "spot": sig.spot,
        "atm": sig.atm,
        "strike": sig.strike,
        "expiry": str(sig.expiry) if getattr(sig, "expiry", None) else "",
        "entry_lo": sig.entry_lo,
        "entry_hi": sig.entry_hi,
        "target1": sig.target1,
        "target2": sig.target2,
        "stop_loss": sig.stop_loss,
        "sniper_score": _safe(lambda: round(sig.sniper_score, 1), 0),
        "reversal_score": _safe(lambda: round(sig.reversal_score, 1), 0),
        "pattern_score": _safe(lambda: round(sig.pattern_score, 1), 0),
        "pcr": sig.pcr,
        "vix": sig.vix,
        "outcome": sig.outcome,
        "exit_price": sig.exit_price,
        "pnl_pct": sig.pnl_pct,
        "trap_type": getattr(sig, "trap_type", "") or "",
        "failure_reason": getattr(sig, "failure_reason", "") or "",
        "event_risk": getattr(sig, "event_risk", "") or "",
        "is_premium": sig.is_premium,
    }


def build_signal_audit_bundle(index: str, session_date) -> dict:
    """Per-signal canonical facts for one index on one session day."""
    from accounts.models import TradeSignal

    def _go():
        sigs = list(
            TradeSignal.objects.filter(index=index, generated_at__date=session_date).order_by(
                "generated_at"
            )
        )
        rows = [_signal_row(s) for s in sigs]
        decided = [r for r in rows if r["outcome"] in ("WIN_T1", "WIN_T2", "LOSS", "EXPIRED")]
        won = [r for r in decided if r["outcome"] in ("WIN_T1", "WIN_T2")]
        return {
            "index": index,
            "session_date": str(session_date),
            "signals": rows,
            "counts": {
                "total": len(rows),
                "decided": len(decided),
                "wins": len(won),
                "losses": sum(1 for r in decided if r["outcome"] == "LOSS"),
                "expired": sum(1 for r in decided if r["outcome"] == "EXPIRED"),
                "pending": sum(1 for r in rows if r["outcome"] == "PENDING"),
            },
            "win_rate_pct": round(len(won) / len(decided) * 100, 1) if decided else None,
        }

    return _safe(_go, {"index": index, "session_date": str(session_date), "signals": [], "counts": {}})


def build_signal_history_bundle(index: str, days: int = 30) -> dict:
    """Aggregated recent outcomes for recurrence context (daily + totals)."""
    from accounts.models import TradeSignal

    def _go():
        cutoff = timezone.now() - datetime.timedelta(days=days)
        qs = (
            TradeSignal.objects.filter(index=index, generated_at__gte=cutoff)
            .exclude(outcome="PENDING")
            .order_by("generated_at")
        )
        by_trap, by_reason, by_strategy, by_hour = {}, {}, {}, {}
        wins = losses = expired = 0
        for s in qs:
            if s.outcome in ("WIN_T1", "WIN_T2"):
                wins += 1
                row_win = True
            elif s.outcome == "LOSS":
                losses += 1
                row_win = False
            else:
                expired += 1
                row_win = None
            t = (getattr(s, "trap_type", "") or "") or "NO_TRAP"
            r = (getattr(s, "failure_reason", "") or "") or "NONE"
            st = getattr(s, "strategy_source", "") or "TREND"
            h = _ist(s.generated_at).strftime("%H") if s.generated_at else "?"
            for table, key in (
                (by_trap, t),
                (by_reason, r),
                (by_strategy, st),
                (by_hour, f"{h}h"),
            ):
                d = table.setdefault(key, {"n": 0, "wins": 0, "losses": 0, "expired": 0})
                d["n"] += 1
                if row_win is True:
                    d["wins"] += 1
                elif row_win is False:
                    d["losses"] += 1
                else:
                    d["expired"] += 1

        def _compact_stats(items):
            return {
                k: {**v, "win_rate": round(v["wins"] / v["n"] * 100, 1) if v["n"] else None}
                for k, v in items
            }

        return {
            "index": index,
            "window_days": days,
            "counts": {"total": qs.count(), "wins": wins, "losses": losses, "expired": expired},
            "win_rate_pct": round(wins / qs.count() * 100, 1) if qs.count() else None,
            "by_trap_type": _compact_stats(by_trap.items()),
            "by_failure_reason": _compact_stats(by_reason.items()),
            "by_strategy_source": _compact_stats(by_strategy.items()),
            "by_hour": _compact_stats(by_hour.items()),
        }

    return _safe(_go, {"index": index, "window_days": days, "counts": {}, "by_trap_type": {}})


# ── market context bundle ───────────────────────────────────────────────────

def build_market_context(index: str, session_date) -> dict:
    """Day-level market context for one index/session: bars, FII/DII, VIX, PCR,
    news, events, tape coverage, trap/OI evidence."""
    from marketdata.models import FiiDiiRecord, MarketNews, MarketRecord
    from accounts.models import MarketEvent

    def _go():
        ctx = {
            "index": index,
            "session_date": str(session_date),
            "bars_2m": None,
            "bars_5m": None,
            "day_ohlc": None,
            "fii_dii": None,
            "vix": None,
            "pcr": None,
            "news": [],
            "events": [],
            "tape_coverage": None,
            "trap_signals": 0,
            "oi_snapshots": 0,
            "orderflow_bars": 0,
            "prediction_snapshots": 0,
        }

        # Intraday bars (2m/5m) — compact OHLC summary
        for interval, key in (("2m", "bars_2m"), ("5m", "bars_5m")):
            bars = (
                MarketRecord.objects.filter(index=index, date=session_date, interval=interval)
                .order_by("hour")
                .values_list("hour", "open", "high", "low", "close", "volume")[:240]
            )
            if bars:
                closes = [float(b[4]) for b in bars]
                vol = [float(b[5] or 0) for b in bars]
                ctx[key] = {
                    "bars": len(bars),
                    "open": closes[0],
                    "close": closes[-1],
                    "high": max(float(b[2]) for b in bars),
                    "low": min(float(b[3]) for b in bars),
                    "range_pct": round((closes[-1] - closes[0]) / closes[0] * 100, 2) if closes[0] else 0,
                    "chg_pct": round(closes[-1] / closes[0] * 100 - 100, 2) if closes[0] else 0,
                    "total_volume": int(sum(vol)),
                }

        # Daily OHLC
        daily = MarketRecord.objects.filter(
            index=index, date=session_date, interval="1d"
        ).first()
        if daily:
            o, h, l, c = float(daily.open), float(daily.high), float(daily.low), float(daily.close)
            ctx["day_ohlc"] = {
                "open": o, "high": h, "low": l, "close": c,
                "chg_pct": round((c - o) / o * 100, 2) if o else 0,
            }
            if daily.pcr:
                ctx["pcr"] = float(daily.pcr)
            if daily.vix:
                ctx["vix"] = float(daily.vix)

        # FII/DII (daily record or last-known)
        fii = FiiDiiRecord.objects.filter(date=session_date).first() or (
            FiiDiiRecord.objects.filter(date__lte=session_date).order_by("-date").first()
        )
        if fii:
            ctx["fii_dii"] = {
                "date": str(fii.date), "fii_net": fii.fii_net, "dii_net": fii.dii_net,
                "fii_buy": fii.fii_buy, "fii_sell": fii.fii_sell,
            }

        # News on the day (impact-sorted, capped)
        day_start = timezone.make_aware(
            datetime.datetime.combine(session_date, datetime.time.min), IST
        )
        day_end = day_start + datetime.timedelta(days=1)
        news = list(
            MarketNews.objects.filter(published_dt__gte=day_start, published_dt__lt=day_end)
            .order_by("-impact_score")[:8]
        )
        for n in news:
            ctx["news"].append(
                {
                    "time": _ist(n.published_dt).strftime("%H:%M") if n.published_dt else "",
                    "title": (n.title or "")[:160],
                    "sentiment": n.sentiment,
                    "impact": n.impact_score,
                    "sectors": (n.sectors or [])[:5],
                }
            )

        # Registered market-events (expected_bias + actual)
        events = list(MarketEvent.objects.filter(event_date=session_date).order_by("event_time"))
        for ev in events:
            ctx["events"].append(
                {
                    "title": ev.title,
                    "time": _ist(ev.event_time).strftime("%H:%M") if getattr(ev, "event_time", None) else "",
                    "expected_bias": getattr(ev, "expected_bias", ""),
                    "actual_nifty_move_pct": getattr(ev, "actual_nifty_move_pct", None),
                    "impact_level": getattr(ev, "impact_level", ""),
                }
            )

        # Traps tape coverage + counts
        from traps.models import CaptureSession, OISnapshot, OrderFlowBar, TrapSignal

        cov = CaptureSession.objects.filter(index=index, session_date=session_date).first()
        if cov:
            ctx["tape_coverage"] = {
                "status": cov.status, "expected_minutes": cov.expected_minutes,
                "captured_minutes": cov.captured_minutes,
                "gap_pct": round(cov.gap_pct, 1) if cov.gap_pct is not None else None,
            }
        ctx["trap_signals"] = TrapSignal.objects.filter(
            index=index, created_at__date=session_date
        ).count()
        ctx["oi_snapshots"] = OISnapshot.objects.filter(
            index=index, timestamp__date=session_date
        ).count()
        ctx["orderflow_bars"] = OrderFlowBar.objects.filter(
            index=index, timestamp__date=session_date
        ).count()

        # PredictionSnapshot ledger rows (behavioural record)
        from optionchain.models import PredictionSnapshot

        ctx["prediction_snapshots"] = PredictionSnapshot.objects.filter(
            index_name=index, timestamp__date=session_date
        ).count()
        return ctx

    return _safe(_go, {"index": index, "session_date": str(session_date), "news": [], "events": []})


def build_pre_signal_context(index: str, signal_dt) -> dict:
    """Canonical market state the system had just BEFORE a signal fired.

    Uses the mbie ``HistoricalMarketState`` time-series (deterministic,
    provenance-wrapped) — the closest thing to a full machine-state snapshot
    at signal time.
    """
    from mbie.models import HistoricalMarketState

    def _go():
        if not signal_dt:
            return {}
        st = HistoricalMarketState.get_latest_before(index, signal_dt)
        if not st:
            return {}
        state = _safe(lambda: json.loads(st.state_json) if isinstance(st.state_json, str) else st.state_json, {})
        if not isinstance(state, dict):
            return {}
        compact = {}
        for domain in ("price", "market_structure", "options", "orderflow", "traps", "institutional", "signal_context", "data_quality"):
            dom = state.get(domain)
            if isinstance(dom, dict):
                compact[domain] = dom
        return {"timestamp": st.timestamp.astimezone(IST).strftime("%H:%M:%S") if st.timestamp else "", "state": compact}

    return _safe(_go, {})


# ── trade-memory execution audit bundle ─────────────────────────────────────

class _SignalRefAdapter:
    """Expose ``.signal_ref`` so the shared signal-reference parser can be used.

    Thin adapter ONLY: the single source of truth for signal-reference parsing
    is ``trading_assistant.signal_ref.canonical_signal_id`` — one implementation
    shared by the trade-memory bridge and read-side analytics.  This module
    never re-implements that parsing.
    """

    __slots__ = ("signal_ref",)

    def __init__(self, signal_ref):
        self.signal_ref = signal_ref


def _signal_ref_to_pk(ref) -> int | None:
    """Resolve a verified TradeMemory.signal_id format to a TradeSignal PK.

    Delegates to the shared ``canonical_signal_id`` normalizer (the one parser
    both Phase-8 bridges use) and converts its numeric-string result to int for
    CAI dict lookups.  Anything the normalizer does not resolve yields None
    (signal-unavailable); we never guess.
    """
    from trading_assistant.signal_ref import canonical_signal_id

    pid = canonical_signal_id(_SignalRefAdapter(ref))
    return int(pid) if pid is not None else None


def classify_execution(tm) -> dict:
    """Deterministic execution outcome via the ONE authoritative classifier.

    Delegates to ``mbie.trade_memory.outcomes.classify_trade_outcome``.  Rows
    whose net P&L is absent or whose option type is unsupported are ALREADY
    classified UNKNOWN by the classifier without consulting spot data; that
    branch is replicated here so those rows skip the two
    ``HistoricalMarketState`` lookups the classifier would otherwise perform.

    The residual 2-lookups-per-classified-row cost is INTENTIONAL and
    documented (Phase 1 hardening, item 1): the authoritative classifier
    resolves direction internally via ``_spot_for_timestamp`` with no injection
    seam, and the classifier must not be modified.  Eliminating that cost would
    require either modifying the classifier or duplicating its semantics — both
    forbidden — so the in-memory state pre-load is left as a documented Phase-2
    candidate.  ``CANNOT_ELIMINATE_WITHOUT_CLASSIFIER_SEAM``.

    Phase 2 landed that in-memory pre-load (``cai.episode.MarketStateContext``)
    for its OWN lookups.  Removing the classifier's residual 2N still needs a
    classifier parameter, so that cost stays documented here.
    """
    from mbie.trade_memory.outcomes import classify_trade_outcome

    if tm.net_pnl is None or tm.trade_type not in ("CE", "PE"):
        # Faithful metadata for the UNKNOWN decision: the only field the full
        # classifier can compute without spot data is net_pnl_lte_after_costs
        # (pure net arithmetic) — mirror it so the short-circuit carries the
        # same result the authoritative classifier would produce.
        net_pnl_lte = None if tm.net_pnl is None else (tm.net_pnl <= 0)
        return {
            "outcome": "UNKNOWN",
            "net_pnl_lte_after_costs": net_pnl_lte,
            "direction_correct": None,
            "basis": ["Net P&L absent or unsupported option type — outcome UNKNOWN"],
            "unknowns": [],
        }
    return classify_trade_outcome(tm)


# Backwards-compatible private alias (Phase 1 tests import this name).
_classify_execution = classify_execution


def load_session_trade_memories(session_date, index: str) -> list:
    """Closed TradeMemory rows for one index/session, in one query.

    Session membership = the IST calendar day of ``timestamp_closed``; only rows
    with a recorded close are returned — OPEN/PENDING never appear.  Extracted
    from ``build_trade_memory_audit_bundle`` so the execution bundle and the
    Phase-2 episode set can share ONE ledger read (and, when the caller
    injects classifications, ONE classification pass).
    """
    from mbie.trade_memory.models import TradeMemory

    ist_start = IST.localize(datetime.datetime.combine(session_date, datetime.time.min))
    ist_end = ist_start + datetime.timedelta(days=1)
    qs = list(
        TradeMemory.objects.filter(
            index=index,
            timestamp_closed__gte=ist_start,
            timestamp_closed__lt=ist_end,
        ).order_by("timestamp_closed")
    )
    # Authoritative IST-day classification (defensive re-check).
    return [tm for tm in qs if _ist(tm.timestamp_closed).date() == session_date]


def load_window_trade_memories(start_date, end_date, index: str) -> dict:
    """Closed TradeMemory rows for ``[start_date, end_date]`` (IST, inclusive),
    grouped by session day, in one query.

    Same session rule as :func:`load_session_trade_memories`, so each group is
    exactly what that function would return for its day.
    """
    from mbie.trade_memory.models import TradeMemory

    lo = IST.localize(datetime.datetime.combine(start_date, datetime.time.min))
    hi = IST.localize(datetime.datetime.combine(end_date, datetime.time.min)) + datetime.timedelta(days=1)
    by_session = {}
    for tm in TradeMemory.objects.filter(
        index=index, timestamp_closed__gte=lo, timestamp_closed__lt=hi
    ).order_by("timestamp_closed"):
        day = _ist(tm.timestamp_closed).date()
        if start_date <= day <= end_date:
            by_session.setdefault(day, []).append(tm)
    return by_session


def _trade_execution_row(tm, signal, classification) -> dict:
    """Compact canonical record for ONE closed execution (tenant-safe)."""

    def _f(v):
        return float(v) if v is not None else None

    return {
        "tm_id": tm.trade_id,
        "index": tm.index,
        "direction": tm.trade_type,
        "channel": tm.source_system,
        "is_paper": bool(tm.is_synthetic),
        "data_quality": tm.data_quality,
        "signal_id": signal.id if signal else None,
        "signal_linked": signal is not None,
        "signal_outcome": signal.outcome if signal else None,
        "exec_outcome": classification["outcome"],
        "net_pnl": _f(tm.net_pnl),
        "pnl_pct": _f(tm.pnl_pct),
        "direction_aligned": classification["direction_correct"],
        "entry_price_actual": _f(tm.entry_price_actual),
        "exit_fill_verified": bool(tm.exit_fill_verified),
        "exit_price_actual": _f(tm.exit_price_actual),
        "sl_price_requested": _f(tm.sl_price_requested),
        "target1_price_requested": _f(tm.target1_price_requested),
        "target2_price_requested": _f(tm.target2_price_requested),
        "timestamp_closed": _ist(tm.timestamp_closed).strftime("%Y-%m-%d %H:%M") if tm.timestamp_closed else "",
        "trap_type": (getattr(signal, "trap_type", "") or "") if signal else "",
        "failure_reason": (getattr(signal, "failure_reason", "") or "") if signal else "",
        "signal_unavailable": signal is None,
        "is_partial_fill": bool(tm.is_partial_fill),
        "exit_reason": tm.exit_reason or "",
        "provenance": tm.provenance or "",
    }


def _execution_counts(rows) -> dict:
    return {
        "total": len(rows),
        "wins": sum(1 for r in rows if r["exec_outcome"] == "WIN"),
        "aligned_losses": sum(1 for r in rows if r["exec_outcome"] == "DIRECTION_WIN_LOSS"),
        "losses": sum(1 for r in rows if r["exec_outcome"] == "LOSS"),
        "unknowns": sum(1 for r in rows if r["exec_outcome"] == "UNKNOWN"),
        "live": sum(1 for r in rows if not r["is_paper"]),
        "paper": sum(1 for r in rows if r["is_paper"]),
    }


def _execution_aggregates(rows) -> dict:
    """Tenant-safe aggregates only (counts + means) — never user identity."""
    net_pnls = [r["net_pnl"] for r in rows if r["net_pnl"] is not None]
    by_channel = {}
    by_trap = {}
    for r in rows:
        ch = r["channel"] or "unknown"
        bucket = by_channel.setdefault(
            ch, {"n": 0, "wins": 0, "aligned_losses": 0, "losses": 0, "unknowns": 0}
        )
        bucket["n"] += 1
        if r["exec_outcome"] == "WIN":
            bucket["wins"] += 1
        elif r["exec_outcome"] == "DIRECTION_WIN_LOSS":
            bucket["aligned_losses"] += 1
        elif r["exec_outcome"] == "LOSS":
            bucket["losses"] += 1
        elif r["exec_outcome"] == "UNKNOWN":
            bucket["unknowns"] += 1
        trap = r["trap_type"] or "NO_TRAP"
        by_trap[trap] = by_trap.get(trap, 0) + 1
    return {
        "avg_net_pnl": round(sum(net_pnls) / len(net_pnls), 2) if net_pnls else None,
        "by_channel": by_channel,
        "by_trap_type": by_trap,
    }


def _linked_signals(trade_memories, index, full: bool = False) -> dict:
    """Batch-resolve linked TradeSignals keyed by PK (no per-row queries).

    ``full=True`` skips the ``.only()`` projection for callers (the Phase-2
    episode builder) that need more than the Phase-1 execution row exposes.  It
    stays ONE query either way: projecting a narrower column set and then
    reading a deferred field would cost one extra query per field per row.
    """
    from accounts.models import TradeSignal

    ids = {_signal_ref_to_pk(tm.signal_id) for tm in trade_memories}
    ids.discard(None)
    if not ids:
        return {}
    qs = TradeSignal.objects.filter(pk__in=ids, index=index)
    if not full:
        qs = qs.only(
            "id", "index", "direction", "outcome", "trap_type", "failure_reason", "pnl_pct"
        )
    return {s.id: s for s in qs}


def build_trade_memory_audit_bundle(session_date, index: str, trade_memories=None,
                                   classifications=None) -> dict:
    """Closed-execution canonical facts (TradeMemory) for one index/session.

    Reads ONLY the Phase-8 ledger (``mbie.trade_memory.TradeMemory``) joined in
    one batch to ``TradeSignal``.  Records are tenant-safe: they carry the
    masked ``trade_id`` digest (never a user id, broker order id, or raw trade
    PK); cross-tenant figures are exposed only as counts/means.

    Session membership = the IST calendar day of ``timestamp_closed``; only
    rows with a recorded close are included — OPEN/PENDING never appear.

    ``trade_memories`` / ``classifications`` are optional injections so a caller
    (the Phase-2 episode set) can share this read and classification pass.  When
    omitted the behaviour is exactly the Phase-1 behaviour.
    """
    from mbie.trade_memory.models import TradeMemory  # noqa: F401 — re-export guard

    def _go():
        rows_kept = (
            list(trade_memories)
            if trade_memories is not None
            else load_session_trade_memories(session_date, index)
        )

        signals = _linked_signals(rows_kept, index)
        rows = []
        for tm in rows_kept:
            sig = signals.get(_signal_ref_to_pk(tm.signal_id))
            classification = (
                classifications.get(tm.trade_id) if classifications is not None else None
            ) or classify_execution(tm)
            rows.append(_trade_execution_row(tm, sig, classification))
        return {
            "index": index,
            "session_date": str(session_date),
            "counts": _execution_counts(rows),
            "aggregates": _execution_aggregates(rows),
            "executions": rows,
        }

    return _safe(
        _go,
        {"index": index, "session_date": str(session_date), "counts": {}, "aggregates": {}, "executions": []},
    )


def build_missed_reversal_bundle(index: str, session_date) -> dict:
    """Deterministic per-signal markets-statistics used by the missed-reversal
    analyzer: the signals live that day + intraday bar path.  Uses the finest
    available canonical bar grid (2m preferred, falls back to 5m), strictly
    chronological.
    """
    from marketdata.models import MarketRecord

    def _go():
        path = []
        for interval in ("2m", "5m"):
            qs = list(
                MarketRecord.objects.filter(
                    index=index, date=session_date, interval=interval
                ).order_by("hour")
            )
            if len(qs) >= 100:
                path = qs
                break
            if len(qs) > len(path):
                path = qs  # keep partial 5m only if nothing better below
        path = (path or [])[:500]
        bars = []
        for b in path:
            bars.append(
                {
                    "t": b.hour.strftime("%H:%M") if b.hour else "",
                    "o": float(b.open), "h": float(b.high), "l": float(b.low), "c": float(b.close),
                }
            )
        return {"index": index, "session_date": str(session_date), "bar_path": bars}

    return _safe(_go, {"index": index, "session_date": str(session_date), "bar_path": []})