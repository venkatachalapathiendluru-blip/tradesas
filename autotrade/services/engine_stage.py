"""Engine stages — what each signal engine is allowed to do.

  SHADOW  signals are saved and graded (on recorded prices), never traded
  PAPER   paper-trades to collect evidence
  LIVE    may place real-money orders — only after the go-live rules hold

Why (2026-10-11 review): 8 engines had 1-24 graded signals each and often
fired on the same contract; direction calls were ~coin-flip. Only TREND and
SCALP had a positive average, so they collect paper evidence; the rest are
shadowed until their own record earns a promotion. No engine reaches real
money on hope: go-live needs a paper record.

Promotion rules (settings may override):
  SHADOW -> PAPER : >= 30 graded signals, average P&L > 0, profit factor >= 1.2
  PAPER  -> LIVE  : >= 60 paper trades (one per signal), net P&L > 0,
                    profit factor >= 1.3, max drawdown <= 40 % of gross profit
Settings: ENGINE_PAPER_DEFAULT (set), ENGINE_STAGE_OVERRIDES ({engine: stage}).

Attribution (C-2, 2026-10-13): a paper trade counts toward an engine only when
its engine is known — named in its own ref (``WAR_ROOM_AUTO:<ENGINE>:<id>``)
or read from its TradeSignal row. A deleted row, a blank or unrecognised
source, or a ref that disagrees with its row is UNKNOWN: excluded from every
engine's record and reported as ``paper["unattributed"]``. It used to default
to TREND — 12 of TREND's 27 paper trades (₹13,259 of ₹14,902) were deleted
signals of unknown engine, feeding the PAPER -> LIVE rule.
"""
from __future__ import annotations

import datetime as _dt
import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

SHADOW, PAPER, LIVE = "SHADOW", "PAPER", "LIVE"
UNKNOWN = "UNKNOWN"   # attribution could not be established — never an engine
PAPER_DEFAULT = {"TREND", "SCALP"}
LOOKBACK_DAYS = 90
PROMOTE_PAPER = {"n": 30, "pf": 1.2}
GO_LIVE = {"n": 60, "pf": 1.3, "max_dd_share": 0.40}
CACHE_TTL = 600


def _profit_factor(values):
    gains = sum(v for v in values if v > 0)
    losses = -sum(v for v in values if v < 0)
    if losses == 0:
        return float("inf") if gains > 0 else 0.0
    return gains / losses


def _signal_record(engine):
    from accounts.models import TradeSignal

    since = timezone.now() - _dt.timedelta(days=LOOKBACK_DAYS)
    pnls = [float(p) for p in TradeSignal.objects.filter(
        strategy_source=engine, generated_at__gte=since,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"], pnl_pct__isnull=False,
    ).exclude(reason__startswith="[DUP-CONTRACT #").values_list("pnl_pct", flat=True)]
    return {"n": len(pnls), "avg": round(sum(pnls) / len(pnls), 2) if pnls else None,
            "pf": round(_profit_factor(pnls), 2) if pnls else None}


def trade_engine(signal_ref, row_source) -> str:
    """Engine of a paper trade, or UNKNOWN — never a guess.

    ``row_source`` is the strategy_source of the ref's TradeSignal row (None
    when the row is gone). An engine named in the ref itself
    (WAR_ROOM_AUTO:<ENGINE>:<id>) was recorded when the trade was placed and
    must agree with the row when both exist.
    """
    ref = str(signal_ref or "")
    row = str(row_source or "").strip().upper() or None
    named = None
    if ref.startswith("WAR_ROOM_AUTO:"):
        parts = ref.split(":")
        named = parts[1].upper() if len(parts) == 3 else None
        if named not in ENGINES:
            return UNKNOWN
    if named and row and named != row:
        return UNKNOWN
    eng = named or row
    return eng if eng in ENGINES else UNKNOWN


def _paper_record(engine):
    """One paper trade per signal (the paper accounts copy each signal);
    trades of unknown engine are excluded and counted as ``unattributed``."""
    from accounts.signal_grading import signal_id_from_ref
    from accounts.models import TradeSignal
    from autotrade.models import AutoTrade

    since = timezone.now() - _dt.timedelta(days=LOOKBACK_DAYS)
    trades = AutoTrade.objects.filter(paper_trade=True, status="CLOSED", created_at__gte=since).order_by("closed_at", "id")
    ids = {}
    for t in trades:
        sid = signal_id_from_ref(t.signal_ref)
        if sid and sid not in ids:
            ids[sid] = t
    src = dict(TradeSignal.objects.filter(id__in=list(ids)).values_list("id", "strategy_source"))
    eng_of = {sid: trade_engine(t.signal_ref, src.get(sid)) for sid, t in ids.items()}
    unattributed = sum(1 for e in eng_of.values() if e == UNKNOWN)
    pnls = [float(t.net_pnl if t.net_pnl is not None else t.pnl or 0)
            for sid, t in ids.items() if eng_of[sid] == engine]
    peak = eq = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    gross = sum(p for p in pnls if p > 0)
    return {"n": len(pnls), "net": round(sum(pnls)), "pf": round(_profit_factor(pnls), 2) if pnls else None,
            "max_dd": round(dd), "dd_share": round(dd / gross, 2) if gross else None,
            "unattributed": unattributed}


def stage_info(engine):
    """{stage, reason, signals, paper, live_ready} for ``engine`` (cached)."""
    eng = (engine or "TREND").upper()
    if eng == UNKNOWN:        # unattributable signal: graded, never traded
        return {"engine": eng, "stage": SHADOW, "live_ready": False, "signals": None, "paper": None,
                "reason": "engine attribution unknown (signal row missing or unreadable) — not traded"}
    overrides = getattr(settings, "ENGINE_STAGE_OVERRIDES", {}) or {}
    paper_default = set(getattr(settings, "ENGINE_PAPER_DEFAULT", PAPER_DEFAULT))
    # v2: records from before the C-2 attribution fix counted unknown trades as TREND
    key = f"engine_stage:v2:{eng}:{overrides.get(eng, '')}:{eng in paper_default}"
    if eng in overrides:      # explicit setting wins — no record lookup needed
        return {"engine": eng, "stage": overrides[eng], "reason": "set in ENGINE_STAGE_OVERRIDES",
                "signals": None, "paper": None, "live_ready": overrides[eng] == LIVE}
    hit = cache.get(key)
    if hit:
        return hit
    try:
        sig, paper = _signal_record(eng), _paper_record(eng)
    except Exception as exc:
        logger.warning("engine stage lookup failed for %s: %s", eng, exc)
        sig, paper = ({"n": 0, "avg": None, "pf": None},
                      {"n": 0, "net": 0, "pf": None, "max_dd": 0, "dd_share": None, "unattributed": None})

    live_ready = (paper["n"] >= GO_LIVE["n"] and paper["net"] > 0 and (paper["pf"] or 0) >= GO_LIVE["pf"]
                  and (paper["dd_share"] is not None and paper["dd_share"] <= GO_LIVE["max_dd_share"]))
    earned_paper = (sig["n"] >= PROMOTE_PAPER["n"] and (sig["avg"] or 0) > 0 and (sig["pf"] or 0) >= PROMOTE_PAPER["pf"])

    if live_ready:
        stage = LIVE
        reason = (f"go-live rules met: {paper['n']} paper trades, net ₹{paper['net']:,}, "
                  f"PF {paper['pf']}, drawdown {int((paper['dd_share'] or 0) * 100)}% of gross profit")
    elif eng in paper_default or earned_paper:
        stage = PAPER
        need = []
        if paper["n"] < GO_LIVE["n"]:
            need.append(f"{GO_LIVE['n'] - paper['n']} more paper trades")
        if paper["n"] and paper["net"] <= 0:
            need.append("positive net P&L")
        if paper["n"] and (paper["pf"] or 0) < GO_LIVE["pf"]:
            need.append(f"profit factor ≥ {GO_LIVE['pf']} (now {paper['pf']})")
        reason = ("paper only — live needs " + ", ".join(need)) if need else "paper only"
        if earned_paper and eng not in paper_default:
            reason = "promoted from shadow by its signal record; " + reason
    else:
        stage = SHADOW
        reason = (f"shadow — {sig['n']}/{PROMOTE_PAPER['n']} graded signals"
                  + (f", avg {sig['avg']:+.1f}%" if sig["avg"] is not None else "")
                  + (f", PF {sig['pf']}" if sig["pf"] is not None else "")
                  + "; needs ≥30 signals, avg > 0 and PF ≥ 1.2 to paper-trade")
    out = {"engine": eng, "stage": stage, "reason": reason, "signals": sig, "paper": paper, "live_ready": live_ready}
    cache.set(key, out, CACHE_TTL)
    return out


def allows(engine, live: bool):
    """(allowed, reason) — paper needs PAPER or LIVE stage; real money needs LIVE."""
    info = stage_info(engine)
    if info["stage"] == SHADOW:
        return False, info["reason"]
    if live and info["stage"] != LIVE:
        return False, "not live-ready — " + info["reason"]
    return True, info["reason"]


ENGINES = ("TREND", "SCALP", "VOLPROFILE", "OCCHAIN", "SMARTMONEY", "NIGHTPLAN", "HARMONICS", "NEWS")
