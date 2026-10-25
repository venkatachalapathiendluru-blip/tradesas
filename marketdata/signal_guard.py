"""
Signal Guard — reliability, validation, and audit layer for TradeAssist.

Wraps the existing signal engine output with:
  FIX 1  — Signal generation guard (block on missing core data)
  FIX 2  — Data completeness validator (% score per field)
  FIX 3  — Confidence tier filter (< 20 → NO_EDGE / WAIT)
  FIX 4  — Contradiction engine (bull/bear gap < threshold → SIDEWAYS)
  FIX 5  — Expiry day protection (DTE=0 requires confirmation)
  FIX 6  — Max pain proximity adjustment (spot near max_pain → reduce conf)
  FIX 7  — Cache health monitor (Fresh / Stale / Missing per source)
  FIX 8  — Signal audit log (append-only, rotation-safe)
  FIX 9  — Dead zone prevention (score gap < threshold → NO TRADE)
  FIX 10 — Reliability score gate (must meet both conf + reliability bars)

CONTRACT:
  - This module never modifies existing signal calculation logic.
  - It only ADDS metadata fields to the signal dict and may
    override `trade_permission` to "WAIT" when safety criteria fail.
  - All existing field values pass through unchanged unless explicitly
    blocked (trade_permission → WAIT). Callers can inspect
    `guard_status` to distinguish a guard-blocked WAIT from an
    engine-calculated WAIT.
  - No new Django models — audit uses a rotating log file only.
  - Debug logging is controlled via the DEBUG_SIGNAL_GUARD setting.
"""

from __future__ import annotations

import logging
import time
import datetime as dt
from typing import Any, Optional

logger = logging.getLogger("signal_guard")

# ── Toggleable debug logging ──────────────────────────────────────────────────
try:
    from django.conf import settings as _djsettings

    _DEBUG = getattr(_djsettings, "DEBUG_SIGNAL_GUARD", False)
except Exception:
    _DEBUG = False


# ─────────────────────────────────────────────────────────────────────────────
# Constants (tune here, never buried in code)
# ─────────────────────────────────────────────────────────────────────────────

# FIX 3: Confidence tiers
CONF_NO_EDGE = 20  # below this → never show BUY CE/PE
CONF_WATCHLIST = 40  # 20-40 → watchlist label
CONF_MODERATE = 60  # 40-60 → moderate
CONF_STRONG = 80  # 60-80 → strong
# above CONF_STRONG → HIGH CONVICTION

# FIX 4 & 9: Dead zone — minimum score gap between bull and bear count
# Only block when counts are exactly equal (gap=0 = complete stalemate).
# A gap of 1 with reasonable confidence is still a tradeable lean.
SCORE_DEAD_ZONE = 1  # block only when |bull - bear| < 1 (i.e. gap == 0)

# FIX 5: Expiry day minimum confidence
EXPIRY_MIN_CONF = 60  # on DTE=0 pre-market, require >= 60% engine confidence

# FIX 6: Max pain proximity
MAX_PAIN_PIN_THRESHOLD = 50  # points; within this → expiry pinning likely
MAX_PAIN_CONF_PENALTY = 12  # confidence reduction when near max pain

# FIX 10: Reliability gates — BOTH must be met to allow BUY_CE/BUY_PE
RELIABILITY_MIN_CONF = 40  # engine confidence % (existing threshold)
RELIABILITY_MIN_DATA = 60  # data completeness % required (atm LTP + pcr + vix + spot)

# FIX 7: Cache staleness thresholds (seconds)
CACHE_FRESH_TTL = 90  # < 90s → FRESH
CACHE_STALE_TTL = 300  # 90-300s → STALE; > 300s → MISSING / DEAD

# FIX 8: Audit log path
import os as _os

_AUDIT_LOG_PATH = _os.path.join(
    _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
    "logs",
    "signal_audit.log",
)


# ─────────────────────────────────────────────────────────────────────────────
# FIX 2: Data Completeness Validator
# ─────────────────────────────────────────────────────────────────────────────

_REQUIRED_FIELDS = {
    "spot": ("Spot price", True),  # (label, required)
    "pcr": ("PCR", True),
    "vix": ("VIX", True),
    "max_pain": ("Max Pain", True),
    "atm_ce_ltp": ("ATM CE LTP", True),
    "atm_pe_ltp": ("ATM PE LTP", True),
}
_OPTIONAL_FIELDS = {
    "oi_data": ("OI Data", False),  # PCR+max_pain already encode OI; raw chain optional
    "gift_nifty": ("GIFT Nifty", False),
    "global_cues": ("Global Cues", False),
    "fii_flow": ("FII Flow", False),
    "pivot": ("Pivot", False),
}


def validate_signal_completeness(inputs: dict) -> dict:
    """
    FIX 2 — Score how complete the input data is.

    Returns:
        {
            "pct":     int (0-100),
            "status":  "COMPLETE" | "PARTIAL" | "INSUFFICIENT",
            "missing_required": [...field names...],
            "missing_optional": [...field names...],
            "detail":  {field: "present"|"missing"}
        }
    """
    required_present = 0
    optional_present = 0
    missing_req: list[str] = []
    missing_opt: list[str] = []
    detail: dict[str, str] = {}

    for key, (label, _) in _REQUIRED_FIELDS.items():
        val = inputs.get(key)
        present = bool(val) and val != 0 and val != [] and val != {}
        detail[label] = "present" if present else "missing"
        if present:
            required_present += 1
        else:
            missing_req.append(label)

    for key, (label, _) in _OPTIONAL_FIELDS.items():
        val = inputs.get(key)
        present = bool(val) and val != 0 and val != [] and val != {}
        detail[label] = "present" if present else "missing"
        if present:
            optional_present += 1
        else:
            missing_opt.append(label)

    total_req = len(_REQUIRED_FIELDS)
    total_opt = len(_OPTIONAL_FIELDS)

    # Required fields = 80% weight, optional = 20%
    req_score = (required_present / total_req) * 80 if total_req else 0
    opt_score = (optional_present / total_opt) * 20 if total_opt else 0
    pct = round(req_score + opt_score)

    if required_present == total_req:
        status = "COMPLETE"
    elif required_present >= total_req - 2:
        status = "PARTIAL"
    else:
        status = "INSUFFICIENT"

    if _DEBUG:
        logger.debug(
            "SIGNAL_INPUTS completeness=%d%% [req %d/%d opt %d/%d] missing_req=%s",
            pct,
            required_present,
            total_req,
            optional_present,
            total_opt,
            missing_req,
        )

    return {
        "pct": pct,
        "status": status,
        "missing_required": missing_req,
        "missing_optional": missing_opt,
        "detail": detail,
    }


# ─────────────────────────────────────────────────────────────────────────────
# FIX 3: Confidence Tier
# ─────────────────────────────────────────────────────────────────────────────


def confidence_tier(conf_pct: float) -> str:
    """Return human label for confidence level."""
    if conf_pct >= CONF_STRONG:
        return "HIGH_CONVICTION"
    if conf_pct >= CONF_MODERATE:
        return "STRONG"
    if conf_pct >= CONF_WATCHLIST:
        return "MODERATE"
    if conf_pct >= CONF_NO_EDGE:
        return "WATCHLIST"
    return "NO_EDGE"


# ─────────────────────────────────────────────────────────────────────────────
# FIX 7: Cache Health Monitor
# ─────────────────────────────────────────────────────────────────────────────


def check_cache_health(index: str) -> dict[str, Any]:
    """
    FIX 7 — Check freshness of all data sources.

    Returns dict keyed by source name → {"status": "FRESH"|"STALE"|"MISSING", "age_s": int|None}
    """
    health: dict[str, Any] = {}
    now = time.time()

    def _age(ts) -> Optional[int]:
        if ts is None:
            return None
        try:
            return int(now - float(ts))
        except Exception:
            return None

    def _classify(age_s: Optional[int]) -> str:
        if age_s is None:
            return "MISSING"
        if age_s <= CACHE_FRESH_TTL:
            return "FRESH"
        if age_s <= CACHE_STALE_TTL:
            return "STALE"
        return "MISSING"

    try:
        from optionchain.data_cache import get as _dc_get

        dc = _dc_get(index) or {}
        ts = dc.get("ts")
        age = _age(ts)
        health["option_chain"] = {
            "status": _classify(age),
            "age_s": age,
            "label": "Option Chain",
        }
        health["spot"] = {
            "status": "FRESH" if dc.get("spot") else "MISSING",
            "age_s": age,
            "label": "Spot Price",
        }
        health["pcr"] = {
            "status": "FRESH" if dc.get("pcr") else "MISSING",
            "age_s": age,
            "label": "PCR",
        }
        health["oi"] = {
            "status": "FRESH" if dc.get("atm_ce") else "MISSING",
            "age_s": age,
            "label": "OI Data",
        }
        # VIX has its own provenance (optionchain/vix.py): report ITS age and
        # status, not the chain cache's — the chain can be fresh while VIX is not.
        from optionchain import vix as _vixmod

        _vf = _vixmod.display_fields(_vixmod.from_payload(dc))
        health["vix"] = {
            "status": {"available": "FRESH", "stale": "STALE"}.get(_vf["vix_status"], "MISSING"),
            "age_s": _vf["vix_age_s"],
            "label": "VIX",
            "source": _vf["vix_source"],
        }
        health["max_pain"] = {
            "status": "FRESH" if dc.get("max_pain") else "MISSING",
            "age_s": age,
            "label": "Max Pain",
        }
    except Exception:
        for k in ("option_chain", "spot", "pcr", "oi", "vix", "max_pain"):
            health[k] = {
                "status": "MISSING",
                "age_s": None,
                "label": k.replace("_", " ").title(),
            }

    try:
        from django.core.cache import cache as _djcache

        gift = _djcache.get("gift_nifty_live_v3")
        health["gift_nifty"] = {
            "status": "FRESH" if gift and gift.get("price") else "MISSING",
            "age_s": None,
            "label": "GIFT Nifty",
        }
        gm = _djcache.get("global_markets_v4")
        health["global_cues"] = {
            "status": "FRESH" if gm else "MISSING",
            "age_s": None,
            "label": "Global Cues",
        }
    except Exception:
        health["gift_nifty"] = {
            "status": "MISSING",
            "age_s": None,
            "label": "GIFT Nifty",
        }
        health["global_cues"] = {
            "status": "MISSING",
            "age_s": None,
            "label": "Global Cues",
        }

    # Summary
    statuses = [v["status"] for v in health.values()]
    if all(s == "FRESH" for s in statuses):
        overall = "HEALTHY"
    elif statuses.count("MISSING") >= 3:
        overall = "DEGRADED"
    else:
        overall = "PARTIAL"

    health["overall"] = overall
    return health


# ─────────────────────────────────────────────────────────────────────────────
# FIX 8: Signal Audit Log
# ─────────────────────────────────────────────────────────────────────────────


def log_signal_audit(
    index: str,
    signal: dict,
    inputs: dict,
    guard_result: dict,
) -> None:
    """
    FIX 8 — Write one audit record per signal evaluation.
    Tab-separated. Survives log rotation (append-only).
    No database writes — pure file I/O.
    """
    try:
        _os.makedirs(_os.path.dirname(_AUDIT_LOG_PATH), exist_ok=True)
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = "\t".join(
            [
                ts,
                index,
                str(inputs.get("spot", "?")),
                signal.get("direction", "?"),
                signal.get("trade_permission", "?"),
                str(signal.get("confidence", "?")),
                str(signal.get("bull_score", "?")),
                str(signal.get("bear_score", "?")),
                str(inputs.get("pcr", "?")),
                str(inputs.get("vix", "?")),
                str(inputs.get("max_pain", "?")),
                str(inputs.get("gift_nifty", "?")),
                guard_result.get("status", "?"),
                guard_result.get("reason", ""),
                str(guard_result.get("data_completeness", "?")),
                str(guard_result.get("data_reliability", "?")),
            ]
        )
        with open(_AUDIT_LOG_PATH, "a", encoding="utf-8") as _f:
            _f.write(row + "\n")
    except Exception as exc:
        logger.debug("Audit log write failed: %s", exc)


# ─────────────────────────────────────────────────────────────────────────────
# Core guard — apply all FIX rules
# ─────────────────────────────────────────────────────────────────────────────


def apply_signal_guard(
    signal: dict,
    inputs: dict,
    index: str = "",
    dte: int = 7,
    is_premarket: bool = False,
) -> dict:
    """
    Apply all guard rules to a signal dict and return an augmented copy.

    Args:
        signal:       Output dict from compute_master_signal / generate_trade_signal_for_index
        inputs:       Raw market inputs (spot, pcr, vix, max_pain, atm_ce_ltp, atm_pe_ltp,
                      oi_data, gift_nifty, global_cues, fii_flow, pivot)
        index:        "NIFTY" | "SENSEX" | "BANKNIFTY"
        dte:          Days to expiry
        is_premarket: True when called before 9:15 AM IST

    Returns:
        signal dict with guard metadata added:
          guard_status        "PASS" | "BLOCKED" | "DEGRADED"
          guard_reason        str explaining any block/degradation
          confidence_tier     "NO_EDGE" | "WATCHLIST" | "MODERATE" | "STRONG" | "HIGH_CONVICTION"
          data_completeness   int 0-100
          data_reliability    int 0-100
          cache_health        dict (see check_cache_health)
          score_gap           int (|bull_count - bear_count|)

        If BLOCKED:
          trade_permission is overridden to "WAIT"
          direction is overridden to "NEUTRAL"
    """
    out = dict(signal)  # shallow copy — never mutate caller's dict

    # ── Core signal values ─────────────────────────────────────────────────
    trade_perm = out.get("trade_permission", "WAIT")
    conf = float(out.get("confidence", 0) or out.get("conf_pct", 0) or 0)
    direction = out.get("direction", "NEUTRAL")
    bull_cnt = int(out.get("bull_score", 0) or 0)
    bear_cnt = int(out.get("bear_score", 0) or 0)
    net_score = int(out.get("net_score", 0) or 0)

    spot = float(inputs.get("spot", 0) or 0)
    max_pain = float(inputs.get("max_pain", 0) or 0)

    block_reasons: list[str] = []
    degrade_reasons: list[str] = []
    guard_blocked = False

    # ── FIX 1: Signal generation guard ────────────────────────────────────
    # Block if core signal data is missing (direction/confidence/score all zero/None)
    _has_direction = bool(trade_perm and trade_perm != "WAIT")
    _has_confidence = conf > 0
    _has_score = bool(net_score != 0 or bull_cnt > 0 or bear_cnt > 0)

    if not _has_confidence and not _has_score:
        block_reasons.append(
            "INSUFFICIENT_DATA: engine returned no confidence or score — data not ready"
        )
        guard_blocked = True

    if _DEBUG:
        logger.debug(
            "SIGNAL_DECISION [%s] dir=%s perm=%s conf=%.1f bull=%d bear=%d net=%d",
            index,
            direction,
            trade_perm,
            conf,
            bull_cnt,
            bear_cnt,
            net_score,
        )

    # ── FIX 2: Data completeness ───────────────────────────────────────────
    completeness = validate_signal_completeness(inputs)
    comp_pct = completeness["pct"]

    if _DEBUG:
        logger.debug(
            "RELIABILITY_CALCULATION [%s] completeness=%d%% status=%s missing_req=%s",
            index,
            comp_pct,
            completeness["status"],
            completeness["missing_required"],
        )

    # ── FIX 7: Cache health ────────────────────────────────────────────────
    cache_health = check_cache_health(index)

    # ── FIX 3: Confidence tier — hard block below NO_EDGE threshold ───────
    tier = confidence_tier(conf)
    if conf < CONF_NO_EDGE and trade_perm in ("BUY_CE", "BUY_PE"):
        block_reasons.append(
            f"NO_EDGE: confidence {conf:.0f}% below minimum {CONF_NO_EDGE}% — "
            "signal too weak to risk capital"
        )
        guard_blocked = True

    # ── FIX 4 & 9: Dead zone / contradiction engine ────────────────────────
    score_gap = abs(bull_cnt - bear_cnt)
    # Only apply the dead-zone block when the signal actually carries a
    # directional bull/bear tally. Signals that arrive without directional
    # scores (e.g. a fallback/derived setup) must not be blocked merely
    # because both defaulted to 0 → a "0-gap" that is not a real stalemate.
    _has_directional_tally = "bull_score" in out or "bear_score" in out
    if trade_perm in ("BUY_CE", "BUY_PE") and _has_directional_tally and score_gap < SCORE_DEAD_ZONE:
        block_reasons.append(
            f"NO_DIRECTIONAL_EDGE: bull_count={bull_cnt} bear_count={bear_cnt} "
            f"gap={score_gap} < dead_zone={SCORE_DEAD_ZONE} — "
            "signals too balanced, no clear side has conviction"
        )
        guard_blocked = True

    if _DEBUG:
        logger.debug(
            "CONFIDENCE_CALCULATION [%s] conf=%.1f tier=%s score_gap=%d",
            index,
            conf,
            tier,
            score_gap,
        )

    # ── FIX 5: Expiry day protection ───────────────────────────────────────
    if dte == 0 and is_premarket and trade_perm in ("BUY_CE", "BUY_PE"):
        # On expiry day pre-market: only allow if engine confidence is high
        if conf < EXPIRY_MIN_CONF:
            block_reasons.append(
                f"EXPIRY_DAY_PROTECTION: DTE=0 pre-market, confidence {conf:.0f}% "
                f"< required {EXPIRY_MIN_CONF}% — wait for 9:15 AM price action, "
                "volume, and direction confirmation before entering"
            )
            guard_blocked = True

    # ── FIX 6: Max pain proximity adjustment ──────────────────────────────
    _max_pain_adjusted_conf = conf
    if spot and max_pain and trade_perm in ("BUY_CE", "BUY_PE"):
        _mp_dist = abs(spot - max_pain)
        if _mp_dist < MAX_PAIN_PIN_THRESHOLD:
            _max_pain_adjusted_conf = max(0, conf - MAX_PAIN_CONF_PENALTY)
            degrade_reasons.append(
                f"MAX_PAIN_PIN: spot {spot:.0f} is {_mp_dist:.0f}pts from max pain {max_pain:.0f} "
                f"(threshold {MAX_PAIN_PIN_THRESHOLD}pts) — "
                f"confidence adjusted {conf:.0f}% → {_max_pain_adjusted_conf:.0f}% "
                "(expiry pinning likely, OI sellers defending max pain level)"
            )
            # If adjusted confidence drops below watchlist, degrade further
            if _max_pain_adjusted_conf < CONF_WATCHLIST:
                block_reasons.append(
                    f"MAX_PAIN_BLOCK: after pinning adjustment, confidence "
                    f"{_max_pain_adjusted_conf:.0f}% < {CONF_WATCHLIST}% — wait"
                )
                guard_blocked = True

    # ── FIX 10: Reliability gate ───────────────────────────────────────────
    data_reliability = comp_pct  # completeness IS reliability here
    if trade_perm in ("BUY_CE", "BUY_PE"):
        if conf < RELIABILITY_MIN_CONF:
            block_reasons.append(
                f"RELIABILITY_CONF: signal confidence {conf:.0f}% < "
                f"required {RELIABILITY_MIN_CONF}%"
            )
            guard_blocked = True
        if data_reliability < RELIABILITY_MIN_DATA:
            block_reasons.append(
                f"RELIABILITY_DATA: data completeness {data_reliability}% < "
                f"required {RELIABILITY_MIN_DATA}% — too many missing inputs"
            )
            guard_blocked = True

    if _DEBUG:
        logger.debug(
            "RELIABILITY_CALCULATION [%s] data_reliability=%d%% conf_gate=%d%% "
            "data_gate=%d%% blocked=%s",
            index,
            data_reliability,
            RELIABILITY_MIN_CONF,
            RELIABILITY_MIN_DATA,
            guard_blocked,
        )

    # ── Assemble guard result ──────────────────────────────────────────────
    if guard_blocked:
        guard_status = "BLOCKED"
        out["trade_permission"] = "WAIT"
        out["direction"] = "NEUTRAL"
    elif degrade_reasons:
        guard_status = "DEGRADED"
        # Apply the confidence penalty on the degraded path
        out["confidence"] = _max_pain_adjusted_conf
        out["conf_pct"] = int(_max_pain_adjusted_conf)
    else:
        guard_status = "PASS"

    guard_reason = (
        " | ".join(block_reasons + degrade_reasons)
        if (block_reasons or degrade_reasons)
        else "OK"
    )

    guard_result = {
        "status": guard_status,
        "reason": guard_reason,
        "data_completeness": comp_pct,
        "data_reliability": data_reliability,
        "score_gap": score_gap,
        "confidence_tier": tier,
        "max_pain_adj_conf": _max_pain_adjusted_conf,
        "completeness_detail": completeness,
        "cache_health": cache_health,
        "block_reasons": block_reasons,
        "degrade_reasons": degrade_reasons,
    }

    out["guard_status"] = guard_status
    out["guard_reason"] = guard_reason
    out["data_completeness"] = comp_pct
    out["data_reliability"] = data_reliability
    out["score_gap"] = score_gap
    out["confidence_tier"] = tier
    out["cache_health"] = cache_health
    out["guard_detail"] = guard_result

    if guard_blocked and not block_reasons:
        out["action_message"] = "Signal guard blocked: insufficient data or weak signal"
    elif guard_blocked:
        out["action_message"] = block_reasons[0]

    # ── FIX 8: Audit log ──────────────────────────────────────────────────
    log_signal_audit(index, out, inputs, guard_result)

    if _DEBUG:
        logger.debug(
            "SIGNAL_GUARD [%s] final: status=%s tier=%s comp=%d%% reliability=%d%% reason=%s",
            index,
            guard_status,
            tier,
            comp_pct,
            data_reliability,
            guard_reason[:80],
        )

    return out


# ─────────────────────────────────────────────────────────────────────────────
# Convenience helper — build the inputs dict from the view's local variables
# ─────────────────────────────────────────────────────────────────────────────


def build_guard_inputs(
    spot: float,
    pcr: Optional[float],
    vix: Optional[float],
    max_pain: Optional[float],
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    oi_data: Optional[list],
    gift_nifty: Optional[float] = None,
    global_cues: Optional[dict] = None,
    fii_flow: Optional[float] = None,
    pivot: Optional[dict] = None,
) -> dict:
    """Build a standardised inputs dict for validate_signal_completeness()."""
    return {
        "spot": spot,
        "pcr": pcr,
        "vix": vix,
        "max_pain": max_pain,
        "atm_ce_ltp": atm_ce_ltp,
        "atm_pe_ltp": atm_pe_ltp,
        "oi_data": oi_data,
        "gift_nifty": gift_nifty,
        "global_cues": global_cues,
        "fii_flow": fii_flow,
        "pivot": pivot,
    }
