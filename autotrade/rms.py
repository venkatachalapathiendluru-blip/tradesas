"""
Risk Management System — every order passes through these checks before execution.
Returns (approved: bool, reason: str, adjusted_lots: int)
"""

import logging
from typing import Tuple

logger = logging.getLogger(__name__)

FUTURES_META = {
    "NIFTY_FUT":      {"lot_size": 65,  "margin_pct": 0.10},
    "BANKNIFTY_FUT":  {"lot_size": 15,  "margin_pct": 0.12},
    "SENSEX_FUT":     {"lot_size": 10,  "margin_pct": 0.10},
    "FINNIFTY_FUT":   {"lot_size": 25,  "margin_pct": 0.11},
    "MIDCPNIFTY_FUT": {"lot_size": 75,  "margin_pct": 0.12},
}

CORRELATED = {
    "NIFTY_FUT":     ["FINNIFTY_FUT", "MIDCPNIFTY_FUT"],
    "BANKNIFTY_FUT": ["FINNIFTY_FUT"],
}


class RiskManagementSystem:
    def __init__(self, user, profile, portfolio=None):
        self.user      = user
        self.profile   = profile
        self.portfolio = portfolio

    def check_all(self, direction: str, lots: int, instrument: str,
                  entry_price: float, max_daily_loss: float = 3000,
                  max_drawdown_pct: float = 10, max_open_trades: int = 2) -> Tuple[bool, str, int]:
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
        is_open = (
            now.weekday() < 5 and
            ((now.hour == 9 and now.minute >= 15) or
             (10 <= now.hour <= 14) or
             (now.hour == 15 and now.minute <= 30))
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


def run_emergency_stop(user) -> dict:
    """Cancel all open orders and close all positions for a user. Returns summary."""
    from autotrade.models import AutoTrade, FuturesPosition, KillSwitchLog
    from django.utils import timezone

    options_closed = 0
    futures_closed = 0

    # Close all option auto-trades
    for t in AutoTrade.objects.filter(user=user, status="OPEN"):
        t.status = "CLOSED"
        t.exit_reason = "KILL"
        t.notes = "Kill switch activated"
        t.closed_at = timezone.now()
        t.save(update_fields=["status", "exit_reason", "notes", "closed_at"])
        options_closed += 1

    # Close all futures positions
    for pos in FuturesPosition.objects.filter(user=user, status="OPEN"):
        pos.status = "CLOSED"
        pos.exit_reason = "KILL"
        pos.notes = "Kill switch activated"
        pos.closed_at = timezone.now()
        pos.save(update_fields=["status", "exit_reason", "notes", "closed_at"])
        futures_closed += 1

    # Disable autotrade
    try:
        profile = user.autotrade_profile
        profile.enabled = False
        profile.futures_enabled = False
        profile.save(update_fields=["enabled", "futures_enabled"])
    except Exception:
        pass

    # Log it
    KillSwitchLog.objects.create(
        user=user,
        reason="Manual kill switch",
        options_closed=options_closed,
        futures_closed=futures_closed,
    )

    return {
        "options_closed": options_closed,
        "futures_closed": futures_closed,
        "total": options_closed + futures_closed,
    }
