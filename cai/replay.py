"""
cai.replay — deterministic counterfactual replay, validation and shadow monitoring.

"What would have happened if this candidate had been applied?" answered over
already-built historical TradeEpisodes only:

* offline, broker-free, query-free — input is the in-memory episode population;
* history is immutable — input dicts are never mutated, nothing is written;
* no look-ahead — a filter may read only entry-time attributes
  (``cai.candidates.ENTRY_DIMENSIONS``), and validation uses only sessions
  AFTER the candidate's discovery cutoff (walk-forward); shadow monitoring uses
  only sessions after shadow started;
* rows carry only the masked ``EP-`` reference, never raw ids.

Validation modes (deterministic from the candidate type)
--------------------------------------------------------
``FILTER``  (``ENTRY_COHORT_EXCLUSION``)
    Question: does excluding the cohort improve the RETAINED trades, and what
    does excluding it cost?  An excluded trade is an *avoided trade*: it keeps
    its original outcome/P&L as evidence and receives NO invented counterfactual
    fill or P&L.  Three cohorts are measured — baseline (all trades), retained,
    excluded — and the verdict is ``cai.validation.filter_verdict`` (the
    existing contract minus the inapplicable trade-count clause).
``ORDINARY`` (parameter / transformation proposals)
    Validated by the existing canonical-engine bridge
    (``cai.validation._deterministic_verdict`` via ValidationRequest).  The
    replay engine has no episode-level mapping for them and reports
    ``NOT_REPLAYABLE``; research candidates are in this group.
"""
from __future__ import annotations

from cai.candidates import ENTRY_DIMENSIONS, TYPE_COHORT_EXCLUSION, cohort_value, pattern_members

REPLAY_VERSION = "cai.replay/2"
DATA_TIER = "episode_replay"
MAX_STORED_ROWS = 200
MODE_FILTER = "FILTER"
MODE_ORDINARY = "ORDINARY"
RUN_METHOD = "WALK_FORWARD"  # cai.models.BacktestValidation.RUN_METHOD_CHOICES

OUT_WIN = "WIN"
OUT_LOSS = "LOSS"
OUT_DWL = "DIRECTION_WIN_LOSS"
NOT_TRADED = "NOT_TRADED"

FILTER_CRITERIA = (
    "cai.validation.filter_verdict on the walk-forward window (sessions after the discovery "
    "cutoff): INCONCLUSIVE if data tiers differ, the filter excluded no trade, the retained "
    "cohort has fewer than CAI_VALIDATION_MIN_TRADES trades, or a metric is unavailable; "
    "VALIDATED if retained accuracy >= baseline accuracy AND retained avg P&L % > baseline; "
    "otherwise REJECTED. The ordinary contract's 'variant trades >= baseline trades' clause "
    "does not apply to a filter; its cost is reported as the excluded cohort."
)


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def validation_mode(candidate) -> str:
    return MODE_FILTER if candidate.get("correction_type") == TYPE_COHORT_EXCLUSION else MODE_ORDINARY


def _order_key(ep, session_dates):
    return (session_dates.get(ep["episode_id"], ""),
            str((ep.get("identity") or {}).get("t_closed") or ""), ep["episode_id"])


def is_replayable(candidate) -> bool:
    change = candidate.get("proposed_change") or {}
    ex = change.get("exclude") or {}
    return (validation_mode(candidate) == MODE_FILTER and candidate.get("replayable") is True
            and change.get("kind") == "ENTRY_FILTER"
            and ex.get("dimension") in ENTRY_DIMENSIONS and ex.get("value") is not None)


def _excluded(candidate, ep) -> bool:
    ex = candidate["proposed_change"]["exclude"]
    return cohort_value(ep, ex["dimension"]) == str(ex["value"])


def _exit_capture(ep):
    """Realised favourable underlying move ÷ underlying MFE (descriptive)."""
    side = ((ep.get("identity") or {}).get("trade_direction") or "").upper()
    move = _f((ep.get("actual") or {}).get("underlying_move_pct"))
    mfe = _f((((ep.get("mfe_mae") or {}).get("underlying") or {}).get("mfe_percent")))
    if side not in ("CE", "PE") or move is None or mfe is None or mfe <= 0:
        return None
    fav = move if side == "CE" else -move
    return fav / mfe


def _actual(ep):
    a = ep.get("actual") or {}
    und = (ep.get("mfe_mae") or {}).get("underlying") or {}
    return {
        "traded": True,
        "outcome": a.get("outcome") or "UNKNOWN",
        "net_pnl": _f(a.get("net_pnl")),
        "pnl_pct": _f(a.get("pnl_pct")),
        "mfe_pct": _f(und.get("mfe_percent")),
        "mae_pct": _f(und.get("mae_percent")),
        "exit_capture": _exit_capture(ep),
        "stale": int(((ep.get("mfe_mae") or {}).get("quality") or {}).get(
            "stale_observation_count") or 0) > 0,
        "synthetic": bool(a.get("is_synthetic")),
        "complete": bool(ep.get("episode_complete")),
    }


def replay_rows(candidate, episodes, session_dates):
    """Per-episode actual vs counterfactual, chronological.  Pure.

    Kept trade: counterfactual == actual.  Excluded trade: an *avoided trade* —
    no counterfactual fill, price or P&L is invented; the original outcome and
    P&L are carried as evidence of what the filter removed.
    """
    ex = candidate["proposed_change"]["exclude"]
    reason = f"{ex['dimension']}={ex['value']}"
    rows = []
    for ep in sorted(episodes, key=lambda e: _order_key(e, session_dates)):
        actual = _actual(ep)
        if _excluded(candidate, ep):
            cf = {"traded": False, "avoided_trade": True, "outcome": NOT_TRADED,
                  "net_pnl": None, "original_outcome": actual["outcome"],
                  "original_pnl": actual["net_pnl"], "exclusion_reason": reason}
            delta = {"net_pnl": None,
                     "note": "avoided trade — no counterfactual P&L exists"}
        else:
            cf = {**actual, "avoided_trade": False}
            delta = {"net_pnl": 0.0}
        rows.append({
            "episode_ref": ep["episode_id"],
            "session": session_dates.get(ep["episode_id"], ""),
            "t_closed": (ep.get("identity") or {}).get("t_closed") or "",
            "actual": actual,
            "counterfactual": cf,
            "delta": delta,
        })
    return rows


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def metrics(results):
    """Metrics over a cohort of ACTUAL trade results (chronological order)."""
    traded = [r for r in results if r.get("traded", True)]
    wins = sum(1 for r in traded if r["outcome"] == OUT_WIN)
    loss = sum(1 for r in traded if r["outcome"] == OUT_LOSS)
    dwl = sum(1 for r in traded if r["outcome"] == OUT_DWL)
    unknown = sum(1 for r in traded if r["outcome"] not in (OUT_WIN, OUT_LOSS, OUT_DWL))
    decided = wins + loss + dwl
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for r in traded:
        if r["net_pnl"] is None:
            continue
        equity += r["net_pnl"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    captures = [r["exit_capture"] for r in traded if r["exit_capture"] is not None]
    return {
        "sample_size": len(traded),
        "total_trades": len(traded),
        "wins": wins,
        "losses": loss + dwl,
        "direction_win_losses": dwl,
        "unknown": unknown,
        "accuracy_pct": round(wins / decided * 100, 1) if decided else None,
        "avg_pnl_pct": _mean([r["pnl_pct"] for r in traded]) if traded else None,
        "net_pnl_total": round(sum(r["net_pnl"] for r in traded if r["net_pnl"] is not None), 2),
        "pnl_unknown_count": sum(1 for r in traded if r["net_pnl"] is None),
        "max_drawdown": round(max_dd, 2),
        "mean_mfe_pct": _mean([r["mfe_pct"] for r in traded]),
        "mean_mae_pct": _mean([r["mae_pct"] for r in traded]),
        "exit_capture_mean": _mean(captures),
        "exit_capture_count": len(captures),
        "stale_count": sum(1 for r in traded if r["stale"]),
        "synthetic_count": sum(1 for r in traded if r["synthetic"]),
        "incomplete_count": sum(1 for r in traded if not r["complete"]),
        "data_quality": DATA_TIER,
    }


def cohorts(rows):
    """Baseline (all), retained (kept) and excluded (avoided) cohorts."""
    baseline = metrics([r["actual"] for r in rows])
    retained = metrics([r["actual"] for r in rows if not r["counterfactual"]["avoided_trade"]])
    excluded = metrics([r["actual"] for r in rows if r["counterfactual"]["avoided_trade"]])
    n = baseline["total_trades"]
    return {
        "baseline_metrics": baseline,
        "retained_metrics": retained,
        "excluded_metrics": excluded,
        "retained_count": retained["total_trades"],
        "excluded_count": excluded["total_trades"],
        "retained_fraction": round(retained["total_trades"] / n, 4) if n else None,
        "excluded_fraction": round(excluded["total_trades"] / n, 4) if n else None,
    }


def _limitations(c):
    base = c["baseline_metrics"]
    out = [
        "Excluded trades are avoided trades: they keep their recorded outcome as evidence "
        "and no counterfactual P&L is invented for them.",
        "Retained trades keep their recorded fills, exits and market path.",
        "No statistical significance is claimed.",
    ]
    if base["unknown"]:
        out.append(f"{base['unknown']} traded episode(s) have UNKNOWN outcome.")
    if base["pnl_unknown_count"]:
        out.append(f"{base['pnl_unknown_count']} traded episode(s) have no recorded P&L.")
    if base["stale_count"] or base["synthetic_count"]:
        out.append(f"{base['stale_count']} stale-path and {base['synthetic_count']} "
                   "synthetic/paper episode(s) in the sample.")
    return out


def _not_replayable():
    return {
        "verdict": "INCONCLUSIVE",
        "result_code": "INSUFFICIENT_EVIDENCE:NOT_REPLAYABLE",
        "reason": "NOT_REPLAYABLE",
        "validation_mode": MODE_ORDINARY,
        "detail": ("No episode-level replay mapping exists for this correction type; parameter "
                   "proposals are validated by the existing canonical-engine bridge."),
        "engine": REPLAY_VERSION,
    }


def evaluate_window(candidate, episodes, session_dates):
    """Filter evaluation over an already-selected episode window.  Pure."""
    from cai.validation import filter_verdict

    rows = replay_rows(candidate, episodes, session_dates)
    c = cohorts(rows)
    verdict, code = filter_verdict(c["baseline_metrics"], c["retained_metrics"], c["excluded_metrics"])
    return rows, c, verdict, code


def validate_candidate(candidate, episodes, session_dates, discovery_cutoff=None):
    """Walk-forward validation: only sessions AFTER the discovery cutoff count."""
    if not is_replayable(candidate):
        return _not_replayable()
    cutoff = discovery_cutoff or (candidate.get("discovery") or {}).get("cutoff_session")
    base = {"validation_mode": MODE_FILTER, "run_method": RUN_METHOD, "criteria": FILTER_CRITERIA,
            "engine": REPLAY_VERSION}
    if not cutoff:
        return {**base, "verdict": "INCONCLUSIVE", "result_code": "INSUFFICIENT_EVIDENCE:NO_DISCOVERY_CUTOFF",
                "reason": "NO_DISCOVERY_CUTOFF"}
    window = [ep for ep in episodes if session_dates.get(ep["episode_id"], "") > str(cutoff)]
    refs = sorted(ep["episode_id"] for ep in window)
    rows, c, verdict, code = evaluate_window(candidate, window, session_dates)
    sessions = sorted({session_dates[ep["episode_id"]] for ep in window})
    return {
        **base,
        "verdict": verdict,
        "result_code": code,
        "reason": code.split(":", 1)[1] if ":" in code else "",
        "discovery_cutoff": str(cutoff),
        "validation_window": {"after": str(cutoff), "sessions": sessions,
                              "first": sessions[0] if sessions else None,
                              "last": sessions[-1] if sessions else None},
        "validation_refs_digest": _refs_digest(refs),
        **c,
        "rows": rows[:MAX_STORED_ROWS],
        "rows_total": len(rows),
        "rows_truncated": len(rows) > MAX_STORED_ROWS,
        "limitations": _limitations(c),
    }


def _refs_digest(refs):
    import hashlib
    import json

    return "WIN-" + hashlib.sha256(json.dumps(refs).encode()).hexdigest()[:12]


def validation_refs_digest(episodes, session_dates, cutoff):
    return _refs_digest(sorted(ep["episode_id"] for ep in episodes
                               if session_dates.get(ep["episode_id"], "") > str(cutoff)))


def monitor_candidate(candidate, episodes, session_dates, since_session, reference=None):
    """Shadow evaluation over episodes in sessions AFTER ``since_session``."""
    forward = [ep for ep in episodes if session_dates.get(ep["episode_id"], "") > str(since_session)]
    base = {"since_session": str(since_session), "forward_episodes": len(forward),
            "engine": REPLAY_VERSION, "criteria": FILTER_CRITERIA, "flags": []}
    if not is_replayable(candidate):
        base.update(verdict="INSUFFICIENT_EVIDENCE", reason="NOT_REPLAYABLE")
        return base
    rows, c, verdict, code = evaluate_window(candidate, forward, session_dates)
    ret, bas, exc = c["retained_metrics"], c["baseline_metrics"], c["excluded_metrics"]
    if verdict == "VALIDATED":
        result = "IMPROVEMENT_OBSERVED"
    elif verdict == "INCONCLUSIVE":
        result = "INSUFFICIENT_EVIDENCE"
    elif (ret.get("avg_pnl_pct") or 0) < (bas.get("avg_pnl_pct") or 0):
        result = "REGRESSION"
    else:
        result = "EXPECTED_IMPROVEMENT_NOT_OBSERVED"

    flags = []
    ref = (reference or {}).get("baseline_metrics") or {}
    if ref.get("total_trades") and bas["total_trades"]:
        if bas["unknown"] / bas["total_trades"] > (ref.get("unknown") or 0) / ref["total_trades"]:
            flags.append("DATA_QUALITY_DEGRADED")
    if (exc.get("avg_pnl_pct") is not None and ret.get("avg_pnl_pct") is not None
            and exc["avg_pnl_pct"] > ret["avg_pnl_pct"]):
        flags.append("EXCLUDED_COHORT_OUTPERFORMED_RETAINED")
    kept = [ep for ep in forward if not _excluded(candidate, ep)]
    types = sorted({r["pattern_type"] for r in candidate.get("source_patterns") or []}
                   or {candidate.get("source_pattern_type", "")})
    persisted = {ep["episode_id"]: ep for t in types for ep in pattern_members(t, kept)}
    if persisted:
        flags.append("SOURCE_PATTERN_PERSISTS")
    base.update(verdict=result, result_code=code, flags=flags,
                expected_effect=candidate.get("expected_effect"),
                source_pattern_in_kept_trades=sorted(persisted), **c,
                rows=rows[:MAX_STORED_ROWS], rows_total=len(rows))
    return base
