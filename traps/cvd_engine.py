"""
CVD (Cumulative Volume Delta) Engine for option buyers.

Uses bid/ask/ltp/volume from the option chain cache to compute:
  1. Delta per bar  — are buyers or sellers aggressive at each strike?
  2. CVD            — running total of delta (rising = buy dominance)
  3. Block trades   — volume spike >3× rolling avg (smart money prints)
  4. Absorption     — high volume + tiny LTP move (institution absorbing)
  5. GEX levels     — Gamma Exposure, find flip/magnet zones
  6. Premium paid   — how much real money buyers vs sellers spending

Aggression classification (without tick feed):
  LTP >= ask        → aggressive BUY  (hit the offer)  delta = +vol_delta
  LTP <= bid        → aggressive SELL (hit the bid)     delta = -vol_delta
  bid < LTP < ask   → passive           delta = 0

All functions safe to call every minute from Celery.
"""

from __future__ import annotations

import logging
import math
from datetime import timedelta
from typing import Dict, List, Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
ATM_RADIUS = 8  # number of strikes either side of ATM to track


# ── Bar capture (every 1 min) ────────────────────────────────────────────────


def capture_orderflow(index: str) -> int:
    """
    Read current option chain from data_cache.
    For ATM ± ATM_RADIUS strikes, compute volume delta and aggression,
    then bulk_create OrderFlowBar rows.
    Returns number of rows created.

    Reliability guarantees (CAI data-collection foundation):
      * Real-broker source only — synthetic/model chains are rejected.
      * Producer freshness guard — if the feed (Daphne) is older than
        ``settings.OPTION_TAPE_MAX_FEED_AGE_SECONDS`` the rows are skipped:
        a bar written from a stale cache would be fabricated market memory.
      * Same-minute dedup — a redelivered/overlapping beat run cannot write
        duplicate bars for the minute already captured.
      * Provenance — every written row is tagged REAL_LIVE (capture path,
        real broker chain, fresh at capture time).
    """
    from .models import OrderFlowBar
    from optionchain import data_cache

    idx = index.upper()
    step = INDEX_STEP.get(idx, 50)
    cached = data_cache.get(idx)
    if not cached:
        return 0
    # Reject synthetic BS chains: their volume/OI are model-estimated
    # (call_volume = call_oi // 10) — feeding them here would fabricate CVD
    # and block-deltas from numbers that never traded. Same guard policy as
    # autotrade._ltp_from_cache (genuine-quote guard).
    if cached.get("source") == "synthetic":
        return 0

    # Producer freshness guard — never capture from a stale/absent feed.
    feed_age = data_cache.get_age(idx)
    if feed_age > _max_feed_age():
        logger.warning(
            "Orderflow capture skipped for %s — feed %.0fs old (> ceiling %ss)",
            idx, feed_age, _max_feed_age(),
        )
        return 0

    # Same-minute dedup: if this index already has bars for this minute,
    # a redundant delivery must not double-write historical rows.
    now = timezone.now()
    minute_start = now.replace(second=0, microsecond=0)
    if OrderFlowBar.objects.filter(
        index=idx, timestamp__gte=minute_start
    ).exists():
        logger.debug("Orderflow capture skipped for %s — %s already captured", idx, minute_start)
        return 0

    chain = cached.get("chain", {})
    spot = float(cached.get("spot", 0))
    if not spot:
        return 0
    atm = round(spot / step) * step

    # Pull recent bars for volume baseline (last 10 bars per strike/side)
    cutoff = now - timedelta(minutes=15)
    recent = (
        OrderFlowBar.objects.filter(index=idx, timestamp__gte=cutoff)
        .values("strike", "side", "volume", "volume_delta", "timestamp")
        .order_by("strike", "side", "-timestamp")
    )

    # Latest cumulative volume per (strike, side) → per-bar delta baseline;
    # recent per-bar deltas → block-trade (spike) baseline.
    prev_vol: Dict[tuple, int] = {}
    recent_deltas: Dict[tuple, List[int]] = {}
    for r in recent:
        key = (r["strike"], r["side"])
        if key not in prev_vol:
            prev_vol[key] = r["volume"]
        recent_deltas.setdefault(key, []).append(r["volume_delta"] or 0)

    bars: List[OrderFlowBar] = []
    radius = ATM_RADIUS * step

    for strike_key, row in chain.items():
        try:
            strike = int(float(strike_key))
        except (ValueError, TypeError):
            continue
        if abs(strike - atm) > radius:
            continue

        # Immutable exact-contract identity, taken verbatim from the canonical
        # cache. `cache_expiry_date` returns None when the provider supplied no
        # parseable expiry — identity is preserved as absent, never fabricated.
        expiry_date = data_cache.cache_expiry_date(row.get("expiry"))

        for side, ltp_k, bid_k, ask_k, vol_k, oi_k, iv_k, key_k in [
            ("CE", "ce", "call_bid", "call_ask", "call_vol", "ce_oi", "ce_iv", "call_instrument_key"),
            ("PE", "pe", "put_bid", "put_ask", "put_vol", "pe_oi", "put_iv", "put_instrument_key"),
        ]:
            ltp = float(row.get(ltp_k, 0) or 0)
            bid = float(row.get(bid_k, 0) or 0)
            ask = float(row.get(ask_k, 0) or 0)
            vol = int(row.get(vol_k, 0) or 0)
            oi = int(row.get(oi_k, 0) or 0)
            iv = float(row.get(iv_k, 0) or 0)

            if not ltp:
                continue

            mid = round((bid + ask) / 2, 2) if (bid and ask) else ltp
            spread = round(ask - bid, 2) if (bid and ask) else 0

            key = (strike, side)
            vol_delta = max(0, vol - prev_vol.get(key, vol))

            # Aggression: where did the last trade execute?
            if ask and ltp >= ask * 0.995:
                aggression = 1.0  # hit the offer → BUY aggressor
            elif bid and ltp <= bid * 1.005:
                aggression = -1.0  # hit the bid → SELL aggressor
            else:
                aggression = 0.0  # inside spread → passive

            delta = vol_delta * aggression

            # Block trade: current vol_delta > 3× average of recent per-bar deltas
            rv = recent_deltas.get(key, [])
            avg_delta = (sum(rv) / len(rv)) if rv else 0
            is_block = bool(
                vol_delta > 0 and avg_delta > 0 and vol_delta > avg_delta * 3
            )

            bars.append(
                OrderFlowBar(
                    index=idx,
                    strike=strike,
                    side=side,
                    timestamp=now,
                    expiry=expiry_date,
                    instrument_key=row.get(key_k) or "",
                    ltp=ltp,
                    bid=bid,
                    ask=ask,
                    mid=mid,
                    spread=spread,
                    volume=vol,
                    oi=oi,
                    iv=iv,
                    volume_delta=vol_delta,
                    aggression=aggression,
                    delta=delta,
                    is_block=is_block,
                    provenance="REAL_LIVE",
                )
            )

    if bars:
        OrderFlowBar.objects.bulk_create(bars)
    return len(bars)


# ── CVD summary (last N minutes) ─────────────────────────────────────────────


def get_cvd(index: str, minutes: int = 30) -> Dict:
    """
    Compute Cumulative Volume Delta for the last N minutes.

    Returns:
      cvd_ce       — net CE delta (positive = more buying than selling)
      cvd_pe       — net PE delta
      cvd_net      — cvd_ce - cvd_pe (positive = bullish flow)
      trend        — RISING/FALLING/FLAT
      signal       — BUY_CE / BUY_PE / NEUTRAL for option buyers
      buy_pct      — % of volume that was aggressive buys
      sell_pct     — % that was aggressive sells
      time_series  — list of {minute, cvd} for charting
      has_data
    """
    from .models import OrderFlowBar

    idx = index.upper()
    cutoff = timezone.now() - timedelta(minutes=minutes)
    qs = (
        OrderFlowBar.objects.filter(index=idx, timestamp__gte=cutoff)
        .values("side", "delta", "volume_delta", "aggression", "timestamp")
        .order_by("timestamp")
    )

    if not qs:
        return _empty_cvd()

    ce_delta = pe_delta = 0
    total_buy_vol = total_sell_vol = total_vol = 0
    time_map: Dict[str, float] = {}  # minute → running cvd_net

    running = 0.0
    for r in qs:
        d = float(r["delta"] or 0)
        vd = int(r["volume_delta"] or 0)
        ts = r["timestamp"].strftime("%H:%M") if r["timestamp"] else ""

        if r["side"] == "CE":
            ce_delta += d
        else:
            pe_delta += d

        if float(r.get("aggression", 0) or 0) > 0:
            total_buy_vol += vd
        elif float(r.get("aggression", 0) or 0) < 0:
            total_sell_vol += vd
        total_vol += vd

        running += d
        time_map[ts] = round(running, 0)

    cvd_net = ce_delta - pe_delta

    # Trend: compare first half vs second half of time series
    vals = list(time_map.values())
    mid = len(vals) // 2
    if len(vals) >= 4:
        first_half = sum(vals[:mid]) / mid
        second_half = sum(vals[mid:]) / max(len(vals) - mid, 1)
        if second_half > first_half * 1.1:
            trend = "RISING"
        elif second_half < first_half * 0.9:
            trend = "FALLING"
        else:
            trend = "FLAT"
    else:
        trend = "FLAT"

    # Option buyer signal from CVD
    if trend == "RISING" and cvd_net > 0:
        signal = "BUY_CE"
        signal_reason = "CE buying dominance — upward momentum"
    elif trend == "FALLING" and cvd_net < 0:
        signal = "BUY_PE"
        signal_reason = "PE buying / CE selling — downward pressure"
    elif abs(cvd_net) < abs(ce_delta + pe_delta) * 0.1:
        signal = "NEUTRAL"
        signal_reason = "Balanced flow — wait for breakout"
    else:
        signal = "NEUTRAL"
        signal_reason = "Mixed flow — no edge"

    buy_pct = round(total_buy_vol / max(total_vol, 1) * 100, 1)
    sell_pct = round(total_sell_vol / max(total_vol, 1) * 100, 1)

    return {
        "cvd_ce": round(ce_delta, 0),
        "cvd_pe": round(pe_delta, 0),
        "cvd_net": round(cvd_net, 0),
        "trend": trend,
        "signal": signal,
        "signal_reason": signal_reason,
        "buy_pct": buy_pct,
        "sell_pct": sell_pct,
        "time_series": [{"t": k, "v": v} for k, v in time_map.items()],
        "has_data": True,
    }


# ── Block trades (smart money prints) ────────────────────────────────────────


def get_block_trades(index: str, minutes: int = 30) -> List[Dict]:
    """
    Return list of block trades in the last N minutes, sorted by volume.
    A block = vol_delta > 3× rolling average (unusual single-bar volume).
    """
    from .models import OrderFlowBar

    idx = index.upper()
    cutoff = timezone.now() - timedelta(minutes=minutes)
    qs = (
        OrderFlowBar.objects.filter(index=idx, timestamp__gte=cutoff, is_block=True)
        .order_by("-volume_delta")
        .values(
            "strike",
            "side",
            "timestamp",
            "ltp",
            "volume_delta",
            "aggression",
            "delta",
            "iv",
            "spread",
        )[:20]
    )

    result = []
    for r in qs:
        aggr = float(r["aggression"] or 0)
        result.append(
            {
                "strike": r["strike"],
                "side": r["side"],
                "time": r["timestamp"].strftime("%H:%M") if r["timestamp"] else "",
                "ltp": round(float(r["ltp"] or 0), 2),
                "volume": int(r["volume_delta"] or 0),
                "delta": round(float(r["delta"] or 0), 0),
                "aggression": (
                    "BUY" if aggr > 0 else ("SELL" if aggr < 0 else "PASSIVE")
                ),
                "iv": round(float(r["iv"] or 0), 1),
                "spread": round(float(r["spread"] or 0), 2),
                "is_bullish": aggr > 0,
            }
        )
    return result


# ── Absorption detection ──────────────────────────────────────────────────────


def detect_absorption(index: str, minutes: int = 20) -> List[Dict]:
    """
    Find strikes where high volume came in but LTP barely moved.
    Absorption = institution soaking up order flow at a key level.
    For option buyers: CE absorption at support = BUY CE; PE absorption at resistance = BUY PE.
    """
    from .models import OrderFlowBar

    idx = index.upper()
    step = INDEX_STEP.get(idx, 50)
    cutoff = timezone.now() - timedelta(minutes=minutes)

    qs = list(
        OrderFlowBar.objects.filter(index=idx, timestamp__gte=cutoff)
        .values("strike", "side", "ltp", "volume_delta", "aggression")
        .order_by("strike", "side", "timestamp")
    )

    # Group by (strike, side)
    from collections import defaultdict

    groups: Dict[tuple, list] = defaultdict(list)
    for r in qs:
        groups[(r["strike"], r["side"])].append(r)

    absorptions = []
    for (strike, side), bars in groups.items():
        if len(bars) < 3:
            continue
        ltps = [float(b["ltp"] or 0) for b in bars if b["ltp"]]
        vols = [int(b["volume_delta"] or 0) for b in bars]
        total_vol = sum(vols)
        ltp_range = max(ltps) - min(ltps) if ltps else 0

        if total_vol < 100:
            continue

        # High volume + tiny LTP move = absorption
        avg_vol = total_vol / len(bars)
        ltp_move_pct = ltp_range / max(ltps[0], 1) * 100 if ltps else 0

        if total_vol > avg_vol * 2 and ltp_move_pct < 0.5:
            # Who is being absorbed?
            buy_vol = sum(
                int(b["volume_delta"] or 0)
                for b in bars
                if float(b.get("aggression", 0) or 0) > 0
            )
            sell_vol = sum(
                int(b["volume_delta"] or 0)
                for b in bars
                if float(b.get("aggression", 0) or 0) < 0
            )
            absorber = "BUY_WALL" if sell_vol > buy_vol else "SELL_WALL"
            signal = (
                "BUY_CE"
                if absorber == "BUY_WALL" and side == "CE"
                else ("BUY_PE" if absorber == "BUY_WALL" and side == "PE" else "WATCH")
            )
            absorptions.append(
                {
                    "strike": strike,
                    "side": side,
                    "total_vol": total_vol,
                    "ltp_range": round(ltp_range, 2),
                    "absorber": absorber,
                    "signal": signal,
                    "ltp_current": round(ltps[-1], 2) if ltps else 0,
                    "bars": len(bars),
                }
            )

    absorptions.sort(key=lambda x: x["total_vol"], reverse=True)
    return absorptions[:5]


# ── Gamma Exposure (GEX) ──────────────────────────────────────────────────────


def get_gex(index: str) -> Dict:
    """
    Gamma Exposure per strike.
    GEX = OI × Gamma × Spot² × 0.01

    For option buyers:
    - Positive GEX strikes = dealer long gamma → price stabilises (range bound)
    - Negative GEX strikes = dealer short gamma → price accelerates (trend)
    - GEX flip = strike where total GEX changes sign → BIG MOVE expected through here

    Returns: {by_strike, flip_level, total_gex, is_positive, interpretation}
    """
    from optionchain import data_cache

    idx = index.upper()
    step = INDEX_STEP.get(idx, 50)
    cached = data_cache.get(idx)
    if not cached:
        return _empty_gex()

    chain = cached.get("chain", {})
    spot = float(cached.get("spot", 0))
    if not spot:
        return _empty_gex()

    atm = round(spot / step) * step

    gex_by_strike: List[Dict] = []
    total_ce_gex = total_pe_gex = 0.0

    for strike_key, row in chain.items():
        try:
            strike = int(float(strike_key))
        except (ValueError, TypeError):
            continue

        if abs(strike - atm) > step * 12:
            continue

        ce_oi = int(row.get("ce_oi", 0) or 0)
        pe_oi = int(row.get("pe_oi", 0) or 0)
        ce_gamma = float(row.get("ce_gamma", 0) or 0)
        pe_gamma = float(row.get("pe_gamma", 0) or 0)

        # Approximate gamma from Black-Scholes if not provided
        if not ce_gamma and ce_oi:
            ce_gamma = _approx_gamma(spot, strike, float(cached.get("vix", 15) or 15))
        if not pe_gamma and pe_oi:
            pe_gamma = ce_gamma  # put gamma ≈ call gamma at same strike

        # Dealers are SHORT calls and LONG puts (net: short gamma overall)
        # CE writers (market makers) are short CE → short gamma
        # PE writers are short PE → short gamma
        ce_gex = ce_oi * ce_gamma * spot * spot * 0.0001  # scaled
        pe_gex = pe_oi * pe_gamma * spot * spot * 0.0001

        net_gex = (
            pe_gex - ce_gex
        )  # + = dealers net long gamma = range; - = short gamma = trend

        total_ce_gex += ce_gex
        total_pe_gex += pe_gex

        gex_by_strike.append(
            {
                "strike": strike,
                "ce_gex": round(ce_gex / 1e6, 2),  # in millions
                "pe_gex": round(pe_gex / 1e6, 2),
                "net_gex": round(net_gex / 1e6, 2),
                "is_atm": strike == atm,
            }
        )

    gex_by_strike.sort(key=lambda x: x["strike"])

    # Find GEX flip level (where cumulative net GEX crosses zero)
    cumulative = 0.0
    flip_level = atm
    sorted_strikes = sorted(gex_by_strike, key=lambda x: x["strike"])
    for g in sorted_strikes:
        cumulative += g["net_gex"]
        if abs(cumulative) < 0.5:  # near zero crossing
            flip_level = g["strike"]
            break

    total_gex = total_pe_gex - total_ce_gex
    is_positive_gex = total_gex > 0

    # Interpretation for option buyers
    if is_positive_gex:
        interp = (
            "Dealers LONG gamma → market likely to stay rangebound. Straddles or wait."
        )
        buyer_signal = "RANGE"
    else:
        interp = "Dealers SHORT gamma → expect acceleration. Good time for directional options."
        buyer_signal = "DIRECTIONAL"

    # Magnetic levels: strikes with highest absolute GEX = expiry magnets
    magnets = sorted(gex_by_strike, key=lambda x: abs(x["net_gex"]), reverse=True)[:3]

    return {
        "by_strike": gex_by_strike,
        "flip_level": flip_level,
        "total_gex": round(total_gex / 1e6, 2),
        "is_positive": is_positive_gex,
        "interpretation": interp,
        "buyer_signal": buyer_signal,
        "magnets": magnets,
        "has_data": True,
    }


def _approx_gamma(spot: float, strike: int, vix: float) -> float:
    """Black-Scholes ATM gamma approximation."""
    try:
        sigma = vix / 100
        T = 5 / 365
        d1 = (math.log(spot / strike) + 0.5 * sigma**2 * T) / (sigma * math.sqrt(T))
        nd1 = math.exp(-0.5 * d1**2) / math.sqrt(2 * math.pi)
        return nd1 / (spot * sigma * math.sqrt(T))
    except Exception:
        return 0.005  # fallback


# ── Premium paid analysis (who's spending more: buyers or sellers?) ───────────


def get_premium_flow(index: str, minutes: int = 30) -> Dict:
    """
    Track CE vs PE premium paid by aggressive buyers.
    Large CE premium buy = bullish smart money
    Large PE premium buy = bearish smart money / hedging
    """
    from .models import OrderFlowBar

    idx = index.upper()
    cutoff = timezone.now() - timedelta(minutes=minutes)
    qs = OrderFlowBar.objects.filter(
        index=idx, timestamp__gte=cutoff, aggression__gt=0
    ).values("side", "ltp", "volume_delta")

    ce_premium = pe_premium = 0.0
    for r in qs:
        prem = float(r["ltp"] or 0) * int(r["volume_delta"] or 0)
        if r["side"] == "CE":
            ce_premium += prem
        else:
            pe_premium += prem

    total = ce_premium + pe_premium
    if total == 0:
        return {
            "ce_premium": 0,
            "pe_premium": 0,
            "dominance": "NEUTRAL",
            "has_data": False,
        }

    ce_pct = round(ce_premium / total * 100, 1)
    pe_pct = round(pe_premium / total * 100, 1)

    if ce_pct > 60:
        dominance = "CE_BUYERS"
        signal = "BUY_CE"
    elif pe_pct > 60:
        dominance = "PE_BUYERS"
        signal = "BUY_PE"
    else:
        dominance = "BALANCED"
        signal = "NEUTRAL"

    return {
        "ce_premium": round(ce_premium / 1e5, 1),  # in lakhs
        "pe_premium": round(pe_premium / 1e5, 1),
        "ce_pct": ce_pct,
        "pe_pct": pe_pct,
        "dominance": dominance,
        "signal": signal,
        "has_data": True,
    }


# ── Master dashboard for option buyers ───────────────────────────────────────


def get_orderflow_dashboard(index: str) -> Dict:
    """
    All orderflow signals in one call for the daily-setup page.
    """
    try:
        cvd = get_cvd(index, minutes=30)
        block_trades = get_block_trades(index, minutes=30)
        absorptions = detect_absorption(index, minutes=20)
        gex = get_gex(index)
        premium_flow = get_premium_flow(index, minutes=30)
    except Exception as e:
        logger.warning("orderflow_dashboard error for %s: %s", index, e)
        return {"has_data": False}

    # Composite signal (vote from 3 sources)
    votes = {"BUY_CE": 0, "BUY_PE": 0, "NEUTRAL": 0}
    if cvd.get("signal") in votes:
        votes[cvd["signal"]] += 2  # CVD weighted 2
    if premium_flow.get("signal") in votes:
        votes[premium_flow["signal"]] += 1
    if gex.get("buyer_signal") == "DIRECTIONAL":
        pass  # directional GEX doesn't vote direction, just strength

    composite = max(votes, key=lambda k: votes[k])

    # Confidence: 0-100
    conf = min(
        100,
        votes[composite] * 25 + (30 if gex.get("buyer_signal") == "DIRECTIONAL" else 0),
    )

    return {
        "cvd": cvd,
        "block_trades": block_trades,
        "absorptions": absorptions,
        "gex": gex,
        "premium_flow": premium_flow,
        "composite": composite,
        "confidence": conf,
        "has_data": True,
    }


# ── Helpers ───────────────────────────────────────────────────────────────────


def _empty_cvd() -> Dict:
    return {
        "cvd_ce": 0,
        "cvd_pe": 0,
        "cvd_net": 0,
        "trend": "FLAT",
        "signal": "NEUTRAL",
        "signal_reason": "No data",
        "buy_pct": 0,
        "sell_pct": 0,
        "time_series": [],
        "has_data": False,
    }


def _max_feed_age() -> float:
    """Producer freshness ceiling for tape capture (settings-driven)."""
    from django.conf import settings

    return float(
        getattr(settings, "OPTION_TAPE_MAX_FEED_AGE_SECONDS", 180) or 180
    )


def _empty_gex() -> Dict:
    return {
        "by_strike": [],
        "flip_level": 0,
        "total_gex": 0,
        "is_positive": True,
        "interpretation": "No data",
        "buyer_signal": "NEUTRAL",
        "magnets": [],
        "has_data": False,
    }
