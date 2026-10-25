"""Signal coverage analytics for the P&L Book.

Answers the question the P&L book could not answer before: *of the signals the
platform fired, how many did this user actually trade, what did the ones they
skipped do, and did the trades they took follow the signal?*

Everything here is derived at read time from two existing tables — no new
model, no migration:

* ``accounts.TradeSignal``  — every signal the engines fired (global, not per
  user; no user FK exists on the model).
* ``autotrade.AutoTrade``   — the user's fills, linked back to a signal through
  the ``signal_ref`` string.

Linkage reuses :func:`trading_assistant.signal_ref.canonical_signal_id`, the
single normalizer that maps every ``signal_ref`` format (``TradeSignal:12``,
``WAR_ROOM_AUTO:SMARTMONEY:12``, bare ``12``) to the numeric ``TradeSignal``
PK. Refs that carry no PK (TERMINAL, OC_ALGO, SIMULATOR, war_room_manual) are
reported as *unlinked*, never guessed at.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

import pytz
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.models import AutoTrade
from trading_assistant.signal_ref import canonical_signal_id

IST = pytz.timezone("Asia/Kolkata")

# Reuse the model's own choices so a new engine shows up here automatically.
_SOURCE_LABELS = dict(TradeSignal.STRATEGY_SOURCE_CHOICES)

# OCCHAIN is written at runtime by secondary_signal_tasks but was never added
# to STRATEGY_SOURCE_CHOICES, so it has no label there — name it here instead of
# leaking "Occhain" into the UI.
_RUNTIME_SOURCE_LABELS = {"OCCHAIN": "Option Chain"}

# Short display names. The model's choices say "Long-Time Signal"/"Short-Term
# Signal" but every other surface in the app (sidebar, daily setup, login page)
# says "Night Plan"/"Trend", and this is the one taxonomy the P&L book, the
# journal and the signal panel all share.
_DISPLAY_LABELS = {
    "TREND": "Trend Signal",
    "SCALP": "Quick Scalp",
    "VOLPROFILE": "Volume Profile",
    "SMARTMONEY": "Smart Money",
    "NIGHTPLAN": "Night Plan",
    "HARMONICS": "Harmonics",
    "OCCHAIN": "Option Chain",
    "NEWS": "News",
    # Signal row deleted or unreadable — never relabelled as TREND (C-2)
    "UNKNOWN": "Unknown engine",
}

_WIN_OUTCOMES = ("WIN_T1", "WIN_T2")
_LOSS_OUTCOMES = ("LOSS",)

OUTCOME_CSS = {
    "WIN_T2": "win2", "WIN_T1": "win1", "LOSS": "loss",
    "EXPIRED": "neut", "PENDING": "active",
}
OUTCOME_LABEL = {
    "WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit", "LOSS": "Loss",
    "EXPIRED": "Expired", "PENDING": "Open",
}


def source_label(source: str) -> str:
    """Short display name for a strategy_source, e.g. NIGHTPLAN -> Night Plan."""
    src = (source or "TREND").strip().upper() or "TREND"
    return (
        _DISPLAY_LABELS.get(src)
        or _SOURCE_LABELS.get(src)
        or _RUNTIME_SOURCE_LABELS.get(src)
        or src.title()
    )


# ── Engine attribution ──────────────────────────────────────────────────────
# Every AutoTrade.signal_ref format, in the order it must be matched. The old
# resolver substring-matched engine names anywhere in the ref and checked
# WAR_ROOM_AUTO last, so `WAR_ROOM_AUTO:OCCHAIN:109` — which names its engine
# in segment 2 — fell through to the generic "Auto Paper" bucket and Option
# Chain never appeared. These formats are parsed, not substring-matched.

_SOURCE_KEYS = set(_SOURCE_LABELS) | set(_RUNTIME_SOURCE_LABELS)

# Refs that carry an engine name in a later segment. Segment 2 for all but
# WAR_ROOM_AUTO, where it is segment 2 as well ("WAR_ROOM_AUTO:<SOURCE>:<pk>").
_SOURCE_SEGMENT = {
    "WAR_ROOM_AUTO": 1,   # 0-based
    "WAR_ROOM_TICKET": 1,
    "WAR_ROOM_MANUAL": 1,
    "OC_ALGO": 1,
}

# Refs that identify the execution surface, not an engine.
_CHANNEL_LABELS = {
    "TERMINAL": "Trade Terminal",
    "0DTE_WAR_ROOM": "0DTE War Room",
    "SIMULATOR": "Simulator",
    "OC_MANUAL": "Option Chain",
    "MANUAL": "Manual",
}


def _norm_source(token: str) -> str:
    """Normalize an engine token to its strategy_source key.

    Option-chain quick-execute passes the *display* label through the ref
    ("OC_ALGO:Vol Profile"), not the enum, so spaces/dashes are stripped before
    matching.
    """
    return (token or "").replace(" ", "").replace("-", "").replace("_", "").upper()


def _pretty(token: str) -> str:
    return (token or "").replace("_", " ").replace("-", " ").strip().title()


_TS_SOURCE_CACHE: dict = {}


def _tradesignal_source(ref: str) -> str:
    """strategy_source of a TradeSignal ref (immutable → memoised). A failed
    lookup is UNKNOWN and not cached; a missing row or blank source is UNKNOWN
    (it used to read as TREND, mislabelling deleted signals' trades — C-2)."""
    hit = _TS_SOURCE_CACHE.get(ref)
    if hit:
        return hit
    try:
        from accounts.models import TradeSignal

        src = (
            TradeSignal.objects.filter(pk=int(ref.split(":", 1)[1]))
            .values_list("strategy_source", flat=True)
            .first()
        )
    except Exception:
        return "UNKNOWN"
    src = _norm_source(src) if str(src or "").strip() else "UNKNOWN"
    if len(_TS_SOURCE_CACHE) < 20000:
        _TS_SOURCE_CACHE[ref] = src
    return src


def engine_label_from_ref(signal_ref: str) -> str:
    """Human label for the engine that opened a trade, parsed from signal_ref.

    String parsing, plus one memoised lookup per TradeSignal ref (its engine is
    on the signal row). Returns "Manual" for an unrecognized or empty ref.
    """
    ref = (signal_ref or "").strip()
    if not ref:
        return "Manual"
    parts = ref.split(":")
    prefix = parts[0].strip().upper()

    # BOT:<deployment_id>:<plugin_name> — the plugin is the real engine name
    if prefix == "BOT":
        return f"Bot · {_pretty(parts[2])}" if len(parts) > 2 else "Bot"

    if prefix == "ALGO":
        return f"Algo · {_pretty(parts[1])}" if len(parts) > 1 else "Algo"

    if prefix == "STRATEGY":
        return f"Deployment #{parts[1]}" if len(parts) > 1 else "Deployment"

    # An explicit engine name in a later segment wins over the surface label.
    seg_idx = _SOURCE_SEGMENT.get(prefix)
    if seg_idx is not None and len(parts) > seg_idx:
        token = _norm_source(parts[seg_idx])
        if token in _SOURCE_KEYS:
            return source_label(token)
        if prefix == "WAR_ROOM_AUTO":
            # Engine segment absent or unknown — this is the auto-paper
            # executor itself, not a named engine.
            return "Auto Paper"
        if prefix == "OC_ALGO":
            return "Option Chain"
        return "War Room Manual" if prefix == "WAR_ROOM_MANUAL" else "Manual"

    if prefix in _CHANNEL_LABELS:
        return _CHANNEL_LABELS[prefix]

    # TradeSignal:<pk> is written by the TREND executor AND by the opt-in
    # multi-strategy dispatch (services/signal_sources.dispatch_opted_in_signal),
    # so the engine must come from the signal row. Assuming TREND labelled
    # VOLPROFILE/SCALP losses "Trend Signal" on the positions page (2026-10-07).
    if prefix == "TRADESIGNAL":
        return source_label(_tradesignal_source(ref))

    if prefix == "SIGNAL":
        # Celery executor fallback, ref written without a pk — engine unknown.
        return "Manual"

    return "Manual"


def assign_engine_labels(trades) -> None:
    """Set ``trade.engine_label`` on each row, bucketed in first-seen order."""
    buckets = {}
    for t in trades:
        label = engine_label_from_ref(getattr(t, "signal_ref", ""))
        try:
            t.engine_label = label
        except Exception:
            continue
        buckets.setdefault(label, []).append(t)
    return buckets



def _entry_mid(sig) -> Optional[float]:
    """Mid of the signal's entry band. Accepts a model instance or a dict row."""
    get = sig.get if isinstance(sig, dict) else (lambda k: getattr(sig, k, None))
    lo, hi = get("entry_lo"), get("entry_hi")
    if lo and hi:
        return (float(lo) + float(hi)) / 2.0
    if lo or hi:
        return float(lo or hi)
    return None


def _pct(value) -> Optional[float]:
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _index_list(raw: str) -> List[str]:
    parts = [p.strip().upper() for p in str(raw or "").replace(";", ",").split(",")]
    parts = [p for p in parts if p in ("NIFTY", "SENSEX", "BANKNIFTY")]
    return parts or ["NIFTY", "SENSEX", "BANKNIFTY"]


def get_signal_coverage(
    user,
    paper_mode: bool = True,
    days: int = 30,
    indices: str = "",
    recent_limit: int = 12,
) -> Dict[str, Any]:
    """Signals fired vs signals traded, per engine, plus signal fidelity."""
    cutoff = timezone.now() - dt.timedelta(days=days)
    idxs = _index_list(indices)

    signals = TradeSignal.objects.filter(
        generated_at__gte=cutoff,
        index__in=idxs,
        direction__in=["CE", "PE"],
    )
    fired = signals.count()
    if not fired:
        return {
            "days": days, "fired": 0, "executed": 0, "unlinked": 0,
            "missed": 0, "missed_wins": 0, "missed_upside": 0.0,
            "coverage_pct": 0.0, "captured": 0.0, "fired_wins": 0,
            "fired_win_rate": 0.0, "fidelity_total": 0, "fidelity_ok": 0,
            "fidelity_bad": 0, "contradictions": [], "engines": [],
            "recent": [], "indexes": idxs,
        }

    # Signal-side aggregate: the denominator for coverage.
    agg = signals.aggregate(
        wins=Count("id", filter=Q(outcome__in=_WIN_OUTCOMES)),
        losses=Count("id", filter=Q(outcome__in=_LOSS_OUTCOMES)),
        expired=Count("id", filter=Q(outcome="EXPIRED")),
        pending=Count("id", filter=Q(outcome="PENDING")),
    )
    fired_wins = agg["wins"] or 0
    resolved = fired_wins + (agg["losses"] or 0)
    fired_win_rate = _pct(fired_wins / resolved * 100) if resolved else 0.0

    # Per-engine denominators in SQL; executed counts are joined in Python
    # because the link lives in a free-text column.
    by_source = {
        row["strategy_source"]: row
        for row in signals.values("strategy_source").annotate(
            fired=Count("id"),
            wins=Count("id", filter=Q(outcome__in=_WIN_OUTCOMES)),
            losses=Count("id", filter=Q(outcome__in=_LOSS_OUTCOMES)),
            expired=Count("id", filter=Q(outcome="EXPIRED")),
            pending=Count("id", filter=Q(outcome="PENDING")),
        )
    }

    # User's trades in the same window. Real model instances so
    # net_pnl_value() applies the same charge/legacy fallback as the rest of
    # the book — a dict would silently read NULL net_pnl as zero.
    trades = list(
        AutoTrade.objects.filter(
            user=user, paper_trade=paper_mode, created_at__gte=cutoff
        ).exclude(signal_ref="")
    )

    fired_ids: Dict[int, Any] = {}
    for row in signals.values(
        "id", "strategy_source", "generated_at", "index", "direction", "strike",
        "entry_lo", "entry_hi", "target1", "target2", "stop_loss", "outcome",
        "pnl_pct", "lot_size", "signal_type", "confidence",
    ):
        fired_ids[row["id"]] = row

    executed_ids: set = set()
    unlinked = 0
    captured = 0.0
    exec_by_source: Dict[str, Dict[str, Any]] = {}
    fidelity_rows: List[Dict[str, Any]] = []

    for t in trades:
        canon = canonical_signal_id(t)
        sig = fired_ids.get(int(canon)) if canon and canon.isdigit() else None
        if sig is None:
            unlinked += 1
            continue
        executed_ids.add(sig["id"])
        src = sig["strategy_source"] or "TREND"
        bucket = exec_by_source.setdefault(
            src, {"executed": 0, "wins": 0, "losses": 0, "pnl": 0.0, "pnl_n": 0}
        )
        bucket["executed"] += 1
        if t.status == "CLOSED":
            net = float(t.net_pnl_value() or 0)
            bucket["pnl"] += net
            bucket["pnl_n"] += 1
            if net > 0:
                bucket["wins"] += 1
            elif net < 0:
                bucket["losses"] += 1
            captured += net

            # Fidelity: did the trade follow the signal it came from?
            outcome = sig["outcome"]
            if outcome in _WIN_OUTCOMES or outcome in _LOSS_OUTCOMES:
                agree = (net > 0) if outcome in _WIN_OUTCOMES else (net < 0)
                fidelity_rows.append({
                    "trade_id": t.id,
                    "signal_id": sig["id"],
                    "index": sig["index"],
                    "source": src,
                    "source_label": source_label(src),
                    "direction": sig["direction"],
                    "strike": sig["strike"],
                    "outcome": outcome,
                    "outcome_label": OUTCOME_LABEL.get(outcome, outcome),
                    "outcome_css": OUTCOME_CSS.get(outcome, "neut"),
                    "trade_pnl": round(net, 2),
                    # Django has no abs filter, so the signed display string is
                    # built here. Plain :.0f keeps it consistent with the rest
                    # of the book, which does not group thousands.
                    "trade_pnl_txt": ("+₹%.0f" % net) if net > 0 else ("−₹%.0f" % abs(net)),
                    "signal_pnl_pct": _pct(sig["pnl_pct"]),
                    "agrees": agree,
                })

    executed = len(executed_ids)
    missed_ids = set(fired_ids) - executed_ids
    missed = len(missed_ids)

    # What the skipped signals did — the honest "missed" number, valued on the
    # signal's own entry band and lot size, since we never held the option.
    missed_wins = 0
    missed_upside = 0.0
    for sid in missed_ids:
        sig = fired_ids[sid]
        if sig["outcome"] not in _WIN_OUTCOMES:
            continue
        missed_wins += 1
        mid = _entry_mid(sig)
        lot = sig["lot_size"]
        if not mid or not lot:
            continue
        missed_upside += mid * float(lot) * (float(sig["pnl_pct"] or 0) / 100.0)

    skip_reasons = _skip_reason_breakdown(
        user, paper_mode, [fired_ids[sid] for sid in missed_ids], cutoff
    )

    engines = []
    for src, row in by_source.items():
        ex = exec_by_source.get(src, {})
        ex_n = ex.get("executed", 0)
        eng_wins = row["wins"] or 0
        eng_losses = row["losses"] or 0
        eng_resolved = eng_wins + eng_losses
        engines.append({
            "source": src,
            "label": source_label(src),
            "fired": row["fired"],
            "executed": ex_n,
            "missed": max(row["fired"] - ex_n, 0),
            "coverage_pct": _pct(ex_n / row["fired"] * 100) if row["fired"] else 0.0,
            "wins": eng_wins,
            "losses": eng_losses,
            "expired": row["expired"] or 0,
            "pending": row["pending"] or 0,
            "win_rate": _pct(eng_wins / eng_resolved * 100) if eng_resolved else 0.0,
            "realized": round(ex.get("pnl", 0.0), 2),
            "realized_n": ex.get("pnl_n", 0),
        })
    engines.sort(key=lambda e: (-e["fired"], e["label"]))

    bad = [r for r in fidelity_rows if not r["agrees"]]
    bad.sort(key=lambda r: -abs(r["trade_pnl"]))

    recent = []
    for row in sorted(fired_ids.values(), key=lambda r: r["generated_at"], reverse=True)[:recent_limit]:
        recent.append({
            "id": row["id"],
            "generated_at": row["generated_at"],
            "index": row["index"],
            "direction": row["direction"],
            "strike": row["strike"],
            "source": row["strategy_source"] or "TREND",
            "source_label": source_label(row["strategy_source"]),
            "outcome": row["outcome"],
            "outcome_label": OUTCOME_LABEL.get(row["outcome"], row["outcome"] or "Open"),
            "outcome_css": OUTCOME_CSS.get(row["outcome"], "active"),
            "pnl_pct": _pct(row["pnl_pct"]),
            "executed": row["id"] in executed_ids,
        })

    return {
        "days": days,
        "indexes": idxs,
        "fired": fired,
        "executed": executed,
        "unlinked": unlinked,
        "missed": missed,
        "missed_wins": missed_wins,
        "missed_upside": round(missed_upside, 0),
        "coverage_pct": _pct(executed / fired * 100),
        "captured": round(captured, 0),
        "fired_wins": fired_wins,
        "fired_win_rate": fired_win_rate,
        "fidelity_total": len(fidelity_rows),
        "fidelity_ok": len(fidelity_rows) - len(bad),
        "fidelity_bad": len(bad),
        "contradictions": bad[:5],
        "engines": engines,
        "recent": recent,
        "skip_reasons": skip_reasons,
    }


# ── Why a fired signal was not traded (per user) ─────────────────────────────
SKIP_ENGINE = "Engine not selected in your Trader Profile"
SKIP_CONFIDENCE = "Below your minimum confidence"
SKIP_DUPLICATE = "Same contract already traded that day"
SKIP_MAX_OPEN = "Max open trades reached at that moment"
SKIP_MARKET_GATE = "Blocked by a live check (quote, chase guard, risk gate)"


def _skip_reason_breakdown(user, paper_mode, missed_rows, cutoff) -> List[Dict[str, Any]]:
    """Explain the user's missed signals with the SAME rules the fan-outs use,
    rebuilt from stored data: engine selection, min confidence, same-contract
    dedupe and open-position count at signal time. Whatever those rules do
    not explain was stopped by a market-time check (stale/unverified quote,
    chase guard, IV/event blackout, kill switch, loss limit) that leaves no
    stored row — reported as one bucket, never guessed further.
    Uses the user's CURRENT settings, which may differ from past ones."""
    from autotrade.models import AutoTradeProfile

    profile = AutoTradeProfile.objects.filter(user=user).first()
    if profile is None or not missed_rows:
        return []
    sources = set(profile.source_list())
    max_open = int(profile.max_open_trades or 0)
    trades = list(
        AutoTrade.objects.filter(
            user=user, paper_trade=paper_mode, created_at__gte=cutoff - dt.timedelta(days=1)
        ).values("index", "strike", "option_type", "created_at", "closed_at")
    )
    buckets: Dict[str, Dict[str, Any]] = {}
    for sig in missed_rows:
        g = sig["generated_at"]
        src = (sig["strategy_source"] or "TREND").upper()
        if src not in sources:
            reason = SKIP_ENGINE
        elif profile.min_confidence == "HIGH" and (sig.get("confidence") or "").upper() != "HIGH":
            reason = SKIP_CONFIDENCE
        elif any(
            t["index"] == sig["index"] and t["strike"] == sig["strike"]
            and t["option_type"] == sig["direction"] and t["created_at"] <= g
            and t["created_at"].astimezone(IST).date() == g.astimezone(IST).date()
            for t in trades
        ):
            reason = SKIP_DUPLICATE
        elif max_open and sum(
            1 for t in trades
            if t["created_at"] <= g and (t["closed_at"] is None or t["closed_at"] > g)
        ) >= max_open:
            reason = SKIP_MAX_OPEN
        else:
            reason = SKIP_MARKET_GATE
        b = buckets.setdefault(reason, {"reason": reason, "count": 0, "wins": 0})
        b["count"] += 1
        if sig["outcome"] in _WIN_OUTCOMES:
            b["wins"] += 1
    return sorted(buckets.values(), key=lambda b: -b["count"])


# ── Signal performance: money in / money out per signal and per engine ──────
def get_signal_performance(user, paper_mode: bool = True, days: int = 30, limit: int = 25) -> Dict[str, Any]:
    """For each closed trade: the signal behind it (engine, time, the
    signal's own result) and the trade's money — invested (entry × qty),
    received (invested + realised P&L, a T1 half included) and P&L.
    Rolled up per engine. Engine comes from the LINKED signal's
    strategy_source (non-TREND engines also write TradeSignal refs now);
    trades without a signal (manual, option chain, bots) fall back to the
    ref label."""
    cutoff = timezone.now() - dt.timedelta(days=days)
    trades = list(
        AutoTrade.objects.filter(
            user=user, paper_trade=paper_mode, status="CLOSED", closed_at__gte=cutoff
        ).order_by("-created_at")
    )
    sig_ids = {}
    for t in trades:
        canon = canonical_signal_id(t)
        if canon and str(canon).isdigit():
            sig_ids[t.pk] = int(canon)
    signals = {
        s["id"]: s
        for s in TradeSignal.objects.filter(id__in=set(sig_ids.values())).values(
            "id", "generated_at", "strategy_source", "outcome", "pnl_pct", "confidence"
        )
    }

    rows: List[Dict[str, Any]] = []
    engines: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        sig = signals.get(sig_ids.get(t.pk))
        engine = source_label(sig["strategy_source"]) if sig else engine_label_from_ref(t.signal_ref)
        invested = round(float(t.entry_price or 0) * (t.quantity or 0), 2)
        pnl = round(float(t.pnl or 0), 2)
        received = round(invested + pnl, 2)
        sig_time = sig["generated_at"].astimezone(IST) if sig else None
        rows.append({
            "trade_id": t.id,
            "engine": engine,
            "contract": f"{t.index} {t.strike} {t.option_type}",
            "signal_time": sig_time.strftime("%d %b %H:%M") if sig_time else "—",
            "signal_result": OUTCOME_LABEL.get(sig["outcome"], sig["outcome"]) if sig else "No signal",
            "signal_css": OUTCOME_CSS.get(sig["outcome"], "neut") if sig else "neut",
            "signal_pnl_pct": _pct(sig["pnl_pct"]) if sig else None,
            "entry_time": t.created_at.astimezone(IST).strftime("%d %b %H:%M") if t.created_at else "—",
            "exit_time": t.closed_at.astimezone(IST).strftime("%d %b %H:%M") if t.closed_at else "—",
            "exit_reason": t.exit_reason or "",
            "invested": invested,
            "received": received,
            "pnl": pnl,
            "pnl_pct": _pct(pnl / invested * 100) if invested else None,
        })
        e = engines.setdefault(engine, {"engine": engine, "trades": 0, "wins": 0, "losses": 0,
                                        "invested": 0.0, "received": 0.0, "pnl": 0.0})
        e["trades"] += 1
        e["invested"] += invested
        e["received"] += received
        e["pnl"] += pnl
        if pnl > 0:
            e["wins"] += 1
        elif pnl < 0:
            e["losses"] += 1
    eng_list = []
    for e in engines.values():
        decided = e["wins"] + e["losses"]
        e["win_rate"] = _pct(e["wins"] / decided * 100) if decided else 0.0
        e["return_pct"] = _pct(e["pnl"] / e["invested"] * 100) if e["invested"] else None
        for k in ("invested", "received", "pnl"):
            e[k] = round(e[k], 2)
        eng_list.append(e)
    eng_list.sort(key=lambda e: -e["pnl"])
    totals = {
        "trades": len(rows),
        "invested": round(sum(r["invested"] for r in rows), 2),
        "received": round(sum(r["received"] for r in rows), 2),
        "pnl": round(sum(r["pnl"] for r in rows), 2),
    }
    totals["return_pct"] = _pct(totals["pnl"] / totals["invested"] * 100) if totals["invested"] else None
    return {"days": days, "engines": eng_list, "rows": rows[:limit], "totals": totals}
