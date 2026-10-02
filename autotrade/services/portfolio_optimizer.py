"""
Portfolio Optimizer — Kelly Criterion sizing, drawdown guard, correlation risk.

Usage:
    from autotrade.services.portfolio_optimizer import (
        get_portfolio_health,
        compute_kelly_sizing,
    )
    health = get_portfolio_health(user)
    rec = compute_kelly_sizing(user, index="NIFTY")
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


# ── Kelly Criterion ────────────────────────────────────────────────────────────

def kelly_lots(
    win_rate: float,        # 0-100
    avg_win_pct: float,     # average winning trade P&L %
    avg_loss_pct: float,    # average losing trade P&L % (positive number)
    capital: float,         # reference capital in ₹
    lot_size: int,          # lots × lot_size = qty
    lot_price: float,       # approximate premium per lot in ₹
    kelly_fraction: float = 0.25,  # fractional Kelly (0.25 = quarter Kelly)
) -> int:
    """
    Full Kelly: f* = (p * b - q) / b
    where p = win rate, q = 1-p, b = avg_win / avg_loss (profit ratio)

    Returns recommended lots (minimum 1, maximum capped by capital).
    """
    if avg_loss_pct <= 0 or win_rate <= 0 or capital <= 0 or lot_price <= 0:
        return 1

    p = win_rate / 100.0
    q = 1.0 - p
    b = avg_win_pct / avg_loss_pct  # profit ratio

    full_kelly = (p * b - q) / b if b > 0 else 0

    if full_kelly <= 0:
        return 1  # no edge — still trade 1 lot minimum

    fractional_kelly = full_kelly * kelly_fraction
    # Convert to lots: fraction of capital × capital / cost_per_lot
    capital_to_risk = capital * fractional_kelly
    recommended = max(1, int(capital_to_risk / lot_price))

    # Safety cap: never risk more than 10% of capital in one trade
    max_by_capital = max(1, int(capital * 0.10 / lot_price))
    return min(recommended, max_by_capital)


# ── Portfolio health ──────────────────────────────────────────────────────────

def get_portfolio_health(user) -> dict:
    """
    Returns a health dict for the portfolio optimizer UI.

    {
        "drawdown_pct":       current drawdown from peak (%)
        "drawdown_alert":     "none" | "warning" | "halt"
        "open_longs":         count of open LONG futures positions
        "open_shorts":        count of open SHORT futures positions
        "correlation_risk":   "low" | "medium" | "high"
        "correlation_pct":    % of positions in dominant direction
        "kelly_nifty":        recommended lots for NIFTY (from regime win rate)
        "kelly_banknifty":    recommended lots for BANKNIFTY
        "kelly_sensex":       recommended lots for SENSEX
        "cfg_kelly_fraction": user's configured kelly fraction
        "cfg_max_drawdown":   user's configured max drawdown %
        "total_realized_pnl": total realized P&L from FuturesPosition
        "open_positions":     count
    }
    """
    try:
        from autotrade.models import PortfolioOptConfig, FuturesPosition
        from portfolio.models import Portfolio

        cfg, _ = PortfolioOptConfig.objects.get_or_create(user=user)
        capital = float(cfg.reference_capital)

        # Current open positions
        open_pos = FuturesPosition.objects.filter(user=user, status="OPEN")
        open_longs = open_pos.filter(direction="LONG").count()
        open_shorts = open_pos.filter(direction="SHORT").count()
        total_open = open_longs + open_shorts

        # Correlation risk
        if total_open >= 2:
            dominant = max(open_longs, open_shorts)
            corr_pct = round(dominant / total_open * 100)
            if corr_pct >= 80:
                corr_risk = "high"
            elif corr_pct >= 60:
                corr_risk = "medium"
            else:
                corr_risk = "low"
        else:
            corr_pct = 100 if total_open == 1 else 50
            corr_risk = "low"

        # Drawdown from peak using FuturesPosition realized P&L
        from django.db.models import Sum
        realized_sum = FuturesPosition.objects.filter(
            user=user, status="CLOSED"
        ).aggregate(total=Sum("realized_pnl"))["total"] or 0
        realized_pnl = float(realized_sum)

        # Rough drawdown: if running P&L went below 0 from its peak
        try:
            portfolio = Portfolio.objects.get(user=user)
            drawdown_pct = float(portfolio.max_drawdown or 0)
        except Exception:
            drawdown_pct = 0.0

        # Drawdown alert level
        if drawdown_pct >= cfg.drawdown_halt_pct:
            dd_alert = "halt"
        elif drawdown_pct >= cfg.max_drawdown_pct:
            dd_alert = "warning"
        else:
            dd_alert = "none"

        # Kelly recommendations per index
        kelly_rec = {}
        for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
            try:
                kelly_rec[idx.lower()] = compute_kelly_sizing(user, idx, cfg=cfg)
            except Exception:
                kelly_rec[idx.lower()] = 1

        return {
            "drawdown_pct": round(drawdown_pct, 2),
            "drawdown_alert": dd_alert,
            "open_longs": open_longs,
            "open_shorts": open_shorts,
            "correlation_risk": corr_risk,
            "correlation_pct": corr_pct,
            "kelly_nifty": kelly_rec.get("nifty", 1),
            "kelly_banknifty": kelly_rec.get("banknifty", 1),
            "kelly_sensex": kelly_rec.get("sensex", 1),
            "cfg_kelly_fraction": cfg.kelly_fraction,
            "cfg_max_drawdown": cfg.max_drawdown_pct,
            "total_realized_pnl": realized_pnl,
            "open_positions": total_open,
            "enabled": cfg.enabled,
        }

    except Exception as exc:
        logger.warning("get_portfolio_health failed: %s", exc)
        return {
            "drawdown_pct": 0, "drawdown_alert": "none",
            "open_longs": 0, "open_shorts": 0,
            "correlation_risk": "low", "correlation_pct": 50,
            "kelly_nifty": 1, "kelly_banknifty": 1, "kelly_sensex": 1,
            "cfg_kelly_fraction": 0.25, "cfg_max_drawdown": 15.0,
            "total_realized_pnl": 0, "open_positions": 0,
            "enabled": True,
        }


def compute_kelly_sizing(user, index: str, cfg=None) -> int:
    """
    Recommend number of lots for the next trade on this index.
    Reads RegimeAccuracy for the current regime to get expected win rate.
    Falls back to 30-day TradeSignal history if regime data is thin.
    """
    try:
        from autotrade.models import PortfolioOptConfig
        from marketdata.models import RegimeAccuracy, get_index_config

        if cfg is None:
            cfg, _ = PortfolioOptConfig.objects.get_or_create(user=user)

        if not cfg.enabled:
            return 1

        capital = float(cfg.reference_capital)
        idx_cfg = get_index_config(index)
        lot_size = idx_cfg.get("lot_size", 65)

        # Get current regime win rate from RegimeAccuracy
        from marketdata.models import RegimeRecord
        recent_regime = RegimeRecord.objects.filter(
            index=index.upper()
        ).order_by("-timestamp").first()

        win_rate = 50.0
        avg_win = 35.0
        avg_loss = 25.0

        if recent_regime:
            ra = RegimeAccuracy.objects.filter(
                index=index.upper(), regime=recent_regime.regime
            ).first()
            if ra and ra.sample_size >= 5:
                win_rate = float(ra.win_rate)
                avg_win = max(15.0, float(ra.avg_pnl_pct) if ra.avg_pnl_pct > 0 else 35.0)
                avg_loss = max(10.0, abs(ra.avg_pnl_pct) if ra.avg_pnl_pct < 0 else 25.0)
        else:
            # Fallback: 30-day TradeSignal history
            from accounts.models import TradeSignal
            from django.utils import timezone
            import datetime
            ago = timezone.now() - datetime.timedelta(days=30)
            resolved = list(TradeSignal.objects.filter(
                index=index.upper(),
                strategy_source="TREND",  # execution-authoritative source only
                generated_at__gte=ago,
                outcome__in=("WIN_T1", "WIN_T2", "LOSS", "EXPIRED"),
            ).values("outcome", "pnl_pct"))
            if resolved:
                wins = [t for t in resolved if t["outcome"] in ("WIN_T1", "WIN_T2")]
                losses = [t for t in resolved if t["outcome"] in ("LOSS",)]
                win_rate = len(wins) / len(resolved) * 100
                avg_win = sum(float(t.get("pnl_pct") or 0) for t in wins) / max(1, len(wins))
                avg_loss = abs(sum(float(t.get("pnl_pct") or 0) for t in losses) / max(1, len(losses)))

        # Approximate lot cost (ATM premium × lot_size)
        from marketdata.models_indicators import VIXIndicator
        try:
            vix_row = VIXIndicator.objects.order_by("-date").first()
            vix = float(vix_row.vix_value) if vix_row else 15.0
            import math
            spot = {"NIFTY": 24000, "BANKNIFTY": 52000, "SENSEX": 79000}.get(index.upper(), 24000)
            atm_prem = max(50, (spot * vix / 100 * math.sqrt(5 / 365)) / 2.5)
            lot_price = atm_prem * lot_size
        except Exception:
            lot_price = 6500  # ₹100 prem × 65 lot_size approx

        lots = kelly_lots(
            win_rate=win_rate,
            avg_win_pct=avg_win,
            avg_loss_pct=avg_loss,
            capital=capital,
            lot_size=lot_size,
            lot_price=lot_price,
            kelly_fraction=cfg.kelly_fraction,
        )

        # Drawdown guard: halve lots if in warning zone
        from portfolio.models import Portfolio
        try:
            portfolio = Portfolio.objects.get(user=user)
            dd = float(portfolio.max_drawdown or 0)
            if dd >= cfg.drawdown_halt_pct:
                return 0  # halt
            elif dd >= cfg.max_drawdown_pct:
                lots = max(1, lots // 2)
        except Exception:
            pass

        return max(1, lots)

    except Exception as exc:
        logger.warning("compute_kelly_sizing(%s) failed: %s", index, exc)
        return 1
