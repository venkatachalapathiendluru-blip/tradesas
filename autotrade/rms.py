"""
Risk Management System — every order passes through these checks before execution.
Returns (approved: bool, reason: str, adjusted_lots: int)
"""

import logging
from typing import Tuple

logger = logging.getLogger(__name__)

FUTURES_META = {
    "NIFTY_FUT": {"lot_size": 65, "margin_pct": 0.10},
    "BANKNIFTY_FUT": {"lot_size": 30, "margin_pct": 0.12},
    "SENSEX_FUT": {"lot_size": 20, "margin_pct": 0.10},
    "FINNIFTY_FUT": {"lot_size": 25, "margin_pct": 0.11},
    "MIDCPNIFTY_FUT": {"lot_size": 75, "margin_pct": 0.12},
}

CORRELATED = {
    "NIFTY_FUT": ["FINNIFTY_FUT", "MIDCPNIFTY_FUT"],
    "BANKNIFTY_FUT": ["FINNIFTY_FUT"],
}


class RiskManagementSystem:
    def __init__(self, user, profile, portfolio=None):
        self.user = user
        self.profile = profile
        self.portfolio = portfolio

    def check_all(
        self,
        direction: str,
        lots: int,
        instrument: str,
        entry_price: float,
        max_daily_loss: float = 3000,
        max_drawdown_pct: float = 10,
        max_open_trades: int = 2,
    ) -> Tuple[bool, str, int]:
        checks = [
            lambda d, l, i, p: self._check_market_hours(d, l, i, p),
            lambda d, l, i, p: self._check_daily_loss_limit(d, l, i, p, max_daily_loss),
            lambda d, l, i, p: self._check_max_open_trades(d, l, i, p, max_open_trades),
            lambda d, l, i, p: self._check_vix_filter(d, l, i, p),
            lambda d, l, i, p: self._check_position_size(d, l, i, p),
        ]
        adjusted = lots
        for check in checks:
            ok, reason, adjusted = check(direction, adjusted, instrument, entry_price)
            if not ok:
                return False, reason, 0
        return True, "All risk checks passed", adjusted

    def _check_market_hours(self, direction, lots, instrument, price):
        import pytz, datetime

        _tz = pytz.timezone("Asia/Kolkata")
        now = datetime.datetime.now(_tz)
        is_open = now.weekday() < 5 and (
            (now.hour == 9 and now.minute >= 15)
            or (10 <= now.hour <= 14)
            or (now.hour == 15 and now.minute <= 30)
        )
        if not is_open:
            return False, "Market is closed", 0
        return True, "Market open", lots

    def _check_daily_loss_limit(self, direction, lots, instrument, price, limit):
        self.profile.reset_daily_pnl_if_needed()
        if float(self.profile.daily_pnl) <= -float(limit):
            return False, f"Daily loss limit ₹{limit:,.0f} hit", 0
        return True, "Daily loss OK", lots

    def _check_max_open_trades(self, direction, lots, instrument, price, max_trades):
        from autotrade.models import AutoTrade, FuturesPosition

        opts = AutoTrade.objects.filter(user=self.user, status="OPEN").count()
        futs = FuturesPosition.objects.filter(user=self.user, status="OPEN").count()
        total = opts + futs
        if total >= max_trades:
            return False, f"Max open trades {max_trades} reached ({total} open)", 0
        return True, f"{total} open trades", lots

    def _check_vix_filter(self, direction, lots, instrument, price):
        try:
            from marketdata.models_indicators import VIXIndicator

            row = VIXIndicator.objects.order_by("-date").first()
            vix = float(row.vix_value) if row else 15.0
            if vix > 25:
                return False, f"VIX={vix:.1f} too high for futures (limit 25)", 0
        except Exception:
            pass
        return True, "VIX OK", lots

    def _check_position_size(self, direction, lots, instrument, price):
        if not self.portfolio:
            return True, "No portfolio — skip size check", lots
        capital = float(getattr(self.portfolio, "initial_capital", 100000))
        meta = FUTURES_META.get(instrument, {})
        lot_size = meta.get("lot_size", 65)
        margin_pct = meta.get("margin_pct", 0.12)
        max_margin = capital * 0.40
        required = price * lots * lot_size * margin_pct
        if required > max_margin:
            max_lots = max(1, int(max_margin / (price * lot_size * margin_pct)))
            return True, f"Reduced {lots}→{max_lots} lots (40% capital limit)", max_lots
        return True, "Position size OK", lots

    def kelly_size(
        self,
        index: str,
        entry_price: float,
        lot_size: int,
        capital: float | None = None,
        max_lots: int = 10,
    ) -> dict:
        """
        Compute Kelly-optimal lot size for this user based on their signal history.
        Returns the kelly_lots() dict with recommended_lots and rationale.
        """
        if capital is None:
            capital = float(getattr(self.portfolio, "initial_capital", 100000)) if self.portfolio else 100000
        inputs = _get_user_kelly_inputs(self.user, index)
        return kelly_lots(
            win_rate=inputs["win_rate"],
            avg_win_pct=inputs["avg_win"],
            avg_loss_pct=inputs["avg_loss"],
            capital=capital,
            entry_price=entry_price,
            lot_size=lot_size,
            max_lots=max_lots,
        )


# ── Kelly Criterion Position Sizing ──────────────────────────────────────────

def kelly_criterion(win_rate: float, avg_win_pct: float, avg_loss_pct: float) -> float:
    """
    Full Kelly fraction: f* = (p*b - q) / b
      p = win probability (0-1)
      q = 1 - p (loss probability)
      b = avg_win / avg_loss ratio

    Returns a fraction of capital to risk (0-1).
    Clamped to half-Kelly (conservative) and max 0.25 (never risk >25%).
    """
    p = min(max(win_rate / 100, 0.01), 0.99)
    q = 1 - p
    b = abs(avg_win_pct) / (abs(avg_loss_pct) + 1e-9)
    full_kelly = (p * b - q) / (b + 1e-9)
    half_kelly = full_kelly / 2  # half-Kelly is standard practice
    return round(min(max(half_kelly, 0.01), 0.25), 4)


def kelly_lots(
    win_rate: float,
    avg_win_pct: float,
    avg_loss_pct: float,
    capital: float,
    entry_price: float,
    lot_size: int,
    max_lots: int = 10,
    min_lots: int = 1,
) -> dict:
    """
    Translate Kelly fraction into a concrete number of lots.

    Returns:
        {
          "kelly_fraction": 0.08,        # fraction of capital to risk
          "risk_capital": 8000,          # ₹ amount to risk
          "recommended_lots": 2,
          "cost_per_lot": 4000,          # entry_price * lot_size
          "rationale": "Half-Kelly: 8.0% of ₹1,00,000 = ₹8,000 → 2 lots"
        }
    """
    fraction = kelly_criterion(win_rate, avg_win_pct, avg_loss_pct)
    risk_capital = capital * fraction
    cost_per_lot = entry_price * lot_size
    raw_lots = risk_capital / (cost_per_lot + 1e-9)
    lots = int(min(max(round(raw_lots), min_lots), max_lots))
    return {
        "kelly_fraction": fraction,
        "risk_capital": round(risk_capital, 0),
        "recommended_lots": lots,
        "cost_per_lot": round(cost_per_lot, 0),
        "rationale": (
            f"Half-Kelly: {fraction*100:.1f}% of ₹{capital:,.0f} = "
            f"₹{risk_capital:,.0f} → {lots} lot{'s' if lots != 1 else ''}"
        ),
    }


def _get_user_kelly_inputs(user, index: str) -> dict:
    """
    Read the last 30-day win rate and avg P&L for this user's signals to
    compute dynamic Kelly sizing. Falls back to conservative defaults if no history.
    """
    try:
        from accounts.models import TradeSignal
        from django.utils import timezone
        import datetime

        cutoff = timezone.now() - datetime.timedelta(days=90)
        qs = TradeSignal.objects.filter(
            index=index,
            generated_at__gte=cutoff,
            outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
        ).exclude(pnl_pct__isnull=True)

        trades = list(qs.values_list("outcome", "pnl_pct"))
        if len(trades) < 10:
            return {"win_rate": 50.0, "avg_win": 25.0, "avg_loss": -20.0, "source": "defaults"}

        wins = [p for o, p in trades if o in ("WIN_T1", "WIN_T2")]
        losses = [p for o, p in trades if o == "LOSS"]
        win_rate = len(wins) / len(trades) * 100
        avg_win = float(sum(wins) / len(wins)) if wins else 25.0
        avg_loss = float(sum(losses) / len(losses)) if losses else -20.0
        return {"win_rate": win_rate, "avg_win": avg_win, "avg_loss": avg_loss, "source": "history"}
    except Exception:
        return {"win_rate": 50.0, "avg_win": 25.0, "avg_loss": -20.0, "source": "defaults"}


def _cancel_broker_orders(user) -> int:
    """Cancel live open orders on broker side. Returns count of cancelled orders."""
    from autotrade.models import AutoTrade

    cancelled = 0
    try:
        profile = user.autotrade_profile
        if profile.paper_mode or not profile.upstox_access_token:
            return 0

        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(profile.upstox_access_token)
        # Cancel all open orders for the user
        open_orders = svc.get_open_orders()
        for order in open_orders or []:
            oid = str(order.get("order_id") or order.get("id") or "")
            if oid:
                try:
                    svc.cancel_order(oid)
                    cancelled += 1
                except Exception:
                    pass
    except Exception:
        pass
    return cancelled


def run_emergency_stop(user) -> dict:
    """Cancel live broker orders, close all DB positions, disable autotrade."""
    from autotrade.models import AutoTrade, FuturesPosition, KillSwitchLog
    from django.utils import timezone

    broker_cancelled = 0
    options_closed = 0
    futures_closed = 0

    # 1. Cancel live broker orders first (prevent fills during DB update)
    broker_cancelled = _cancel_broker_orders(user)

    # 2. Close all option auto-trades
    for t in AutoTrade.objects.filter(user=user, status="OPEN"):
        t.status = "CLOSED"
        t.exit_reason = "KILL"
        t.notes = "Kill switch activated"
        t.closed_at = timezone.now()
        t.save(update_fields=["status", "exit_reason", "notes", "closed_at"])
        options_closed += 1

    # 3. Close all futures positions
    for pos in FuturesPosition.objects.filter(user=user, status="OPEN"):
        pos.status = "CLOSED"
        pos.exit_reason = "KILL"
        pos.notes = "Kill switch activated"
        pos.closed_at = timezone.now()
        pos.save(update_fields=["status", "exit_reason", "notes", "closed_at"])
        futures_closed += 1

    # 4. Disable autotrade
    try:
        profile = user.autotrade_profile
        profile.enabled = False
        profile.futures_enabled = False
        profile.save(update_fields=["enabled", "futures_enabled"])
    except Exception:
        pass

    # 5. Log it
    KillSwitchLog.objects.create(
        user=user,
        reason="Manual kill switch",
        options_closed=options_closed,
        futures_closed=futures_closed,
    )

    return {
        "options_closed": options_closed,
        "futures_closed": futures_closed,
        "broker_orders_cancelled": broker_cancelled,
        "total": options_closed + futures_closed,
    }
