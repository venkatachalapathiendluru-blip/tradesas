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


def engine_label_from_ref(signal_ref: str) -> str:
    """Human label for the engine that opened a trade, parsed from signal_ref.

    Pure string logic — no DB access, so it is safe in list comprehensions over
    hundreds of trades. Returns "Manual" for an unrecognized or empty ref.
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

    # TradeSignal:<pk> is written only by the TREND executor
    # (accounts/signal_engine.py paper_trade_signal / execute_auto_trade).
    if prefix == "TRADESIGNAL":
        return source_label("TREND")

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
        "pnl_pct", "lot_size", "signal_type",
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
    }
