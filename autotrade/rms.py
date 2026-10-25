"""
Risk Management System — every order passes through these checks before execution.
Returns (approved: bool, reason: str, adjusted_lots: int)
"""

import logging
from typing import Tuple

from autotrade.futures_config import FUTURES_META, get_futures_config  # noqa: F401

logger = logging.getLogger(__name__)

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
            # Sizing statistics come from the execution-authoritative source
            # only (TREND); secondary engines never place orders.
            strategy_source="TREND",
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


def _cancel_broker_orders(user) -> dict:
    """Cancel this app's working BUY orders at the broker and verify the result
    from a fresh order book.

    Only BUYs are cancelled: a working SELL is a stop or target protecting an
    open position, and cancelling it without selling the position would leave
    it unprotected. Only this app's own BUYs (``TA`` tag, or a buy order id
    recorded on one of this user's live trades) are touched.

    Returns {"attempted", "cancelled", "verified", "errors", "skipped"} —
    ``verified`` is True only when a fresh order book read after the cancels
    shows none of them still working (or there was nothing to cancel)."""
    from autotrade.models import AutoTrade
    from autotrade.services.live_policy import broker_live_block
    from autotrade.services.order_outcome import is_working, order_row

    out = {"attempted": 0, "cancelled": 0, "verified": False, "errors": [], "skipped": ""}
    profile = getattr(user, "autotrade_profile", None)
    if profile is None:
        out.update(verified=True, skipped="no AutoTrade profile")
        return out
    live_rows = AutoTrade.objects.filter(user=user, paper_trade=False).exclude(
        status__in=("CLOSED", "FAILED", "CANCELLED"))
    if profile.paper_mode and not live_rows.exists():
        out.update(verified=True, skipped="paper mode, no live trades")
        return out
    _broker_block = broker_live_block(profile)
    if _broker_block:
        out["errors"].append(f"cannot cancel at the broker: {_broker_block}")
        return out
    if not profile.upstox_access_token:
        out["errors"].append("no Upstox token — broker orders not checked or cancelled")
        return out

    from autotrade.services.upstox_orders import UpstoxOrderService

    svc = UpstoxOrderService(profile.upstox_access_token)
    own_ids = {str(i) for i in live_rows.exclude(buy_order_id="").values_list("buy_order_id", flat=True)}
    ok, book = svc.get_order_book_checked()
    if not ok:
        out["errors"].append("order book unreadable — no orders cancelled; check the broker")
        return out
    targets = [
        str(o.get("order_id")) for o in book
        if o.get("order_id") and is_working(o)
        and str(o.get("transaction_type") or "").upper() == "BUY"
        and (str(o.get("tag") or "").startswith("TA") or str(o.get("order_id")) in own_ids)
    ]
    for oid in targets:
        out["attempted"] += 1
        resp = svc.cancel_order(oid)
        if isinstance(resp, dict) and resp.get("status") == "success":
            out["cancelled"] += 1
        else:
            out["errors"].append(f"cancel {oid}: {str((resp or {}).get('message') if isinstance(resp, dict) else resp)[:120]}")
    if not targets:
        out["verified"] = True
        return out
    ok2, book2 = svc.get_order_book_checked()
    if not ok2:
        out["errors"].append("order book unreadable after cancel — cancels not verified")
        return out
    # missing from the fresh book counts as not verified
    still = [oid for oid in targets if order_row(book2, oid) is None or is_working(order_row(book2, oid))]
    if still:
        out["errors"].append(f"still working at the broker: {', '.join(still)}")
    out["verified"] = not still and out["cancelled"] == len(targets)
    return out


def run_emergency_stop(user) -> dict:
    """Emergency stop, in three separate steps, reporting what really happened:

    1. Disable new entries — always, first, and durable: AutoTrade off and the
       kill switch set (every live entry path refuses while it is set).
    2. Cancel this app's working BUY orders at the broker, verified from a
       fresh order book (``_cancel_broker_orders``). Stops/targets are kept.
    3. Positions: a PAPER trade is closed at a real quote through the normal
       paper close (no quote → it stays OPEN). A LIVE position is NOT sold —
       there is no approved emergency-liquidation policy — and is never marked
       CLOSED here: it stays OPEN, managed by its stop / exits / day-end close,
       and is marked ``KILL_UNRESOLVED`` so no new live entry is taken until
       it is confirmed closed at the broker.
    Futures positions are not touched (futures trading was removed).

    Fail-closed (24 Oct 2026): the entry block is written with retries and
    read back; if it can't be confirmed in the database a cache fallback flag
    is set (``live_policy`` honours both) and the failure is alerted. A second
    concurrent run only re-applies step 1 and reports "already in progress".
    Nothing here ever raises to the caller."""
    from autotrade.models import AutoTrade, KillSwitchLog
    from autotrade.services.live_policy import KILL_UNRESOLVED_MARK
    from autotrade.services.safety_alerts import safety_alert

    errors = []
    # 1. entries off — persisted and confirmed, before anything else
    entries_disabled = _disable_entries(user, errors)
    if not entries_disabled:
        safety_alert(
            f"kill_failed:{user.pk}",
            f"KILL SWITCH for user {user.pk} could NOT be confirmed in the database ({'; '.join(errors)[:200]}). "
            "A cache fallback block was attempted. Check the database NOW and set kill_switch in Django admin; "
            "no new live entries should be taken until it shows as set.",
            user=user,
        )

    from django.core.cache import cache

    run_key = f"kill_run:{user.pk}"
    if cache.add(run_key, 1, 120) is False:
        return {
            "entries_disabled": entries_disabled, "in_progress": True,
            "options_closed": 0, "futures_closed": 0, "paper_left_open": [], "live_left_open": [],
            "live_unprotected": [], "broker_orders_attempted": 0, "broker_orders_cancelled": 0,
            "broker_cancel_verified": False,
            "errors": errors + ["another kill-switch run is already in progress — this run only re-applied the entry block"],
            "total": 0,
        }
    try:
        return _emergency_steps(user, entries_disabled, errors, AutoTrade, KillSwitchLog,
                                KILL_UNRESOLVED_MARK, safety_alert)
    finally:
        cache.delete(run_key)


def _disable_entries(user, errors) -> bool:
    """Write AutoTrade off + kill switch, read it back; fallback flag if unconfirmed."""
    import time as _time

    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import KILL_FALLBACK_KEY

    for attempt in range(3):
        try:
            AutoTradeProfile.objects.filter(user=user).update(
                enabled=False, kill_switch=True, kill_switch_reason="Emergency stop (kill switch)",
            )
            row = AutoTradeProfile.objects.filter(user=user).values_list("kill_switch", "enabled").first()
            if row is None:
                errors.append("no AutoTrade profile — nothing to trade with")
                return True
            if row[0] and not row[1]:
                return True
            errors.append("kill switch write not visible on read-back")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"kill switch write failed (attempt {attempt + 1}): {str(exc)[:120]}")
        _time.sleep(0.2 * (attempt + 1))
    try:
        from django.core.cache import cache

        cache.set(KILL_FALLBACK_KEY.format(uid=user.pk), 1, None)
        if cache.get(KILL_FALLBACK_KEY.format(uid=user.pk)):
            errors.append("database block unconfirmed — cache fallback block set")
        else:
            errors.append("database block unconfirmed AND cache fallback could not be set")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cache fallback failed: {str(exc)[:120]}")
    return False


def _emergency_steps(user, entries_disabled, errors, AutoTrade, KillSwitchLog, KILL_UNRESOLVED_MARK,
                     safety_alert) -> dict:
    # 2. broker BUY orders
    try:
        broker = _cancel_broker_orders(user)
    except Exception as exc:  # noqa: BLE001 - reported, never hidden
        logger.exception("emergency stop: broker cancel failed for user %s", user.pk)
        broker = {"attempted": 0, "cancelled": 0, "verified": False,
                  "errors": [f"broker cancel failed: {str(exc)[:160]}"], "skipped": ""}

    # 3. positions
    from autotrade.tasks import _close_trade_market

    paper_closed, paper_open, live_open, close_errors, unprotected = 0, [], [], [], []
    try:
        rows = list(AutoTrade.objects.filter(user=user).exclude(status__in=("CLOSED", "FAILED", "CANCELLED")))
    except Exception as exc:  # noqa: BLE001
        rows = []
        close_errors.append(f"open trades could not be read: {str(exc)[:120]} — check positions at the broker")
    for t in rows:
        if t.paper_trade:
            if t.status != "OPEN":
                paper_open.append(t.id)
                continue
            try:
                closed = _close_trade_market(t, "MANUAL")
            except Exception as exc:  # noqa: BLE001
                closed = False
                close_errors.append(f"paper trade #{t.id}: {str(exc)[:120]}")
            if closed:
                t.refresh_from_db(fields=["notes"])
                t.notes = (t.notes or "") + " | Kill switch: paper position closed at a live quote"
                t.save(update_fields=["notes"])
                paper_closed += 1
            else:
                paper_open.append(t.id)
            continue
        live_open.append(t.id)
        if not (t.sl_order_id and t.sl_verified):
            unprotected.append(t.id)
        if KILL_UNRESOLVED_MARK not in (t.notes or ""):
            t.notes = (t.notes or "") + (
                f" | {KILL_UNRESOLVED_MARK}: kill switch did not sell this live position (no liquidation "
                "policy) — it stays OPEN under its stop/exits; no new live entries until it is closed"
            )
            try:
                t.save(update_fields=["notes"])
            except Exception as exc:  # noqa: BLE001
                close_errors.append(f"live trade #{t.id}: marker not saved ({str(exc)[:80]})")

    if live_open or not broker["verified"] or close_errors:
        safety_alert(
            f"kill_result:{user.pk}",
            f"Kill switch for user {user.pk}: live positions NOT sold {live_open} "
            f"(without a confirmed stop: {unprotected}); app BUY cancels {broker['cancelled']}/"
            f"{broker['attempted']} verified={broker['verified']}. "
            + ("Problems: " + "; ".join(broker["errors"] + close_errors)[:300] + ". " if broker["errors"] or close_errors else "")
            + "Exit or protect the live positions in the Upstox app if needed.",
            user=user,
        )
    if live_open or not broker["verified"]:
        logger.critical(
            "EMERGENCY STOP user %s: live positions left open %s; broker cancels verified=%s errors=%s",
            user.pk, live_open, broker["verified"], broker["errors"],
        )

    try:
        KillSwitchLog.objects.create(
            user=user,
            reason=("Manual kill switch — paper closed %d, live left open %s, broker cancels %d/%d verified=%s"
                    % (paper_closed, live_open, broker["cancelled"], broker["attempted"], broker["verified"]))[:255],
            options_closed=paper_closed,
            futures_closed=0,
        )
    except Exception as exc:  # noqa: BLE001
        close_errors.append(f"kill-switch log not written: {str(exc)[:80]}")

    return {
        "entries_disabled": entries_disabled,
        "in_progress": False,
        "live_unprotected": unprotected,
        "options_closed": paper_closed,
        "futures_closed": 0,
        "paper_left_open": paper_open,
        "live_left_open": live_open,
        "broker_orders_attempted": broker["attempted"],
        "broker_orders_cancelled": broker["cancelled"],
        "broker_cancel_verified": broker["verified"],
        "errors": errors + broker["errors"] + close_errors,
        "total": paper_closed,
    }
