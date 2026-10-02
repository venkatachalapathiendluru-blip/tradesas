"""OI Flow Analyzer — snapshots option chain every 5 min, computes OI deltas."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Dict, List, Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def take_snapshot(index: str) -> int:
    """Read current option chain from data_cache and persist to OISnapshot.

    Reliability guarantees (CAI data-collection foundation):
      * Real-broker source only — synthetic/model chains are rejected
        (mirrors cvd_engine.capture_orderflow).
      * Producer freshness guard — rows are skipped when the feed (Daphne) is
        older than ``settings.OPTION_TAPE_MAX_FEED_AGE_SECONDS``.
      * Same-bucket dedup — a redelivered run within the same capture minute
        cannot rewrite already-captured rows.
      * Provenance — every written row is tagged REAL_LIVE.
    """
    from .models import OISnapshot
    from optionchain import data_cache

    idx = index.upper()
    cached = data_cache.get(idx)
    if not cached:
        return 0
    # Reject synthetic BS chains — their volume/OI are model-estimated. Same
    # guard policy as cvd_engine.capture_orderflow (genuine-quote guard).
    if cached.get("source") == "synthetic":
        return 0

    # Producer freshness guard — never snapshot from a stale/absent feed.
    feed_age = data_cache.get_age(idx)
    if feed_age > _max_feed_age():
        logger.warning(
            "OI snapshot skipped for %s — feed %.0fs old (> ceiling %ss)",
            idx, feed_age, _max_feed_age(),
        )
        return 0

    # Same-bucket dedup: OISnapshot rows land once per 5-min capture. A
    # redelivered/overlapping task within the same 5-min bucket must not
    # double-write rows.
    now = timezone.now()
    bucket_start = now.replace(
        minute=(now.minute // 5) * 5, second=0, microsecond=0
    )
    if OISnapshot.objects.filter(
        index=idx, timestamp__gte=bucket_start
    ).exists():
        logger.debug(
            "OI snapshot skipped for %s — %s already captured", idx, bucket_start
        )
        return 0

    chain: dict = cached.get("chain", {})
    spot = float(cached.get("spot", 0))
    pcr = float(cached.get("pcr", 1.0))
    max_pain = float(cached.get("max_pain", 0))

    snapshots = []
    for strike_key, row in chain.items():
        try:
            strike = int(float(strike_key))
        except (ValueError, TypeError):
            continue
        # Immutable exact-contract identity per side, taken verbatim from the
        # canonical cache. One strike row carries BOTH contracts, so each side's
        # key is captured separately; the legacy singular `instrument_key` stays
        # unpopulated. `cache_expiry_date` returns None when the row supplies no
        # parseable expiry — identity is preserved as absent, never fabricated.
        snapshots.append(
            OISnapshot(
                index=idx,
                strike=strike,
                timestamp=now,
                spot=spot,
                expiry=data_cache.cache_expiry_date(row.get("expiry")),
                call_instrument_key=row.get("call_instrument_key") or "",
                put_instrument_key=row.get("put_instrument_key") or "",
                call_oi=int(row.get("ce_oi", 0) or 0),
                put_oi=int(row.get("pe_oi", 0) or 0),
                call_volume=int(row.get("call_vol", 0) or 0),
                put_volume=int(row.get("put_vol", 0) or 0),
                call_iv=float(row.get("ce_iv", 0) or 0),
                put_iv=float(row.get("put_iv", 0) or 0),
                call_ltp=float(row.get("ce", row.get("ce_ltp", 0)) or 0),
                put_ltp=float(row.get("pe", row.get("pe_ltp", 0)) or 0),
                call_bid=float(row.get("call_bid", 0) or 0),
                call_ask=float(row.get("call_ask", 0) or 0),
                put_bid=float(row.get("put_bid", 0) or 0),
                put_ask=float(row.get("put_ask", 0) or 0),
                pcr_overall=pcr,
                max_pain=max_pain,
                provenance="REAL_LIVE",
            )
        )

    if snapshots:
        OISnapshot.objects.bulk_create(snapshots)
    return len(snapshots)


def get_oi_flow(index: str, lookback_minutes: int = 10) -> Dict:
    """
    Compute per-strike OI delta vs N minutes ago.
    Returns flow direction, per-strike deltas, and institutional signals.
    """
    from .models import OISnapshot

    idx = index.upper()
    now = timezone.now()
    window = timedelta(minutes=2)

    # Latest snapshot batch (snapshots arrive every 5 min, so anchor on the
    # actual newest batch rather than a tight wall-clock window).
    latest_ts = (
        OISnapshot.objects.filter(index=idx)
        .order_by("-timestamp")
        .values_list("timestamp", flat=True)
        .first()
    )
    if not latest_ts:
        return _empty_flow()

    cur_qs = OISnapshot.objects.filter(
        index=idx,
        timestamp=latest_ts,
    ).values(
        "strike",
        "call_oi",
        "put_oi",
        "call_volume",
        "put_volume",
        "call_iv",
        "put_iv",
        "call_ltp",
        "put_ltp",
        "pcr_overall",
        "max_pain",
        "spot",
    )

    # Snapshot from N minutes ago (pick the batch nearest the target time)
    past_target = latest_ts - timedelta(minutes=lookback_minutes)
    candidate_ts = list(
        OISnapshot.objects.filter(index=idx)
        .order_by("-timestamp")
        .values_list("timestamp", flat=True)
        .distinct()[:64]
    )
    past_ts = min(
        candidate_ts,
        key=lambda t: abs((t - past_target).total_seconds()),
    ) if candidate_ts else None
    past_qs = OISnapshot.objects.filter(
        index=idx,
        timestamp=past_ts,
    ).values("strike", "call_oi", "put_oi") if past_ts else OISnapshot.objects.none()

    current = {r["strike"]: r for r in cur_qs}
    past = {r["strike"]: r for r in past_qs}

    if not current:
        return _empty_flow()

    # Pick latest global values from any row
    sample = next(iter(current.values()))
    spot = float(sample.get("spot", 0))
    pcr = float(sample.get("pcr_overall", 1.0))
    max_pain = float(sample.get("max_pain", 0))

    # ATM strike
    step = INDEX_STEP.get(idx, 50)
    atm = round(spot / step) * step

    per_strike: Dict[int, Dict] = {}
    total_ce_add = total_pe_add = total_ce_shed = total_pe_shed = 0

    for strike, cur in current.items():
        prev = past.get(strike)
        if not prev:
            ce_delta = pe_delta = 0
        else:
            ce_delta = cur["call_oi"] - prev["call_oi"]
            pe_delta = cur["put_oi"] - prev["put_oi"]

        per_strike[strike] = {
            "ce_oi": cur["call_oi"],
            "pe_oi": cur["put_oi"],
            "ce_delta": ce_delta,
            "pe_delta": pe_delta,
            "ce_vol": cur["call_volume"],
            "pe_vol": cur["put_volume"],
            "ce_iv": cur["call_iv"],
            "put_iv": cur["put_iv"],
            "ce_ltp": cur["call_ltp"],
            "pe_ltp": cur["put_ltp"],
            "distance": abs(strike - atm),
            "is_atm": abs(strike - atm) <= step,
        }

        if ce_delta > 0:
            total_ce_add += ce_delta
        else:
            total_ce_shed += abs(ce_delta)
        if pe_delta > 0:
            total_pe_add += pe_delta
        else:
            total_pe_shed += abs(pe_delta)

    # ── Institutional detection ──────────────────────────────────────────
    avg_ce_add = total_ce_add / max(len(per_strike), 1)
    avg_pe_add = total_pe_add / max(len(per_strike), 1)

    institutional_signals: List[Dict] = []
    for strike, row in per_strike.items():
        # Unusual CE OI build (>3× avg) at/near ATM = institutional call writing (bearish)
        if row["ce_delta"] > avg_ce_add * 3 and row["distance"] <= step * 3:
            institutional_signals.append(
                {
                    "type": "CE_OI_BUILDUP",
                    "strike": strike,
                    "delta": row["ce_delta"],
                    "bias": "bearish",
                    "label": f"Inst. CE writing @ {strike}",
                }
            )
        # Unusual PE OI build = institutional put writing (bullish support)
        if row["pe_delta"] > avg_pe_add * 3 and row["distance"] <= step * 3:
            institutional_signals.append(
                {
                    "type": "PE_OI_BUILDUP",
                    "strike": strike,
                    "delta": row["pe_delta"],
                    "bias": "bullish",
                    "label": f"Inst. PE writing @ {strike}",
                }
            )
        # CE OI unwind = short covering (bullish)
        if row["ce_delta"] < -avg_ce_add * 2 and row["distance"] <= step * 3:
            institutional_signals.append(
                {
                    "type": "CE_OI_UNWIND",
                    "strike": strike,
                    "delta": row["ce_delta"],
                    "bias": "bullish",
                    "label": f"CE short covering @ {strike}",
                }
            )
        # PE OI unwind = long liquidation (bearish)
        if row["pe_delta"] < -avg_pe_add * 2 and row["distance"] <= step * 3:
            institutional_signals.append(
                {
                    "type": "PE_OI_UNWIND",
                    "strike": strike,
                    "delta": row["pe_delta"],
                    "bias": "bearish",
                    "label": f"PE long exit @ {strike}",
                }
            )

    # ── Flow direction ───────────────────────────────────────────────────
    bullish_score = (
        total_ce_shed + total_pe_add
    )  # CE writers covering + PE being built (floor)
    bearish_score = (
        total_pe_shed + total_ce_add
    )  # PE writers covering + CE being built (ceiling)

    if bearish_score > bullish_score * 1.25:
        flow_direction = "bearish"
    elif bullish_score > bearish_score * 1.25:
        flow_direction = "bullish"
    else:
        flow_direction = "neutral"

    # ── OI flow score: -100 (bearish) to +100 (bullish) ─────────────────
    total = bullish_score + bearish_score
    oi_flow_score = int((bullish_score - bearish_score) / max(total, 1) * 100)

    # Sorted strikes near ATM for chart display
    near_atm = sorted(
        [(k, v) for k, v in per_strike.items() if v["distance"] <= step * 8],
        key=lambda x: x[0],
    )

    return {
        "spot": spot,
        "atm": atm,
        "pcr": pcr,
        "max_pain": max_pain,
        "per_strike": per_strike,
        "near_atm": near_atm,
        "total_ce_add": total_ce_add,
        "total_pe_add": total_pe_add,
        "total_ce_shed": total_ce_shed,
        "total_pe_shed": total_pe_shed,
        "flow_direction": flow_direction,
        "oi_flow_score": oi_flow_score,
        "institutional_signals": institutional_signals,
        "has_data": True,
    }


def _empty_flow() -> Dict:
    return {
        "spot": 0,
        "atm": 0,
        "pcr": 1.0,
        "max_pain": 0,
        "per_strike": {},
        "near_atm": [],
        "total_ce_add": 0,
        "total_pe_add": 0,
        "total_ce_shed": 0,
        "total_pe_shed": 0,
        "flow_direction": "neutral",
        "oi_flow_score": 0,
        "institutional_signals": [],
        "has_data": False,
    }


def _max_feed_age() -> float:
    """Producer freshness ceiling for tape capture (settings-driven)."""
    from django.conf import settings

    return float(
        getattr(settings, "OPTION_TAPE_MAX_FEED_AGE_SECONDS", 180) or 180
    )


def get_pcr_signal(pcr: float) -> Dict:
    """Interpret PCR for contrarian option-buyer signals."""
    if pcr < 0.55:
        return {
            "label": "EXTREME BULLISH",
            "contrarian": "BUY_PE",
            "strength": 90,
            "reason": "Too many calls — reversal risk",
        }
    if pcr < 0.70:
        return {
            "label": "OVERBOUGHT",
            "contrarian": "BUY_PE",
            "strength": 70,
            "reason": "CE-heavy positioning — watch for reversal",
        }
    if pcr > 1.60:
        return {
            "label": "EXTREME BEARISH",
            "contrarian": "BUY_CE",
            "strength": 90,
            "reason": "Too many puts — snap-back rally risk",
        }
    if pcr > 1.35:
        return {
            "label": "OVERSOLD",
            "contrarian": "BUY_CE",
            "strength": 65,
            "reason": "PE-heavy — short covering likely",
        }
    return {
        "label": "NEUTRAL",
        "contrarian": None,
        "strength": 0,
        "reason": "PCR balanced",
    }
