"""
Portfolio Risk Engine — VaR, stress scenarios, Greeks aggregation.

No external risk library. Parametric VaR uses 30-day DailyPnL history
(falls back to closed option trades' daily P&L). Stress scenarios and Greeks
cover open option positions (AutoTrade). Futures trading was removed
(20 Oct 2026) — the platform is for option buyers.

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
            # Not enough history — use closed option trades' P&L per day
            from django.db.models import Sum
            from django.db.models.functions import TruncDate

            from autotrade.models import AutoTrade
            pnls = list(
                AutoTrade.objects.filter(user=user, status="CLOSED", closed_at__date__gte=cutoff)
                .annotate(d=TruncDate("closed_at")).values("d").annotate(t=Sum("pnl"))
                .order_by("d").values_list("t", flat=True)
            )
            if len(pnls) < 5:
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
    Compute P&L impact for six spot-move scenarios across open option positions.

    Delta approximation (no full repricing): delta = 0.5 × (+1 CE / −1 PE),
    the ATM assumption; P&L_impact = delta × qty × spot × shock_pct.

    VIX spike scenario: options-only, uses vega × Δσ (Δσ = 5pp = 0.05).
    """
    results = {k: 0.0 for k in _STRESS_SCENARIOS}
    results["stress_vix_spike"] = 0.0

    try:
        from autotrade.models import AutoTrade
        from optionchain import data_cache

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
    Net portfolio Greeks across open option positions (full BS Greeks each).
    """
    net = {"delta": 0.0, "theta": 0.0, "vega": 0.0, "gamma": 0.0}

    try:
        from autotrade.models import AutoTrade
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


    except Exception as exc:
        logger.debug("aggregate_portfolio_greeks failed: %s", exc)

    return {k: round(v, 4) for k, v in net.items()}


# ── Full risk summary ─────────────────────────────────────────────────────────

def get_risk_summary(user) -> dict:
    """
    Combine VaR + stress scenarios + Greeks into a single risk dict for the dashboard.
    """
    try:
        from autotrade.models import AutoTrade
        from autotrade.tasks import _ltp_from_cache

        var_data = compute_portfolio_var(user)
        stress = compute_stress_scenarios(user)
        greeks = aggregate_portfolio_greeks(user)

        open_options = list(AutoTrade.objects.filter(user=user, status="OPEN"))
        total_open = len(open_options)
        # An option buyer's "margin" is the premium paid; unrealised P&L uses
        # the WS-fed LTP cache only (no network call on a dashboard load).
        total_margin = total_unrealized = 0.0
        for t in open_options:
            qty, entry = t.quantity or 0, float(t.entry_price or 0)
            total_margin += entry * qty
            try:
                ltp = float(_ltp_from_cache(t.index, t.strike, t.option_type) or 0)
            except Exception:
                ltp = 0.0
            if ltp > 0:
                total_unrealized += (ltp - entry) * qty
        total_margin, total_unrealized = round(total_margin, 2), round(total_unrealized, 2)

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
