"""
Portfolio Risk Engine — VaR, stress scenarios, Greeks aggregation.

No external risk library. Parametric VaR uses 30-day DailyPnL history.
Stress scenarios apply delta-based P&L impact to open FuturesPosition rows.
Greeks aggregate from AutoTrade (options via Black-Scholes) + FuturesPosition (delta=±1).

All functions are read-only. No DB writes here — callers handle snapshot creation.
"""

from __future__ import annotations

import logging
import math
from typing import Dict, List

logger = logging.getLogger(__name__)

# Stress scenario shocks (fraction of spot price)
_STRESS_SCENARIOS = {
    "stress_nifty_down_3pct": -0.03,
    "stress_nifty_down_2pct": -0.02,
    "stress_nifty_down_1pct": -0.01,
    "stress_nifty_up_1pct": +0.01,
    "stress_nifty_up_2pct": +0.02,
    "stress_nifty_up_3pct": +0.03,
}


# ── VaR ───────────────────────────────────────────────────────────────────────

def compute_portfolio_var(user, confidence_99: bool = True, lookback_days: int = 30) -> Dict[str, float]:
    """
    Parametric (Gaussian) Value at Risk from DailyPnL history.

    Returns {"var_99": ₹X, "var_95": ₹Y} — the loss not expected to be
    exceeded 99% (or 95%) of the time over a 1-day horizon.

    Falls back to zeros if fewer than 5 daily P&L rows exist.
    """
    try:
        from portfolio.models import DailyPnL
        from django.utils import timezone
        import datetime

        cutoff = timezone.now().date() - datetime.timedelta(days=lookback_days)
        pnls = list(
            DailyPnL.objects.filter(user=user, date__gte=cutoff)
            .order_by("date")
            .values_list("pnl", flat=True)
        )

        if len(pnls) < 5:
            # Not enough history — use futures realized P&L instead
            from autotrade.models import FuturesPosition
            from django.db.models import Sum
            pnls_fp = list(
                FuturesPosition.objects.filter(user=user, status="CLOSED")
                .values_list("realized_pnl", flat=True)[:lookback_days]
            )
            if pnls_fp:
                pnls = [float(p) for p in pnls_fp]
            else:
                return {"var_99": 0.0, "var_95": 0.0}

        returns = [float(p) for p in pnls]
        n = len(returns)
        mean = sum(returns) / n
        variance = sum((r - mean) ** 2 for r in returns) / max(n - 1, 1)
        std = math.sqrt(variance) if variance > 0 else 1.0

        # Z-scores for confidence levels
        z_99 = 2.326  # 99% one-tail
        z_95 = 1.645  # 95% one-tail

        var_99 = abs(mean - z_99 * std)
        var_95 = abs(mean - z_95 * std)

        return {"var_99": round(var_99, 2), "var_95": round(var_95, 2)}

    except Exception as exc:
        logger.debug("compute_portfolio_var failed: %s", exc)
        return {"var_99": 0.0, "var_95": 0.0}


# ── Stress scenarios ──────────────────────────────────────────────────────────

def compute_stress_scenarios(user) -> Dict[str, float]:
    """
    Compute P&L impact for six spot-move scenarios across all open FuturesPosition rows.

    Methodology (delta approximation — no full repricing):
        For each FuturesPosition:
          delta_sign = +1 (LONG) or -1 (SHORT)
          P&L_impact = delta_sign × lots × lot_size × spot × shock_pct

    For options (AutoTrade): uses stored delta from last Greeks calculation if available,
    otherwise falls back to delta = 0.5 × delta_sign (ATM assumption).

    VIX spike scenario: options-only, uses vega × Δσ (Δσ = 5pp = 0.05).
    """
    results = {k: 0.0 for k in _STRESS_SCENARIOS}
    results["stress_vix_spike"] = 0.0

    try:
        from autotrade.models import FuturesPosition, AutoTrade
        from optionchain import data_cache

        # ── Futures positions ──────────────────────────────────────────────────
        open_futures = FuturesPosition.objects.filter(user=user, status="OPEN")
        for pos in open_futures:
            delta_sign = 1.0 if pos.direction == "LONG" else -1.0
            lot_size = pos.lot_size or 65
            lots = pos.lots or 1
            entry = float(pos.entry_price or 0)

            # Get current spot from cache; fall back to entry price
            try:
                idx = pos.instrument.replace("_FUT", "").replace("_MCX", "")
                dc = data_cache.get(idx)
                spot = float(dc["spot"]) if dc and dc.get("spot") else entry
            except Exception:
                spot = entry

            for scenario_key, shock in _STRESS_SCENARIOS.items():
                pnl_impact = delta_sign * lots * lot_size * spot * shock
                results[scenario_key] += pnl_impact

        # ── Options positions (AutoTrade) ──────────────────────────────────────
        open_options = AutoTrade.objects.filter(user=user, status="OPEN")
        for trade in open_options:
            opt_type = (trade.option_type or "CE").upper()
            delta_sign = 1.0 if opt_type == "CE" else -1.0
            qty = trade.quantity or 1
            entry = float(trade.entry_price or 0)

            try:
                dc = data_cache.get(trade.index)
                spot = float(dc["spot"]) if dc and dc.get("spot") else float(trade.entry_price)
                vix = float(dc.get("vix", 15)) if dc else 15
            except Exception:
                spot, vix = float(trade.entry_price or 100), 15

            # Approximate delta (ATM = 0.5)
            approx_delta = 0.5 * delta_sign

            for scenario_key, shock in _STRESS_SCENARIOS.items():
                pnl_impact = approx_delta * qty * spot * shock
                results[scenario_key] += pnl_impact

            # VIX spike: vega × Δσ (Δσ = 5pp)
            try:
                sigma = (vix / 100) * 0.78
                T = max(3, 1) / 365.0
                vega = _approx_vega(spot, float(trade.strike), T, sigma) * qty
                results["stress_vix_spike"] += vega * 0.05
            except Exception:
                pass

    except Exception as exc:
        logger.debug("compute_stress_scenarios failed: %s", exc)

    return {k: round(v, 2) for k, v in results.items()}


def _approx_vega(S: float, K: float, T: float, sigma: float) -> float:
    """Black-Scholes vega (no external library)."""
    if S <= 0 or K <= 0 or T <= 0 or sigma <= 0:
        return 0.0
    d1 = (math.log(S / K) + (0.065 + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    phi = math.exp(-0.5 * d1 ** 2) / math.sqrt(2 * math.pi)
    return S * phi * math.sqrt(T)


# ── Greeks aggregation ────────────────────────────────────────────────────────

def aggregate_portfolio_greeks(user) -> Dict[str, float]:
    """
    Net portfolio Greeks across open AutoTrade (options) + FuturesPosition (futures).

    Futures: delta = ±1 × lots × lot_size, theta=0, vega=0, gamma=0.
    Options: full BS Greeks per position.
    """
    net = {"delta": 0.0, "theta": 0.0, "vega": 0.0, "gamma": 0.0}

    try:
        from autotrade.models import AutoTrade, FuturesPosition
        from optionchain import data_cache

        # Options Greeks
        try:
            from optionchain.services import _bs_greeks
            open_options = AutoTrade.objects.filter(user=user, status="OPEN")
            for trade in open_options:
                try:
                    dc = data_cache.get(trade.index)
                    spot = float(dc["spot"]) if dc and dc.get("spot") else 0
                    vix = float(dc.get("vix", 15)) if dc else 15
                    sigma = (vix / 100) * 0.78
                    T = 3 / 365.0
                    greeks = _bs_greeks(S=spot, K=float(trade.strike), T=T, sigma=sigma, opt=trade.option_type)
                    qty = trade.quantity or 1
                    net["delta"] += greeks.get("delta", 0) * qty
                    net["theta"] += greeks.get("theta", 0) * qty
                    net["vega"] += greeks.get("vega", 0) * qty
                    net["gamma"] += greeks.get("gamma", 0) * qty
                except Exception:
                    pass
        except ImportError:
            pass

        # Futures delta (delta = ±lot_size per lot)
        open_futures = FuturesPosition.objects.filter(user=user, status="OPEN")
        for pos in open_futures:
            delta_sign = 1.0 if pos.direction == "LONG" else -1.0
            lot_size = pos.lot_size or 65
            # Futures delta in index points — 1 futures contract = 1 index point × lot_size
            net["delta"] += delta_sign * (pos.lots or 1) * lot_size * 0.01  # scaled to match option delta units

    except Exception as exc:
        logger.debug("aggregate_portfolio_greeks failed: %s", exc)

    return {k: round(v, 4) for k, v in net.items()}


# ── Full risk summary ─────────────────────────────────────────────────────────

def get_risk_summary(user) -> dict:
    """
    Combine VaR + stress scenarios + Greeks into a single risk dict for the dashboard.
    """
    try:
        from autotrade.models import FuturesPosition, AutoTrade
        from django.db.models import Sum

        var_data = compute_portfolio_var(user)
        stress = compute_stress_scenarios(user)
        greeks = aggregate_portfolio_greeks(user)

        open_futures = FuturesPosition.objects.filter(user=user, status="OPEN")
        open_options = AutoTrade.objects.filter(user=user, status="OPEN")
        total_open = open_futures.count() + open_options.count()

        margin_agg = open_futures.aggregate(total=Sum("margin_used"))
        total_margin = float(margin_agg["total"] or 0)

        unrealized_agg = open_futures.aggregate(total=Sum("unrealized_pnl"))
        total_unrealized = float(unrealized_agg["total"] or 0)

        return {
            **var_data,
            **stress,
            **{f"net_{k}": v for k, v in greeks.items()},
            "open_positions": total_open,
            "total_margin_used": total_margin,
            "total_unrealized_pnl": total_unrealized,
        }

    except Exception as exc:
        logger.warning("get_risk_summary failed: %s", exc)
        return {
            "var_99": 0, "var_95": 0,
            "stress_nifty_down_3pct": 0, "stress_nifty_down_2pct": 0,
            "stress_nifty_down_1pct": 0, "stress_nifty_up_1pct": 0,
            "stress_nifty_up_2pct": 0, "stress_nifty_up_3pct": 0,
            "stress_vix_spike": 0, "open_positions": 0,
            "total_margin_used": 0, "total_unrealized_pnl": 0,
            "net_delta": 0, "net_theta": 0, "net_vega": 0, "net_gamma": 0,
        }
