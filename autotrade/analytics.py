"""Performance analytics engine for strategy deployments."""

import pytz
from decimal import Decimal
from django.utils import timezone
from django.core.cache import cache

_IST = pytz.timezone("Asia/Kolkata")


def _ist_now():
    return timezone.now().astimezone(_IST)


def _ist_day_range(day=None):
    """(start_utc, end_utc) covering one IST calendar day.

    ``closed_at__date=X`` is evaluated by the database in UTC, but every
    "today" on this page is an IST day. Those are different calendar dates for
    5.5 hours a day (00:00–05:30 IST), so an IST-day filter matched nothing
    and booked P&L vanished from the day it happened. Always filter on this
    explicit range instead of ``__date``.
    """
    import datetime as _dt

    day = day or _ist_now().date()
    start = _IST.localize(_dt.datetime.combine(day, _dt.time(0, 0)))
    start_utc = start.astimezone(_dt.timezone.utc)
    return start_utc, start_utc + _dt.timedelta(days=1)


def compute_strategy_analytics(
    deployment_id, from_date=None, to_date=None, include_charges=False
):
    """
    Compute live performance stats for a StrategyDeployment.
    Cached for 5 minutes per (deployment, from_date, to_date, include_charges).
    """
    cache_key = f"analytics:{deployment_id}:{from_date}:{to_date}:{include_charges}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    from .models import AutoTrade, StrategyDeployment

    try:
        deployment = StrategyDeployment.objects.get(id=deployment_id)
    except StrategyDeployment.DoesNotExist:
        return {"no_data": True}

    trades = AutoTrade.objects.filter(deployment_id=deployment_id, status="CLOSED")
    if from_date:
        trades = trades.filter(closed_at__date__gte=from_date)
    if to_date:
        trades = trades.filter(closed_at__date__lte=to_date)

    trade_list = list(
        trades.values(
            "pnl",
            "brokerage",
            "taxes",
            "entry_price",
            "quantity",
            "closed_at",
            "exit_price",
        )
    )

    if not trade_list:
        result = {"no_data": True, "total_trades": 0}
        cache.set(cache_key, result, 300)
        return result

    pnls = [float(t["pnl"] or 0) for t in trade_list]
    charges = [float(t["brokerage"] or 0) + float(t["taxes"] or 0) for t in trade_list]
    net_pnls = [p - c for p, c in zip(pnls, charges)] if include_charges else pnls[:]

    wins = [p for p in net_pnls if p > 0]
    losses = [p for p in net_pnls if p < 0]
    total = len(net_pnls)

    win_rate = round(len(wins) / total * 100, 2) if total else 0
    avg_winner = round(sum(wins) / len(wins), 2) if wins else 0
    avg_loser = round(sum(losses) / len(losses), 2) if losses else 0
    biggest_win = round(max(wins), 2) if wins else 0
    biggest_loss = round(min(losses), 2) if losses else 0
    gross_pnl = round(sum(pnls), 2)
    net_pnl = round(sum(net_pnls), 2)
    total_brok = round(sum(charges), 2)

    gross_wins = sum(p for p in net_pnls if p > 0)
    gross_losses = abs(sum(p for p in net_pnls if p < 0))
    profit_factor = round(gross_wins / gross_losses, 2) if gross_losses else 999.0
    rr_ratio = round(abs(avg_winner / avg_loser), 2) if avg_loser else 0

    capital = float(deployment.capital_deployed) or 1
    gross_return = round(gross_pnl / capital * 100, 2) if capital else 0

    # Average monthly return
    dated = [t for t in trade_list if t["closed_at"]]
    if len(dated) >= 2:
        first_dt = min(t["closed_at"] for t in dated)
        last_dt = max(t["closed_at"] for t in dated)
        months = max(1.0, (last_dt - first_dt).days / 30.0)
        avg_monthly = round(gross_pnl / months, 2)
    else:
        avg_monthly = gross_pnl

    # Cumulative P&L series for chart
    sorted_trades = sorted(dated, key=lambda t: t["closed_at"])
    cumulative = []
    running = 0.0
    for idx, t in enumerate(sorted_trades):
        p = float(t["pnl"] or 0)
        c = float(t["brokerage"] or 0) + float(t["taxes"] or 0)
        running += (p - c) if include_charges else p
        cumulative.append(
            {
                "date": t["closed_at"].astimezone(_IST).strftime("%Y-%m-%d"),
                "pnl": round(running, 2),
                "trade_no": idx + 1,
            }
        )

    # Last 7 trading days bar chart
    from collections import defaultdict
    import datetime

    day_pnl = defaultdict(float)
    for t in dated:
        d = t["closed_at"].astimezone(_IST).date()
        day_pnl[d] += float(t["pnl"] or 0)
    last7 = sorted(day_pnl.items())[-7:]
    bar_chart = [{"date": str(d), "pnl": round(v, 2)} for d, v in last7]

    # Most profitable trade
    best_trade = None
    if dated:
        best = max(dated, key=lambda t: float(t["pnl"] or 0))
        best_trade = {"pnl": float(best["pnl"] or 0)}

    result = {
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
        "total_brokerage": total_brok,
        "gross_return": gross_return,
        "win_rate": win_rate,
        "avg_monthly_return": avg_monthly,
        "total_trades": total,
        "wins": len(wins),
        "losses": len(losses),
        "avg_winner": avg_winner,
        "avg_loser": avg_loser,
        "biggest_win": biggest_win,
        "biggest_loss": biggest_loss,
        "rr_ratio": rr_ratio,
        "profit_factor": profit_factor,
        "cumulative_chart": cumulative,
        "bar_chart": bar_chart,
        "best_trade": best_trade,
    }
    cache.set(cache_key, result, 300)
    return result


def get_portfolio_summary(user, paper_mode=False):
    """Compute overall portfolio P&L snapshot for a user."""
    from .models import AutoTrade, StrategyDeployment
    import datetime

    today = _ist_now().date()

    # All deployments for this user/mode
    deployments = StrategyDeployment.objects.filter(user=user, paper_mode=paper_mode)
    active_deps = deployments.filter(state__in=["WAITING", "RUNNING"])

    # Open trades
    open_trades = AutoTrade.objects.filter(
        user=user, paper_trade=paper_mode, status="OPEN"
    )
    # Today's closed trades (explicit IST day range — never __date, see
    # _ist_day_range: the DB would read that as a UTC date)
    _day_start, _day_end = _ist_day_range(today)
    closed_today = AutoTrade.objects.filter(
        user=user, paper_trade=paper_mode, status="CLOSED",
        closed_at__gte=_day_start, closed_at__lt=_day_end,
    )

    # Compute live running P&L from LTP for open trades
    try:
        from .tasks import _ltp_from_cache

        def _live_pnl(t):
            ltp = _ltp_from_cache(t.index, t.strike, t.option_type)
            if ltp and t.entry_price:
                # Mark ONLY what is still open. Using `t.quantity` here
                # double-counted a T1 partial: the first half was already
                # booked into t.pnl at exit, and marking the full quantity
                # against the entry price counted that booked profit a second
                # time (a half-exited position showed ~2x its real open P&L).
                open_qty = t.remaining_open_qty()
                return (float(ltp) - float(t.entry_price)) * open_qty
            return float(t.pnl or 0)

        running_pnl = sum(_live_pnl(t) for t in open_trades)
    except Exception:
        running_pnl = sum(float(t.pnl or 0) for t in open_trades)
    booked_pnl = sum(float(t.pnl or 0) for t in closed_today)
    gross_pnl = running_pnl + booked_pnl

    # Capital deployed = sum of capital_per_lot * multiplier across active deps
    capital_deployed = sum(d.capital_deployed for d in active_deps)

    # Cumulative all-time P&L
    all_closed = AutoTrade.objects.filter(
        user=user, paper_trade=paper_mode, status="CLOSED"
    )
    all_closed = list(all_closed)
    cumulative_pnl = sum(float(t.pnl or 0) for t in all_closed)
    total_trades_all = len(all_closed)
    # Net of brokerage/taxes. `net_pnl_value()` falls back to the charge
    # derivation for rows closed before net_pnl was ever persisted, so history
    # stops reporting gross as if it were net.
    cumulative_net = sum(t.net_pnl_value() for t in all_closed)
    booked_net_today = sum(t.net_pnl_value() for t in closed_today)
    charges_all = round(cumulative_pnl - cumulative_net, 2)

    # Best performing deployment today
    best_dep = None
    best_pnl = None
    for d in active_deps:
        tp = d.today_pnl()
        if best_pnl is None or tp > best_pnl:
            best_pnl = tp
            best_dep = d

    # Virtual balance (paper mode only)
    virtual_balance = None
    virtual_balance_initial = None
    virtual_pnl_pct = None
    if paper_mode:
        try:
            from .models import AutoTradeProfile

            profile = AutoTradeProfile.objects.get(user=user)
            virtual_balance = float(profile.virtual_balance)
            virtual_balance_initial = float(profile.virtual_balance_initial)
            if virtual_balance_initial:
                virtual_pnl_pct = round(
                    (virtual_balance - virtual_balance_initial)
                    / virtual_balance_initial
                    * 100,
                    2,
                )
        except Exception:
            pass

    return {
        "gross_pnl": round(gross_pnl, 2),
        "running_pnl": round(running_pnl, 2),
        "booked_pnl": round(booked_pnl, 2),
        "booked_net_today": round(booked_net_today, 2),
        "capital_deployed": round(capital_deployed, 2),
        "active_strategies": active_deps.count(),
        "open_positions": open_trades.count(),
        "cumulative_pnl": round(cumulative_pnl, 2),
        "cumulative_net": round(cumulative_net, 2),
        "charges_paid": charges_all,
        "total_trades_all": total_trades_all,
        "best_deployment": {
            "name": best_dep.name if best_dep else "—",
            "pnl": round(best_pnl, 2) if best_pnl is not None else 0,
            "id": best_dep.id if best_dep else None,
        },
        "paper_mode": paper_mode,
        "as_of": _ist_now().strftime("%d %b %Y %H:%M IST"),
        "virtual_balance": virtual_balance,
        "virtual_balance_initial": virtual_balance_initial,
        "virtual_pnl_pct": virtual_pnl_pct,
    }


def get_pnl_calendar(user, paper_mode=False, year=None, month=None):
    """Return daily P&L data for calendar rendering."""
    from .models import AutoTrade, DailyPnLSnapshot
    from collections import defaultdict
    import datetime

    today = _ist_now().date()
    year = year or today.year
    month = month or today.month

    # Try from daily snapshots first
    snaps = DailyPnLSnapshot.objects.filter(
        user=user, paper_mode=paper_mode, date__year=year
    )
    if month:
        snaps = snaps.filter(date__month=month)
    snap_map = {
        s.date: {
            "gross": float(s.gross_pnl),
            "net": float(s.net_pnl),
            "trades": s.trades_count,
        }
        for s in snaps
    }

    # Fill in today live from AutoTrade (snapshot runs at 3:45 PM)
    _day_start, _day_end = _ist_day_range(today)
    closed_today = AutoTrade.objects.filter(
        user=user, paper_trade=paper_mode, status="CLOSED",
        closed_at__gte=_day_start, closed_at__lt=_day_end,
    )
    if closed_today.exists():
        # net_pnl_value() (not the raw column) — the column is NULL for every
        # trade closed before it was persisted, and reading it directly made
        # the net column silently report 0 and the calendar show gross.
        rows_today = list(closed_today)
        gross_today = sum(float(t.pnl or 0) for t in rows_today)
        net_today = sum(t.net_pnl_value() for t in rows_today)
        snap_map[today] = {
            "gross": round(gross_today, 2),
            "net": round(net_today, 2),
            "trades": len(rows_today),
        }

    return snap_map


def compute_daily_snapshot(user, date=None, paper_mode=False):
    """Compute and save DailyPnLSnapshot for a given date."""
    from .models import AutoTrade, DailyPnLSnapshot
    import datetime

    today = date or _ist_now().date()
    _day_start, _day_end = _ist_day_range(today)
    closed = AutoTrade.objects.filter(
        user=user, paper_trade=paper_mode, status="CLOSED",
        closed_at__gte=_day_start, closed_at__lt=_day_end,
    )
    closed = list(closed)
    gross = sum(float(t.pnl or 0) for t in closed)
    brk = sum(float(t.brokerage or 0) + float(t.taxes or 0) for t in closed)
    # Paper positions are never charged, so net comes from the per-trade
    # definition (net_pnl_value) rather than gross − charges for every mode.
    net = sum(t.net_pnl_value() for t in closed)
    wins = sum(1 for t in closed if float(t.pnl or 0) > 0)
    losses = sum(1 for t in closed if float(t.pnl or 0) < 0)

    DailyPnLSnapshot.objects.update_or_create(
        user=user,
        date=today,
        paper_mode=paper_mode,
        defaults={
            "gross_pnl": round(gross, 2),
            "net_pnl": round(net, 2),
            "brokerage": round(brk, 2),
            "trades_count": len(closed),
            "wins": wins,
            "losses": losses,
        },
    )
