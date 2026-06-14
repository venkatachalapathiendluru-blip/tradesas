"""
Footprint Imbalance Engine — approximated from OrderFlowBar bid/ask data.

Real footprint shows buyers vs sellers at EACH PRICE LEVEL within a candle.
We approximate using LTP vs bid/ask classification from our 1-min OrderFlowBar captures.

Imbalance rule (industry standard):
  Buy Imbalance  (orange on ask side)  = buyers > sellers × 3 at a price level
  Sell Imbalance (orange on bid side)  = sellers > buyers × 3 at a price level

For option buyers:
  CE buy imbalances near ATM CE strikes = buyers hitting the ask → bullish pressure
  PE buy imbalances near ATM PE strikes = buyers hitting PE ask → bearish pressure
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta
from typing import Dict, List

from django.utils import timezone

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
IMBALANCE_RATIO = 3.0   # standard: one side must be 3× the other


def get_footprint(index: str, minutes: int = 15) -> Dict:
    """
    Compute footprint imbalances for ATM±5 strikes, last N minutes.

    Returns:
      ce_buy_imbalances  — list of CE strikes with strong buy imbalance
      ce_sell_imbalances — list of CE strikes with strong sell imbalance
      pe_buy_imbalances  — PE strikes with buy imbalance (bearish for spot)
      pe_sell_imbalances — PE strikes with sell imbalance
      net_ce_delta       — sum of CE deltas near ATM
      net_pe_delta       — sum of PE deltas near ATM
      dominant_side      — CE / PE / NEUTRAL
      imbalance_score    — 0-100 how dominant one side is
      has_data
    """
    from .models import OrderFlowBar
    from optionchain import data_cache

    idx    = index.upper()
    step   = INDEX_STEP.get(idx, 50)
    cutoff = timezone.now() - timedelta(minutes=minutes)

    cached = data_cache.get(idx)
    spot   = float(cached.get("spot", 0)) if cached else 0
    if not spot:
        return _empty_footprint()

    atm    = round(spot / step) * step
    radius = step * 5

    qs = list(
        OrderFlowBar.objects
        .filter(index=idx, timestamp__gte=cutoff)
        .filter(strike__gte=atm - radius, strike__lte=atm + radius)
        .values("strike", "side", "ltp", "volume_delta", "aggression", "delta")
    )

    if not qs:
        return _empty_footprint()

    # Group by (strike, side): accumulate buy_vol and sell_vol
    groups: Dict[tuple, Dict] = defaultdict(lambda: {"buy_vol": 0, "sell_vol": 0, "total_delta": 0})
    for r in qs:
        key  = (r["strike"], r["side"])
        aggr = float(r["aggression"] or 0)
        vd   = int(r["volume_delta"] or 0)
        if aggr > 0:
            groups[key]["buy_vol"]     += vd
        elif aggr < 0:
            groups[key]["sell_vol"]    += vd
        groups[key]["total_delta"]     += float(r["delta"] or 0)

    ce_buy_imb  = []
    ce_sell_imb = []
    pe_buy_imb  = []
    pe_sell_imb = []
    net_ce_delta = net_pe_delta = 0.0

    for (strike, side), data in groups.items():
        buy_v  = data["buy_vol"]
        sell_v = data["sell_vol"]
        delta  = data["total_delta"]
        total  = buy_v + sell_v

        if total < 20:
            continue

        buy_ratio  = buy_v  / max(sell_v, 1)
        sell_ratio = sell_v / max(buy_v,  1)

        is_buy_imb  = buy_ratio  >= IMBALANCE_RATIO
        is_sell_imb = sell_ratio >= IMBALANCE_RATIO

        rec = {
            "strike":    strike,
            "side":      side,
            "buy_vol":   buy_v,
            "sell_vol":  sell_v,
            "ratio":     round(buy_ratio if is_buy_imb else sell_ratio, 1),
            "delta":     round(delta, 0),
            "distance":  abs(strike - atm),
        }

        if side == "CE":
            net_ce_delta += delta
            if is_buy_imb:
                ce_buy_imb.append(rec)
            elif is_sell_imb:
                ce_sell_imb.append(rec)
        else:
            net_pe_delta += delta
            if is_buy_imb:
                pe_buy_imb.append(rec)
            elif is_sell_imb:
                pe_sell_imb.append(rec)

    # Sort by distance from ATM (nearest first)
    for lst in [ce_buy_imb, ce_sell_imb, pe_buy_imb, pe_sell_imb]:
        lst.sort(key=lambda x: x["distance"])

    # Dominant: bullish = more CE buy imb + PE sell imb; bearish = opposite
    bullish_signals = len(ce_buy_imb) + len(pe_sell_imb)
    bearish_signals = len(ce_sell_imb) + len(pe_buy_imb)

    total_signals = bullish_signals + bearish_signals
    if total_signals == 0:
        dominant_side   = "NEUTRAL"
        imbalance_score = 0
    elif bullish_signals > bearish_signals:
        dominant_side   = "CE"    # bullish footprint
        imbalance_score = int(bullish_signals / total_signals * 100)
    else:
        dominant_side   = "PE"    # bearish footprint
        imbalance_score = int(bearish_signals / total_signals * 100)

    return {
        "ce_buy_imbalances":  ce_buy_imb[:5],
        "ce_sell_imbalances": ce_sell_imb[:5],
        "pe_buy_imbalances":  pe_buy_imb[:5],
        "pe_sell_imbalances": pe_sell_imb[:5],
        "net_ce_delta":       round(net_ce_delta, 0),
        "net_pe_delta":       round(net_pe_delta, 0),
        "dominant_side":      dominant_side,
        "imbalance_score":    imbalance_score,
        "atm":                atm,
        "spot":               spot,
        "has_data":           True,
    }


def _empty_footprint() -> Dict:
    return {
        "ce_buy_imbalances": [], "ce_sell_imbalances": [],
        "pe_buy_imbalances": [], "pe_sell_imbalances": [],
        "net_ce_delta": 0, "net_pe_delta": 0,
        "dominant_side": "NEUTRAL", "imbalance_score": 0,
        "atm": 0, "spot": 0, "has_data": False,
    }
