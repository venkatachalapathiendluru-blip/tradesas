"""JSON API endpoints for portfolio module."""

import json
import logging

import pytz
from django.http import JsonResponse
from django.views.decorators.http import require_POST, require_GET
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import AutoTrade, AutoTradeProfile, StrategyDeployment, DailyPnLSnapshot
from .analytics import (
    compute_strategy_analytics,
    get_portfolio_summary,
    get_pnl_calendar,
    compute_daily_snapshot,
)

_IST = pytz.timezone("Asia/Kolkata")


class _DuplicatePaperContract(Exception):
    """Raised inside quick_execute's atomic block when the same contract has
    already been paper-opened today for this user. Raising (not returning)
    rolls the profile debit back with the wire-lock held."""


def _ist_now():
    return timezone.now().astimezone(_IST)


def _mode(request):
    """Return paper_mode bool from session (default = paper)."""
    return request.session.get("trading_mode", "VIRTUAL") == "VIRTUAL"


# ── Mode toggle ────────────────────────────────────────────────────────────────


# NOTE: the real trading-mode flip lives in go_live() / switch_to_virtual(),
# which change AutoTradeProfile.paper_mode + every deployment and are gated by
# live_readiness(). This endpoint only sets the session view-filter and must
# never be used to arm live trading. Defined once, at the bottom of the file.


# ── Portfolio summary ──────────────────────────────────────────────────────────


@login_required
@require_GET
def portfolio_summary(request):
    paper = _mode(request)
    summary = get_portfolio_summary(request.user, paper_mode=paper)
    return JsonResponse(summary)


# ── Deployment list ────────────────────────────────────────────────────────────


@login_required
@require_GET
def deployment_list(request):
    paper = _mode(request)
    deps = StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)
    state_filter = request.GET.get("state", "")
    if state_filter:
        deps = deps.filter(state=state_filter.upper())

    today = _ist_now().date()
    rows = []
    for d in deps:
        today_pnl = d.today_pnl()
        running = d.running_pnl()
        rows.append(
            {
                "id": d.id,
                "name": d.name,
                "index": d.index,
                "state": d.state,
                "multiplier": d.multiplier,
                "capital": float(d.capital_deployed),
                "today_pnl": round(today_pnl, 2),
                "running_pnl": round(running, 2),
                "total_pnl": float(d.total_pnl),
                "total_trades": d.total_trades,
                "deployed_at": d.deployed_at.astimezone(_IST).strftime(
                    "%d %b %Y %H:%M"
                ),
                "open_count": d.open_trades().count(),
                "paper_mode": d.paper_mode,
            }
        )
    return JsonResponse({"deployments": rows, "mode": "VIRTUAL" if paper else "LIVE"})


# ── Deployment actions ─────────────────────────────────────────────────────────


def _close_trade_locally(trade, exit_reason="MANUAL"):
    """Close a trade with local P&L accounting; restores virtual balance for paper.

    For LIVE trades this first executes the broker-side exit (cancels the
    protective SL order, market-sells the position) and only then marks the
    DB row CLOSED. Raises if the broker exit fails, so callers never record
    a phantom close while the position is still open at the broker.
    """
    from .tasks import _ltp_from_cache, _stale_mark_for_trade

    ltp = _ltp_from_cache(trade.index, trade.strike, trade.option_type)

    if not trade.paper_trade:
        from .services.live_exit import ExitResult
        from .tasks import _close_trade, _execute_live_market_exit

        _live = _execute_live_market_exit(trade, float(ltp) if ltp else None)
        if isinstance(_live, ExitResult):
            # Upstox: the broker confirmed the close — book its fill price
            # (or leave it unresolved), never a quote or stale mark.
            _close_trade(trade, _live.exit_price, exit_reason)
            trade.refresh_from_db(fields=["pnl"])
            return float(trade.pnl or 0)   # unresolved price: the remainder is not booked

    mark_source = None
    if ltp:
        exit_price = float(ltp)
    else:
        # No quote: closing at `entry_price` booked a fabricated flat ₹0 on a
        # position that may be deeply underwater. Fall back to the last mark we
        # really observed, and refuse to book a price we never had.
        exit_price, mark_source = _stale_mark_for_trade(trade)
        if not exit_price:
            raise ValueError(
                f"trade {trade.id}: no live quote and no recorded mark — "
                "cannot close without fabricating a price"
            )
    # P&L consistency: any confirmed T1 half already sits in trade.pnl; close
    # only the remaining open quantity (remaining_open_qty handles partial T1
    # fills precisely, not just the floor-half rule).
    if trade.paper_trade:
        from .services.paper_fill import exit_fill

        exit_price = exit_fill(exit_price, {}, exit_reason) or exit_price   # sells at the bid
    remaining_qty = trade.remaining_open_qty()
    pnl = round(
        float(trade.pnl or 0) + (exit_price - trade.pnl_entry_price()) * remaining_qty,
        2,
    )

    trade.status = "CLOSED"
    trade.exit_reason = exit_reason
    trade.exit_price = exit_price
    trade.pnl = pnl
    trade.apply_net_pnl()
    trade.closed_at = timezone.now()
    fields = ["status", "exit_reason", "exit_price", "pnl", "net_pnl", "closed_at"]
    if mark_source:
        trade.notes = (
            (trade.notes or "")
            + f" | {exit_reason} close at stale mark {exit_price:.2f} ({mark_source}) — no live quote"
        ).strip()
        trade.exit_trigger_ltp = exit_price
        trade.exit_trigger_source = mark_source
        trade.exit_trigger_data_source = "stale_mark"
        trade.exit_trigger_provenance = "STALE_MARK"
        fields += ["notes", "exit_trigger_ltp", "exit_trigger_source",
                   "exit_trigger_data_source", "exit_trigger_provenance"]
    trade.save(update_fields=fields)

    # Accounting MUST match tasks._close_trade exactly. This path previously
    # credited `exit_price * quantity` to the virtual balance and added to
    # `daily_pnl` directly, which (a) diverged from `cost + pnl` once a T1 half
    # had been booked — that first half was never credited here — and (b)
    # bypassed record_trade_result(), so no day reset, no trades_today, no
    # consecutive-losses and no daily-loss circuit on manual closes.
    try:
        profile = AutoTradeProfile.objects.get(user=trade.user)
        profile.record_trade_result(pnl)
        if trade.paper_trade:
            cost = float(trade.entry_price or 0) * int(trade.quantity or 0)
            profile.virtual_balance = round(
                float(profile.virtual_balance) + cost + pnl, 2
            )
            profile.save(update_fields=["virtual_balance"])
    except Exception:
        pass

    # Auto-journal: every closed trade writes its own diary entry (fail-soft)
    try:
        from .services.auto_journal import journal_trade_close

        journal_trade_close(trade)
    except Exception:
        pass

    return pnl


@login_required
@require_POST
def deployment_pause(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    if dep.state == "STOPPED":
        return JsonResponse({"error": "Strategy is stopped"}, status=400)

    dep.state = "PAUSED"
    dep.paused_at = timezone.now()
    # auto-resume next trading day
    from marketdata.views import _next_nse_trading_day
    import datetime

    dep.paused_until = _next_nse_trading_day(datetime.date.today())
    dep.save(update_fields=["state", "paused_at", "paused_until"])
    return JsonResponse({"status": "PAUSED", "resume_date": str(dep.paused_until)})


@login_required
@require_POST
def deployment_resume(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    dep.state = "WAITING"
    dep.paused_at = None
    dep.paused_until = None
    dep.save(update_fields=["state", "paused_at", "paused_until"])
    return JsonResponse({"status": "WAITING"})


@login_required
@require_POST
def deployment_stop(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    if dep.has_open_positions():
        open_pos = list(
            dep.open_trades().values(
                "id", "index", "strike", "option_type", "entry_price", "pnl", "quantity"
            )
        )
        return JsonResponse(
            {
                "blocked": True,
                "reason": "active_positions",
                "message": "Strategy has open positions. Square off first.",
                "open_positions": open_pos,
            },
            status=409,
        )

    dep.state = "STOPPED"
    dep.stopped_at = timezone.now()
    dep.save(update_fields=["state", "stopped_at"])
    return JsonResponse({"status": "STOPPED"})


@login_required
@require_POST
def deployment_squareoff(request, dep_id):
    """Square off all open positions for a deployment."""
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    open_trades = list(dep.open_trades())
    closed_count = 0
    errors = []

    for trade in open_trades:
        try:
            # _close_trade_locally executes the broker-side exit for live
            # trades itself and raises on failure, so a failed broker exit
            # lands in `errors` and the DB row stays OPEN (previously this
            # imported a non-existent helper, swallowed the ImportError, and
            # marked live trades CLOSED with the position still at the broker).
            _close_trade_locally(trade)
            closed_count += 1
        except Exception as e:
            errors.append(f"trade {trade.id}: {e}")

    dep.state = "WAITING"
    dep.save(update_fields=["state"])
    return JsonResponse({"closed": closed_count, "errors": errors})


@login_required
@require_POST
def squareoff_all(request):
    """Master square-off: close all open positions across all deployments."""
    paper = _mode(request)
    open_trades = list(AutoTrade.objects.filter(
        user=request.user, paper_trade=paper, status="OPEN"
    ))
    count = 0
    total_pnl = 0.0
    errors = []
    for trade in open_trades:
        try:
            total_pnl += _close_trade_locally(trade)
            count += 1
        except Exception as e:
            # Broker exit failed — trade stays OPEN in DB (still open at broker)
            errors.append(f"trade {trade.id}: {e}")
    # Reset all running deployments to WAITING
    StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper, state="RUNNING"
    ).update(state="WAITING")
    return JsonResponse({"closed": count, "pnl": round(total_pnl, 2), "errors": errors})


@login_required
@require_POST
def close_trade(request, trade_id):
    """Close a single standalone paper/live trade by ID."""
    try:
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
    except AutoTrade.DoesNotExist:
        return JsonResponse({"error": "Trade not found or already closed"}, status=404)

    try:
        pnl = _close_trade_locally(trade)
    except Exception as e:
        # Either the broker exit failed or there was no defensible price to
        # close at. In both cases the trade stays OPEN — still open at the
        # broker, or unpriced and awaiting reconciliation. Never a phantom CLOSED.
        return JsonResponse(
            {
                "ok": False,
                "error": f"Close failed: {e}. Position still open — no price was fabricated.",
            },
            status=502,
        )

    return JsonResponse({
        "ok": True, "pnl": pnl,
        # None = broker confirmed the close but not its fill price (unresolved)
        "exit_price": float(trade.exit_price) if trade.exit_price is not None else None,
    })


@login_required
@require_POST
def pause_all(request):
    paper = _mode(request)
    from marketdata.views import _next_nse_trading_day
    import datetime

    resume = _next_nse_trading_day(datetime.date.today())
    count = StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper, state__in=["WAITING", "RUNNING"]
    ).update(state="PAUSED", paused_at=timezone.now(), paused_until=resume)
    return JsonResponse({"paused": count})


@login_required
@require_POST
def stop_all(request):
    paper = _mode(request)
    # Block if any open positions exist
    open_count = AutoTrade.objects.filter(
        user=request.user, paper_trade=paper, status="OPEN"
    ).count()
    if open_count:
        return JsonResponse(
            {
                "blocked": True,
                "message": f"{open_count} open positions detected. Use Master Square Off first.",
            },
            status=409,
        )

    count = (
        StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)
        .exclude(state="STOPPED")
        .update(state="STOPPED", stopped_at=timezone.now())
    )
    return JsonResponse({"stopped": count})


# ── Position popup ─────────────────────────────────────────────────────────────


@login_required
@require_GET
def position_popup(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    today = _ist_now().date()

    def _trade_dict(t, is_open):
        entry_val = float(t.entry_price or 0) * int(t.quantity or 0)
        roi = round(float(t.pnl or 0) / entry_val * 100, 2) if entry_val else 0
        return {
            "id": t.id,
            "instrument": f"{t.index} {t.strike}{t.option_type}",
            "index": t.index,
            "strike": t.strike,
            "option_type": t.option_type,
            "lots": t.lots,
            "quantity": t.quantity,
            "entry_price": float(t.entry_price or 0),
            "exit_price": float(t.exit_price or 0) if t.exit_price else None,
            "sl_price": float(t.sl_price or 0),
            "target_price": float(t.target_price or 0),
            "pnl": float(t.pnl or 0),
            "roi": roi,
            "status": t.status,
            "exit_reason": t.exit_reason,
            "created_at": t.created_at.astimezone(_IST).strftime("%d %b %H:%M"),
            "closed_at": (
                t.closed_at.astimezone(_IST).strftime("%d %b %H:%M")
                if t.closed_at
                else None
            ),
        }

    open_trades = [_trade_dict(t, True) for t in dep.open_trades()]
    closed_today = [
        _trade_dict(t, False)
        for t in dep.trades.filter(status="CLOSED", closed_at__date=today)
    ]

    today_pnl = dep.today_pnl()
    running = dep.running_pnl()
    capital = float(dep.capital_deployed) or 1
    roi_today = round((today_pnl + running) / capital * 100, 2) if capital else 0

    return JsonResponse(
        {
            "deployment": {
                "id": dep.id,
                "name": dep.name,
                "state": dep.state,
                "capital": float(dep.capital_deployed),
            },
            "today_pnl": round(today_pnl, 2),
            "running_pnl": round(running, 2),
            "roi_today": roi_today,
            "open": open_trades,
            "closed_today": closed_today,
        }
    )


# ── Strategy analytics ─────────────────────────────────────────────────────────


@login_required
@require_GET
def strategy_analytics(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    period = request.GET.get("period", "month")
    include_charges = (
        request.GET.get("include_charges", request.GET.get("charges", "0")) == "1"
    )
    today = _ist_now().date()

    import datetime

    if period == "week":
        from_date = today - datetime.timedelta(days=7)
    elif period == "month":
        from_date = today.replace(day=1)
    elif period == "custom":
        try:
            from_date = datetime.date.fromisoformat(
                request.GET.get("from", str(today.replace(day=1)))
            )
            to_date = datetime.date.fromisoformat(request.GET.get("to", str(today)))
        except ValueError:
            from_date = today.replace(day=1)
            to_date = today
    else:
        from_date = dep.deployed_at.astimezone(_IST).date()

    to_date = today
    stats = compute_strategy_analytics(dep_id, from_date, to_date, include_charges)
    return JsonResponse(stats)


# ── Transaction history ────────────────────────────────────────────────────────


@login_required
@require_GET
def transaction_history(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    include_charges = (
        request.GET.get("include_charges", request.GET.get("charges", "0")) == "1"
    )
    page = int(request.GET.get("page", 1))
    limit = int(request.GET.get("limit", 15))
    offset = (page - 1) * limit

    trades = AutoTrade.objects.filter(deployment_id=dep_id).order_by("-created_at")
    total = trades.count()
    page_trades = trades[offset : offset + limit]

    running_total = 0.0
    rows = []
    for t in AutoTrade.objects.filter(deployment_id=dep_id).order_by("created_at"):
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        running_total += (pnl - charge) if include_charges else pnl

    # Re-build with cumulative for page trades
    all_trades = list(
        AutoTrade.objects.filter(deployment_id=dep_id).order_by("created_at")
    )
    cum_map = {}
    running = 0.0
    for t in all_trades:
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        running += (pnl - charge) if include_charges else pnl
        cum_map[t.id] = round(running, 2)

    rows = []
    for t in page_trades:
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        net = pnl - charge if include_charges else pnl
        rows.append(
            {
                "id": t.id,
                "instrument": f"{t.index} {t.strike}{t.option_type}",
                "lots": t.lots,
                "quantity": t.quantity,
                "entry_price": float(t.entry_price or 0),
                "exit_price": float(t.exit_price or 0) if t.exit_price else None,
                "pnl": pnl,
                "net_pnl": round(net, 2),
                "brokerage": round(charge, 2),
                "cumulative": cum_map.get(t.id, 0),
                "status": t.status,
                "exit_reason": t.exit_reason,
                "created_at": t.created_at.astimezone(_IST).strftime("%d %b %Y %H:%M"),
                "closed_at": (
                    t.closed_at.astimezone(_IST).strftime("%d %b %Y %H:%M")
                    if t.closed_at
                    else "—"
                ),
            }
        )

    return JsonResponse(
        {
            "rows": rows,
            "total": total,
            "page": page,
            "pages": (total + limit - 1) // limit,
        }
    )


# ── P&L Calendar ──────────────────────────────────────────────────────────────


@login_required
@require_GET
def pnl_calendar(request):
    import datetime

    paper = _mode(request)
    today = _ist_now().date()
    year = int(request.GET.get("year", today.year))
    month = request.GET.get("month", "")
    month = int(month) if month else None
    dep_id = request.GET.get("dep_id")

    if dep_id:
        # Ownership check — 404 if this deployment belongs to another user
        try:
            StrategyDeployment.objects.get(id=dep_id, user=request.user)
        except StrategyDeployment.DoesNotExist:
            return JsonResponse({"error": "Not found"}, status=404)
        # Strategy-level calendar from AutoTrade
        trades = AutoTrade.objects.filter(
            deployment_id=dep_id,
            user=request.user,
            status="CLOSED",
            closed_at__year=year,
        )
        if month:
            trades = trades.filter(closed_at__month=month)
        from collections import defaultdict

        day_map = defaultdict(float)
        for t in trades:
            d = t.closed_at.astimezone(_IST).date()
            day_map[str(d)] += float(t.pnl or 0)
        cal_data = {
            k: {"gross": round(v, 2), "net": round(v, 2)} for k, v in day_map.items()
        }
    else:
        snap_map = get_pnl_calendar(
            request.user, paper_mode=paper, year=year, month=month
        )
        cal_data = {str(k): v for k, v in snap_map.items()}

    # Monthly rollups
    from collections import defaultdict

    month_totals = defaultdict(float)
    for date_str, v in cal_data.items():
        m = date_str[:7]
        month_totals[m] += v.get("gross", 0)

    return JsonResponse(
        {
            "calendar": cal_data,
            "monthly": {k: round(v, 2) for k, v in month_totals.items()},
            "year": year,
            "month": month,
        }
    )


# ── Broker status ──────────────────────────────────────────────────────────────


@login_required
@require_GET
def broker_status(request):
    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({"connected": False})

    expiry_str = ""
    if profile.upstox_token_expiry:
        expiry_str = profile.upstox_token_expiry.astimezone(_IST).strftime(
            "%d %b %Y %I:%M %p"
        )

    margin_str = ""
    if profile.margin_available is not None:
        margin_str = f"₹{float(profile.margin_available):,.2f}"

    refreshed_str = ""
    if profile.margin_refreshed_at:
        refreshed_str = profile.margin_refreshed_at.astimezone(_IST).strftime(
            "%H:%M IST"
        )

    return JsonResponse(
        {
            "connected": profile.is_connected,
            "paper_mode": profile.paper_mode,
            "token_expiry": expiry_str,
            "margin": margin_str,
            "refreshed_at": refreshed_str,
            "enabled": profile.enabled,
        }
    )


@login_required
@require_POST
def refresh_margin(request):
    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({"error": "No profile"}, status=404)

    if not profile.upstox_access_token:
        return JsonResponse({"error": "Broker not connected"}, status=400)

    # Shared with the Open Trades broker card: a closed funds window (00:00–
    # 05:30 IST, HTTP 423) or an expired token is reported, never saved as ₹0.
    from .services.broker_account import refresh_funds

    funds = refresh_funds(profile, force=True)
    if funds["ok"]:
        return JsonResponse(
            {"margin": funds["available"], "margin_str": f"₹{funds['available']:,.2f}"}
        )
    last = float(profile.margin_available) if profile.margin_available is not None else None
    return JsonResponse(
        {"error": funds["message"], "code": funds["code"], "last_known": last},
        status=401 if funds["code"] == "token_expired" else 503,
    )


@login_required
def broker_account(request):
    """/autotrade/api/broker-account/ — live balance + Upstox positions
    (services/broker_account.py). ``?refresh=1`` bypasses the funds cache."""
    from .services.broker_account import snapshot

    return JsonResponse(snapshot(request.user, force=request.GET.get("refresh") == "1"))


@login_required
@require_POST
def broker_exit_order(request):
    """/autotrade/api/broker-exit/ — target / stop-loss / exit now / cancel for a
    position held at Upstox (services/broker_exit.py does every safety check).
    Body: {action: target|stop|modify|unwatch|exit|cancel, instrument_key,
    price?, order_id?}"""
    from .services import broker_exit as bx

    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"ok": False, "error": "Bad request."}, status=400)
    action = body.get("action")
    key = str(body.get("instrument_key") or "")
    profile = AutoTradeProfile.objects.filter(user=request.user).first()
    try:
        if not key:
            raise bx.ExitError("Missing contract.")
        if action in ("target", "stop"):
            try:
                price = float(body.get("price"))
            except (TypeError, ValueError):
                raise bx.ExitError("Enter a price.")
            out = (bx.set_target if action == "target" else bx.set_stop)(profile, key, price)
        elif action == "modify":
            try:
                price = float(body.get("price"))
            except (TypeError, ValueError):
                raise bx.ExitError("Enter a price.")
            out = bx.modify(profile, key, str(body.get("order_id") or ""), price)
        elif action == "unwatch":
            bx._svc(profile)
            out = bx.unwatch(profile, key)
        elif action == "exit":
            out = bx.exit_now(profile, key)
        elif action == "cancel":
            out = bx.cancel(profile, key, str(body.get("order_id") or ""))
        else:
            raise bx.ExitError("Unknown action.")
    except bx.ExitError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except bx.ExitUncertain as exc:
        return JsonResponse({"ok": False, "error": str(exc), "uncertain": True}, status=409)
    except Exception:  # noqa: BLE001 - never leak a traceback to the page
        logging.getLogger(__name__).exception("broker exit %s failed for user %s", action, request.user.pk)
        return JsonResponse({"ok": False, "error": "Something went wrong — check Upstox before retrying."},
                            status=500)
    return JsonResponse(out)


# ── Order History ─────────────────────────────────────────────────────────────


@login_required
def order_history(request):
    import pytz

    from .models import AutoTrade

    page = int(request.GET.get("page", 1))
    per_page = int(request.GET.get("limit", 20))
    seg = request.GET.get("segment", "")
    status = request.GET.get("status", "")

    qs = AutoTrade.objects.filter(user=request.user).order_by("-created_at")
    if seg:
        qs = qs.filter(index=seg)
    if status:
        qs = qs.filter(status=status)

    total = qs.count()
    trades = list(qs[(page - 1) * per_page : page * per_page])

    from .tasks import _ltp_from_cache

    rows = []
    for t in trades:
        direction = "up" if t.option_type == "CE" else "down"

        # For open trades compute live running P&L from LTP
        if t.status == "OPEN":
            ltp = _ltp_from_cache(t.index, t.strike, t.option_type)
            entry = float(t.entry_price)
            if ltp and entry:
                live_pnl = round((float(ltp) - entry) * t.quantity, 2)
                live_pnl_pct = round((float(ltp) - entry) / entry * 100, 1)
                live_ltp = round(float(ltp), 2)
            else:
                live_pnl = live_pnl_pct = live_ltp = None
        else:
            live_pnl = float(t.pnl)
            # t.pnl is TOTAL rupees (points × qty) — the denominator must be
            # the full capital (entry × qty), not per-unit entry, or a +57.8%
            # trade displays as +1156.4% (entry 446.74 × qty 20, Jul 9).
            _capital = float(t.entry_price or 0) * (t.quantity or 0)
            live_pnl_pct = (
                round(float(t.pnl) / _capital * 100, 1) if _capital else None
            )
            live_ltp = float(t.exit_price) if t.exit_price else None

        # Money in / money out. spent = premium paid for the whole position;
        # received = everything sold back = spent + realised P&L (t.pnl already
        # includes a T1 half booked earlier). Open trades have no "received".
        _ist = pytz.timezone("Asia/Kolkata")
        _spent = round(float(t.entry_price or 0) * (t.quantity or 0), 2)
        _received = (
            round(_spent + float(t.pnl or 0), 2) if t.status == "CLOSED" else None
        )
        _entry_dt = t.created_at.astimezone(_ist) if t.created_at else None
        _exit_dt = t.closed_at.astimezone(_ist) if t.closed_at else None

        rows.append(
            {
                "id": t.id,
                "direction": direction,
                "instrument": f"{t.index} {t.strike} {t.option_type}",
                "entry_time": _entry_dt.strftime("%d %b %H:%M") if _entry_dt else "",
                "exit_time": _exit_dt.strftime("%d %b %H:%M") if _exit_dt else "",
                "spent": _spent,
                "received": _received,
                "index": t.index,
                "strike": t.strike,
                "option_type": t.option_type,
                "strategy_name": t.deployment.name if t.deployment else "Manual",
                "order_type": "MIS",
                "entry_price": float(t.entry_price),
                "exit_price": float(t.exit_price) if t.exit_price else live_ltp,
                "lots": t.lots,
                "qty": t.quantity,
                "buy_order_id": t.buy_order_id or "—",
                "sl_order_id": t.sl_order_id or "—",
                "segment": "F&O",
                "status": t.status,
                "status_label": (
                    "Closed"
                    if t.status == "CLOSED"
                    else ("Open" if t.status == "OPEN" else t.status.title())
                ),
                "pnl": live_pnl,
                "pnl_pct": live_pnl_pct,
                "ltp": live_ltp,
                "paper_trade": t.paper_trade,
                # IST — strftime on the aware UTC value printed 5h30m early.
                "created_at": _entry_dt.strftime("%d %b %Y") if _entry_dt else "",
                "created_time": _entry_dt.strftime("%I:%M %p") if _entry_dt else "",
                "exit_reason": t.exit_reason,
            }
        )

    return JsonResponse(
        {"rows": rows, "total": total, "page": page, "per_page": per_page}
    )


@login_required
def trade_detail(request, trade_id):
    from .models import AutoTrade

    try:
        t = AutoTrade.objects.get(id=trade_id, user=request.user)
    except AutoTrade.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    return JsonResponse(
        {
            "id": t.id,
            "instrument": f"{t.index} {t.strike} {t.option_type}",
            "index": t.index,
            "strike": t.strike,
            "option_type": t.option_type,
            "strategy_name": t.deployment.name if t.deployment else "Manual",
            "status": t.status,
            "status_label": "Successful" if t.status == "CLOSED" else t.status.title(),
            "order_type": "MIS",
            "product": "INTRADAY MIS",
            "contract": (
                f"NYKAA F&O FUT"
                if t.index not in ("NIFTY", "SENSEX", "BANKNIFTY")
                else f"{t.index} {t.option_type}"
            ),
            "exchange": "NSE",
            "buy_order_id": t.buy_order_id or "—",
            "sl_order_id": t.sl_order_id or "—",
            "entry_price": float(t.entry_price),
            "exit_price": float(t.exit_price) if t.exit_price else None,
            "sl_price": float(t.sl_price),
            "target_price": float(t.target_price),
            "lots": t.lots,
            "lot_size": t.lot_size,
            "quantity": t.quantity,
            "pnl": float(t.pnl),
            "brokerage": float(t.brokerage),
            "exit_reason": t.exit_reason,
            "paper_trade": t.paper_trade,
            "created_at": t.created_at.strftime("%I:%M %p"),
            "created_date": t.created_at.strftime("%d %b %Y"),
            "closed_at": t.closed_at.strftime("%I:%M %p") if t.closed_at else None,
            # ── trigger-quote observability (SL/TARGET telemetry) ──────────
            "trigger_quote": (
                {
                    "ltp": float(t.exit_trigger_ltp),
                    "bid": float(t.exit_trigger_bid) if t.exit_trigger_bid else None,
                    "ask": float(t.exit_trigger_ask) if t.exit_trigger_ask else None,
                    "mid": float(t.exit_trigger_mid) if t.exit_trigger_mid else None,
                    "source": t.exit_trigger_source or None,
                    "data_source": t.exit_trigger_data_source or None,
                    "instrument_key": t.exit_trigger_instrument_key or None,
                    "received_at": t.exit_trigger_received_at or None,
                    "age_s": t.exit_trigger_age_s,
                    "provenance": t.exit_trigger_provenance or None,
                }
                if t.exit_trigger_ltp is not None
                else None
            ),
            "max_favorable_ltp": float(t.max_favorable_ltp) if t.max_favorable_ltp else None,
            "max_adverse_ltp": float(t.max_adverse_ltp) if t.max_adverse_ltp else None,
        }
    )


@login_required
@require_POST
def deployment_restart(request, dep_id):
    """Per-bot Stop / Restart.

    POST body (JSON): {action: "stop" | "restart"}

    ``action=stop`` sets state=STOPPED. That blocks NEW entries only —
    ``run_algo_engine`` picks up ``state__in=["WAITING", "RUNNING"]``, while
    ``monitor_positions`` and ``monitor_open_futures`` scan open trades
    independently of deployment state, so an already-open position keeps its
    broker SL and software SL. This is what the UI promises ("Open positions
    stay open — no new orders will be placed"), so it must NOT be blocked on
    open positions.

    ``action=restart`` re-arms to WAITING and is still blocked while a position
    is open, since restarting a bot that is mid-trade is ambiguous.
    """
    from .models import StrategyDeployment

    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)

    try:
        body = json.loads(request.body or b"{}")
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    # No action sent -> legacy restart semantics (the route is named .../restart/).
    action = (body.get("action") or "restart").lower()

    if action == "stop":
        if dep.state == "STOPPED":
            return JsonResponse({"status": "STOPPED", "ok": True, "already": True})
        dep.state = "STOPPED"
        dep.stopped_at = timezone.now()
        dep.save(update_fields=["state", "stopped_at"])
        return JsonResponse(
            {
                "status": "STOPPED",
                "ok": True,
                "message": "Stopped — no new orders will be placed.",
                "open_positions": dep.open_trades().count(),
            }
        )

    if action in ("restart", "start", "resume"):
        if dep.has_open_positions():
            return JsonResponse(
                {"error": "Square off open positions first", "blocked": True}, status=400
            )
        dep.state = "WAITING"
        dep.stopped_at = None
        dep.paused_at = None
        dep.paused_until = None
        dep.save(update_fields=["state", "stopped_at", "paused_at", "paused_until"])
        return JsonResponse({"status": "WAITING", "ok": True})

    # Fail closed: an unrecognised action must never silently re-arm the bot.
    return JsonResponse(
        {"error": f"Unknown action '{action}' — use 'stop' or 'restart'"}, status=400
    )


# ── One-click quick execute (from option chain / signal cards) ────────────────


def _entries_allowed_now():
    """
    (ok, reason) — new entries only during NSE/BSE market hours, weekdays
    9:15 AM – 3:25 PM IST. Off-hours "fills" use stale/synthetic LTP, which
    creates positions at prices that never existed (and live orders would be
    rejected or queued by the broker anyway). Applies to paper too: fake
    fills poison the win-rate stats.
    """
    import pytz as _pytz
    from django.utils import timezone as _tz

    now = _tz.now().astimezone(_pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False, "Market closed (weekend). Orders can be placed 9:15 AM – 3:25 PM IST, Mon–Fri."
    # Exchange holiday (official calendar, see marketdata.holidays) — this gate
    # used to check only weekends + hours and took orders on 2026-10-02.
    from marketdata.holidays import holiday_name

    _hol = holiday_name(now.date())
    if _hol:
        from marketdata.holidays import GENERIC_NAME

        _lbl = "" if _hol == GENERIC_NAME else f" — {_hol}"
        return False, f"Market closed today{_lbl} (exchange holiday). Orders are not accepted."
    mins = now.hour * 60 + now.minute
    if not (555 <= mins <= 925):  # 9:15 – 15:25
        return False, (
            f"Market closed (now {now.strftime('%H:%M')} IST). Orders can be "
            "placed 9:15 AM – 3:25 PM IST, Mon–Fri."
        )
    return True, ""


@login_required
@require_POST
def quick_execute(request):
    """
    Instantly open a paper or live trade from option chain or signal card.
    POST body (JSON): {index, strike, option_type, entry_price, sl_pct, target_pct, paper, lots, signal_ref}
    """
    _mh_ok, _mh_reason = _entries_allowed_now()
    if not _mh_ok:
        return JsonResponse({"ok": False, "error": _mh_reason}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

    index = (data.get("index") or "NIFTY").upper()
    try:
        strike = int(data.get("strike") or 0)
        lots = max(int(data.get("lots") or 1), 1)
        entry_price = float(data.get("entry_price") or 0)
        sl_pct = float(data.get("sl_pct") or 25)
        target_pct = float(data.get("target_pct") or 35)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid order parameters"}, status=400)

    option_type = (data.get("option_type") or "CE").upper()
    paper = bool(data.get("paper", True))
    signal_ref = data.get("signal_ref") or "MANUAL"

    # Resolve a source ID server-side; client labels/prices are not authority.
    source_signal = None
    paper_idempotency_key = None
    if signal_ref.upper().startswith("WAR_ROOM_AUTO:"):
        from accounts.models import TradeSignal
        from .services.signal_entry import validate_signal_entry, InvalidSignalEntry
        try:
            prefix, source, signal_id = signal_ref.split(":")
            source_signal = TradeSignal.objects.get(pk=int(signal_id))
            validate_signal_entry(source_signal, source=source, index=index,
                                  strike=strike, side=option_type)
        except (ValueError, TradeSignal.DoesNotExist) as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=409)
        if not paper:
            return JsonResponse({"ok": False, "error": "Automatic paper signals cannot route to live execution."}, status=400)
        paper_idempotency_key = f"paper-signal:{request.user.pk}:{source_signal.pk}"
        if AutoTrade.objects.filter(user=request.user, signal_ref=signal_ref, paper_trade=True).exists():
            return JsonResponse({"ok": False, "error": "This signal has already been executed."}, status=409)

    # Night Plan is an overnight/multi-day signal → route it as NRML so it
    # survives eod_close_all (which only squares MIS trades) and can carry
    # overnight. Everything else stays intraday MIS.
    product_type = "NRML" if "NIGHTPLAN" in signal_ref.upper() else "MIS"

    # Engine auto-weighting applies to the AUTOMATIC executor only
    # (signal_ref 'WAR_ROOM_AUTO:<SOURCE>:<id>'). A sub-35% win-rate engine
    # is blocked from auto-firing; explicit human clicks are never blocked.
    if signal_ref.upper().startswith("WAR_ROOM_AUTO:"):
        try:
            _src = signal_ref.split(":")[1].upper()
        except IndexError:
            _src = "TREND"
        from .services.engine_weights import get_engine_weight

        _w = get_engine_weight(_src, index)
        if _w["weight"] <= 0:
            return JsonResponse(
                {
                    "ok": False,
                    "error": (
                        f"{_src} auto-execution paused — {_w['reason']}. "
                        "You can still execute manually from the signal card."
                    ),
                },
                status=400,
            )

    if not strike:
        return JsonResponse({"ok": False, "error": "Strike is required"}, status=400)
    if option_type not in ("CE", "PE"):
        return JsonResponse({"ok": False, "error": "Option type must be CE or PE"}, status=400)
    if entry_price < 0 or sl_pct <= 0 or target_pct <= 0:
        return JsonResponse({"ok": False, "error": "Invalid price, SL, or target"}, status=400)

    LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
    lot_size = LOT_MAP.get(index, 65)

    profile, _ = AutoTradeProfile.objects.get_or_create(
        user=request.user,
        defaults={"paper_mode": True, "enabled": False},
    )

    # The account's Paper/Live mode (Broker Setup) is the authority. A
    # per-order "paper": false — a checkbox or a crafted request — can never
    # turn a Paper account's order into a real one.
    if not paper and profile.paper_mode:
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "Your account is in Paper mode, so live orders are refused. To trade live, "
                    "switch the account to Live in Broker Setup once every live requirement is met."
                ),
                "step": "broker_setup",
            },
            status=409,
        )

    # WAR_ROOM_AUTO respects the profile's confidence floor (HIGH = HIGH
    # signals only, MEDIUM = MEDIUM+HIGH). Manual clicks are never blocked
    # — an explicit human click outranks the setting, same as engine weight.
    if (
        signal_ref.upper().startswith("WAR_ROOM_AUTO:")
        and (profile.min_confidence or "HIGH") == "HIGH"
        and (source_signal.confidence or "").upper() != "HIGH"
    ):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    f"{signal_ref.split(':')[1].upper()} auto-execution skipped — "
                    f"signal confidence {source_signal.confidence.upper()} is below "
                    "your minimum (HIGH). You can still execute manually."
                ),
            },
            status=400,
        )

    # Profile risk limits. The War Room's browser auto-paper and every LIVE
    # order must obey the same limits as the AutoTrade engine (2026-09-30:
    # WAR_ROOM_AUTO opened SENSEX on a NIFTY-only profile and held 2 positions
    # with max_open_trades=1, which then blocked the engine's own signals).
    # Manual PAPER clicks stay unrestricted — practice only.
    _is_auto = signal_ref.upper().startswith("WAR_ROOM_AUTO:")
    if _is_auto:
        # Same engine auto-disable rule as the AutoTrade engine and the War
        # Room hero: an engine below 35% over >=10 decided signals is not
        # auto-executed (VOLPROFILE was 0/11 on 2026-09-30 and still fired).
        try:
            from .services.engine_weights import apply_weight_to_lots

            _src = signal_ref.split(":")[1].upper()
            _w_lots, _w_info = apply_weight_to_lots(1, _src, index)
            if _w_lots <= 0:
                return JsonResponse(
                    {"ok": False, "error": f"{_src} auto-execution disabled: {_w_info.get('reason', '')}"},
                    status=400,
                )
        except (IndexError, ImportError):
            pass
    if _is_auto or not paper:
        from .services.execution_guard import check_exit_monitor

        _em_ok, _em_reason = check_exit_monitor()
        if not _em_ok:
            return JsonResponse({"ok": False, "error": _em_reason}, status=503)
        from .services.buyer_protection import event_entry_gate

        _ev_ok, _ev_reason = event_entry_gate()
        if not _ev_ok:
            return JsonResponse({"ok": False, "error": _ev_reason}, status=409)
        _ct_ok, _ct_reason = profile.can_trade()
        if not _ct_ok:
            return JsonResponse({"ok": False, "error": _ct_reason}, status=400)
        if index not in profile.index_list():
            return JsonResponse(
                {"ok": False, "error": f"{index} is not in your AutoTrade indices ({profile.indices})."},
                status=400,
            )
        _open_n = AutoTrade.objects.filter(
            user=request.user, status__in=["OPEN", "PENDING"], paper_trade=paper
        ).count()
        if _open_n >= int(profile.max_open_trades or 1):
            return JsonResponse(
                {"ok": False, "error": f"Max open trades ({profile.max_open_trades}) reached."},
                status=400,
            )
        _max_lots = max(int(profile.lots_per_trade or 1), 1)
        if lots > _max_lots:
            if _is_auto:
                lots = _max_lots
            else:
                return JsonResponse(
                    {"ok": False, "error": f"{lots} lots exceeds your limit of {_max_lots} lot(s) per trade."},
                    status=400,
                )

    # Live execution must use the exact canonical broker quote. The client
    # price remains request metadata only and is never an execution fallback.
    _live_instrument_key = ""
    _live_quote = None
    if not paper:
        # A live order's stop is explicit and inside the cap every other live
        # path uses (stop_cap.py) — rejected, never a silent default or a
        # silently tightened stop (audit B2).
        if data.get("sl_pct") in (None, ""):
            return JsonResponse({"ok": False, "error": "A live order needs an explicit stop-loss (sl_pct)."}, status=400)
        if product_type == "MIS":
            from .services.stop_cap import MAX_INTRADAY_SL_PCT

            if sl_pct > MAX_INTRADAY_SL_PCT:
                return JsonResponse(
                    {"ok": False, "error": f"Stop-loss {sl_pct:g}% is wider than the {MAX_INTRADAY_SL_PCT:g}% intraday cap."},
                    status=400,
                )
        _idempotency_key = str(data.get("idempotency_key") or "").strip()
        if not _idempotency_key:
            return JsonResponse({"ok": False, "error": "Idempotency key required."}, status=400)
        from .services.quote_gate import claim_idempotency
        if not claim_idempotency(str(request.user.id), _idempotency_key):
            return JsonResponse({"ok": False, "error": "Duplicate or pending execution request."}, status=409)
        from .services.instrument_lookup import get_instrument_key
        from .services.quote_gate import get_live_quote

        _live_instrument_key, _ = get_instrument_key(index, strike, option_type)
        if not _live_instrument_key:
            return JsonResponse({"ok": False, "error": "Live quote unavailable."}, status=400)
        _live_quote = get_live_quote(_live_instrument_key, index)
        if not _live_quote.allowed:
            return JsonResponse({"ok": False, "error": "Live quote unavailable or stale."}, status=409)
        entry_price = _live_quote.ltp

    # Keep the accepted exact live quote. Never overwrite it with a cache
    # fallback, and never fill paper from a caller-supplied historical price.
    # When the executing source carries an immutable contract identity it is
    # passed through so the quote gate enforces exact-contract matching.
    entry_meta = {}
    if paper:
        from .tasks import _entry_quote
        _src_ikey = (source_signal.instrument_key if source_signal else None) or None
        _live_now, entry_meta = _entry_quote(
            index, strike, option_type, instrument_key=_src_ikey
        )
        if not _live_now or not entry_meta.get("instrument_key"):
            return JsonResponse({"ok": False, "error": "Fresh quote with exact contract identity unavailable."}, status=409)
        entry_price = float(_live_now)
        if source_signal:
            try:
                validate_signal_entry(source_signal, source=source, index=index,
                                      strike=strike, side=option_type, ltp=entry_price)
            except InvalidSignalEntry as exc:
                return JsonResponse({"ok": False, "error": str(exc)}, status=409)

    sl_price = round(entry_price * (1 - sl_pct / 100), 2)
    target_price = round(entry_price * (1 + target_pct / 100), 2)
    target1_price = None
    if source_signal:
        # The signal is the canonical contract/levels authority for this
        # automatic paper trade; do not replace its targets with UI defaults.
        sl_price = float(source_signal.stop_loss or sl_price)
        try:
            from .services.target_levels import resolve_target_levels

            target1_price, target_price = resolve_target_levels(
                entry_price=entry_price,
                target1_price=source_signal.target1,
                target2_price=source_signal.target2,
                entry_lo=source_signal.entry_lo,
                entry_hi=source_signal.entry_hi,
                overnight=(product_type == "NRML"),
            )
        except (TypeError, ValueError) as exc:
            return JsonResponse({"ok": False, "error": f"Invalid signal targets: {exc}"}, status=409)
        if sl_price <= 0 or sl_price >= entry_price:
            return JsonResponse({"ok": False, "error": "Signal stop-loss is invalid for the live entry quote."}, status=409)
    else:
        # A manual single-target order still gets a distinct T1 partial exit.
        target1_price = round((entry_price + target_price) / 2, 2)
    qty = lots * lot_size
    cost = round(entry_price * qty, 2)

    if paper:
        from django.db import transaction, IntegrityError, OperationalError
        from django.db.models import F
        try:
            with transaction.atomic():
                if signal_ref.upper().startswith("WAR_ROOM_AUTO:"):
                    from .services.quote_gate import claim_daily_contract

                    if not claim_daily_contract(request.user.pk, index, strike, option_type):
                        raise _DuplicatePaperContract(
                            "An automatic trade already claimed this contract today."
                        )
                # Conditional debit is also the SQLite write lock; a retry can
                # never create a trade without reserving its capital.
                changed = AutoTradeProfile.objects.filter(pk=profile.pk, virtual_balance__gte=cost).update(
                    virtual_balance=F("virtual_balance") - cost
                )
                if not changed:
                    return JsonResponse({"ok": False, "error": "Insufficient virtual balance."}, status=400)
                # Strike-level same-day dedup INSIDE the atomic block, now that
                # the profile-row write lock is held. Prevents the war-room
                # Auto-Paper poller opening the same contract once per engine
                # source (SMARTMONEY+SCALP+OCCHAIN on one strike = 3 trades).
                # The signal_ref fast-path above still gives the exact message
                # for an identical replay; this catches same-strike cousins.
                if signal_ref.upper().startswith("WAR_ROOM_AUTO:"):
                    if AutoTrade.objects.filter(
                        user=request.user,
                        index=index,
                        strike=strike,
                        option_type=option_type,
                        paper_trade=True,
                        created_at__date=timezone.now().date(),
                    ).exists():
                        # Raise (not return) so the atomic block rolls the
                        # profile debit back — the dup check intentionally runs
                        # AFTER the write lock so concurrent racers see each
                        # other's committed creates.
                        raise _DuplicatePaperContract(
                            "A paper trade is already open on this contract today."
                        )
                if source_signal:
                    source_signal.refresh_from_db()
                    validate_signal_entry(source_signal, source=source, index=index,
                                          strike=strike, side=option_type, ltp=entry_price)
                trade = AutoTrade.objects.create(
                    user=request.user, index=index, strike=strike, option_type=option_type,
                    instrument_token=entry_meta["instrument_key"],
                    expiry=(
                        (source_signal.expiry if source_signal and source_signal.expiry else None)
                        or entry_meta.get("expiry")
                    ),
                    idempotency_key=paper_idempotency_key,
                    lots=lots, lot_size=lot_size, quantity=qty, product_type=product_type,
                    entry_price=entry_price, sl_price=sl_price, target_price=target_price,
                    t1_price=target1_price,
                    status="OPEN", execution_state="FILLED", paper_trade=True,
                    signal_ref=signal_ref,
                    entry_quote_observed_at=entry_meta.get("received_at") or None,
                    entry_quote_age_s=entry_meta.get("age_s") or 0,
                    entry_quote_source=entry_meta.get("data_source") or entry_meta.get("source") or "upstox",
                    entry_quote_provenance=entry_meta.get("provenance") or "FRESH_CACHE",
                    notes="Paper entry quote: " + json.dumps(entry_meta, default=str, sort_keys=True),
                )
                profile.refresh_from_db(fields=["virtual_balance"])
        except _DuplicatePaperContract as _dup_exc:
            return JsonResponse({"ok": False, "error": str(_dup_exc)}, status=409)
        except (IntegrityError, OperationalError, ValueError) as exc:
            return JsonResponse({"ok": False, "error": "Entry not accepted: duplicate, changed signal, or database busy."}, status=409)

        return JsonResponse(
            {
                "ok": True,
                "trade_id": trade.id,
                "paper": True,
                "message": f"Paper trade opened: {index} {strike}{option_type} @ ₹{entry_price:.2f}",
                "entry": entry_price,
                "sl": sl_price,
                "target1": target1_price,
                "target": target_price,
                "vbal_remaining": float(profile.virtual_balance),
            }
        )

    # ── Live trade ────────────────────────────────────────────────────────────
    # FAIL-CLOSED gate stack: readiness (subscription/token/kill) + execution
    # guard (WS heartbeat / chain freshness / circuit breakers) + quote gate.
    try:
        from .services.live_readiness import live_readiness, notify_not_ready
        _ready, _issues = live_readiness(request.user, profile)
        if not _ready:
            notify_not_ready(request.user, _issues, context="manual quick-execute")
            return JsonResponse(
                {"ok": False, "error": _issues[0]["msg"] if _issues else "not ready",
                 "step": _issues[0]["step"] if _issues else "unknown", "issues": _issues},
                status=400,
            )
    except Exception as _lr_exc:
        return JsonResponse(
            {"ok": False, "error": f"live readiness error (fail-closed): {_lr_exc}"},
            status=400,
        )

    try:
        from .services.execution_guard import pre_trade_gate
        _eg_ok, _eg_reason = pre_trade_gate(index, paper_trade=False)
        if not _eg_ok:
            return JsonResponse(
                {"ok": False, "error": f"execution guard: {_eg_reason}"},
                status=400,
            )
    except Exception as _eg_exc:
        return JsonResponse(
            {"ok": False, "error": f"execution guard error (fail-closed): {_eg_exc}"},
            status=400,
        )

    # Entry-timing checks (chase / collapsed premium / spread / wall room):
    # every other live path runs them; manual live did not (audit B2).
    from .services.buyer_protection import pre_trade_checks

    _bp_ok, _bp_reason = pre_trade_checks(index, strike, option_type, entry_price)
    if not _bp_ok:
        return JsonResponse({"ok": False, "error": _bp_reason}, status=409)

    if not profile.upstox_access_token:
        return JsonResponse(
            {"ok": False, "error": "Upstox not connected. Go to AutoTrade → Settings to connect."},
            status=400,
        )

    from .services.instrument_lookup import get_instrument_key

    instrument_key, _ls = _live_instrument_key, lot_size
    if not instrument_key:
        return JsonResponse(
            {
                "ok": False,
                "error": f"No Upstox instrument found for {index} {strike}{option_type}. Try refreshing instruments."
            },
            status=400,
        )

    from .services.upstox_orders import UpstoxOrderService

    svc = UpstoxOrderService(profile.upstox_access_token)
    # Margin from an explicit funds success only — a failed call is not ₹0.
    from .execution_tasks import _funds_probe_failure

    _funds = svc._get("/user/get-funds-and-margin", {"segment": "SEC"})
    _funds_fail = _funds_probe_failure(_funds)
    if _funds_fail:
        return JsonResponse(
            {"ok": False, "error": f"Broker funds unavailable ({_funds_fail}) — order not sent."},
            status=503,
        )
    available = float(_funds["data"]["equity"].get("available_margin") or 0)
    if available < cost * 1.25:
        return JsonResponse(
            {
                "ok": False,
                "error": f"Insufficient margin ₹{available:,.0f}. Need ₹{cost*1.25:,.0f}."
            },
            status=400,
        )

    # One live entry per contract at a time, across every live entry path
    # (services.live_policy): the profile row is locked while the broker,
    # unsettled live trades (any contract) and open/unsettled trades on this
    # contract are checked and this request's durable intent is written, so
    # two concurrent requests can't both reach the broker. The lock is
    # released before the broker call.
    from django.db import transaction

    from .services.live_policy import lock_live_entry

    with transaction.atomic():
        _block = lock_live_entry(profile, index, strike, option_type)
        if _block:
            return JsonResponse({"ok": False, "error": _block}, status=409)

        # Durable intent BEFORE the broker call, as the automatic path does, so a
        # lost reply can always be reconciled and never re-submitted (audit B2).
        trade = AutoTrade.objects.create(
            user=request.user,
            index=index,
            strike=strike,
            option_type=option_type,
            instrument_token=instrument_key,
            expiry=(source_signal.expiry if source_signal and source_signal.expiry else None),
            lots=lots,
            lot_size=lot_size,
            quantity=qty,
            product_type=product_type,
            entry_price=entry_price,
            sl_price=sl_price,
            target_price=target_price,
            t1_price=target1_price,
            status="PENDING",
            execution_state="SUBMITTING",
            idempotency_key=_idempotency_key,
            paper_trade=False,
            signal_ref=signal_ref,
            entry_quote_observed_at=_live_quote.received_at or None,
            entry_quote_age_s=_live_quote.age_s or 0,
            entry_quote_source=_live_quote.source or "upstox",
            entry_quote_provenance="REAL_LIVE",
            notes=(
                "One-click live trade via quick-execute | "
                f"quote_source={_live_quote.source} quote_age_s={_live_quote.age_s:.3f}"
            ),
        )

    from .services.order_outcome import order_tag

    _buy_tag = order_tag("B", trade.id)
    trade.notes += f" | tag={_buy_tag}"
    trade.save(update_fields=["notes"])
    from .services.live_policy import kill_recheck

    _kill = kill_recheck(request.user.pk)
    if _kill:
        trade.status, trade.execution_state = "FAILED", "CANCELLED"
        trade.notes += f" | {_kill}"
        trade.save(update_fields=["status", "execution_state", "notes"])
        return JsonResponse({"ok": False, "error": _kill}, status=409)
    from .services.broker_adapter import UpstoxAdapter
    from .services.order_outcome import SubmissionUncertain

    result = svc.place_market_buy(
        instrument_key, qty, product="D" if product_type == "NRML" else "I", tag=_buy_tag
    )
    try:
        order_id = UpstoxAdapter._order_id(result)
    except SubmissionUncertain as exc:
        trade.status, trade.execution_state = "BROKER_FAILED", "UNKNOWN"
        trade.notes += f" | uncertain_submission | {str(exc)[:200]}"
        trade.save(update_fields=["status", "execution_state", "notes"])
        return JsonResponse(
            {
                "ok": False,
                "error": "Broker outcome unclear — the order may exist. Submitting again is disabled until reconciliation.",
            },
            status=502,
        )
    if not order_id:
        err = result.get("errors") or result.get("message", "Order failed")
        trade.status, trade.execution_state = "FAILED", "REJECTED"
        trade.notes += " | BUY rejected by broker"
        trade.save(update_fields=["status", "execution_state", "notes"])
        return JsonResponse({"ok": False, "error": str(err)}, status=502)

    trade.buy_order_id = order_id
    trade.status, trade.execution_state = "OPEN", "ACCEPTED"
    trade.save(update_fields=["buy_order_id", "status", "execution_state"])

    # Broker-side stop right after the BUY (audit B2: manual live trades had none).
    from .services.live_protection import PROTECTED, place_entry_stop

    protection = place_entry_stop(
        UpstoxAdapter(profile), trade, instrument_key, qty, sl_price, product=product_type
    )
    return JsonResponse(
        {
            "ok": True,
            "trade_id": trade.id,
            "paper": False,
            "order_id": order_id,
            "protection": protection,
            "message": (
                f"Live order placed: {index} {strike}{option_type} @ market"
                if protection == PROTECTED
                else f"Live order placed but its stop is {protection} — see the trade notes"
            ),
            "entry": entry_price,
            "sl": sl_price,
            "target1": target1_price,
            "target": target_price,
        }
    )

@login_required
@require_GET
def gate_status(request):
    """
    Returns live AutoTrade gate check for the daily setup page.
    Shows each gate (time, VIX zone, GEX, max pain) + execution readiness.
    """
    import pytz as _tz
    from optionchain import data_cache as _dc

    index = (request.GET.get("index") or "NIFTY").upper()
    profile, _ = AutoTradeProfile.objects.get_or_create(
        user=request.user,
        defaults={"paper_mode": True, "enabled": False},
    )

    now_ist = _ist_now()
    ist_min = now_ist.hour * 60 + now_ist.minute
    dc_data = {}
    try:
        dc_data = _dc.get(index) or {}
    except Exception:
        pass

    gates = []

    # 1. Time gate
    in_window = (9 * 60 + 20) <= ist_min <= (14 * 60 + 30)
    gates.append(
        {
            "name": "Time gate",
            "ok": in_window,
            "value": now_ist.strftime("%H:%M"),
            "detail": (
                "9:20 AM – 2:30 PM only"
                if in_window
                else (
                    "Wait until 9:20 AM"
                    if ist_min < 9 * 60 + 20
                    else "Past 2:30 PM — no new entries"
                )
            ),
        }
    )

    # 2. VIX no-man zone
    vix = float(dc_data.get("vix") or 15)
    vix_ok = not (15.0 <= vix <= 18.0)
    gates.append(
        {
            "name": "VIX zone",
            "ok": vix_ok,
            "value": f"{vix:.1f}",
            "detail": (
                "Sweet spot"
                if vix < 15
                else ("Premium zone" if vix > 18 else "No-man zone: 26% WR — skip")
            ),
        }
    )

    # 3. GEX rangebound
    gex_ok = True
    gex_val = 0.0
    try:
        from traps.cvd_engine import get_gex as _get_gex

        _gex = _get_gex(index) or {}
        gex_val = float(_gex.get("total_gex") or 0)
        gex_ok = gex_val <= 40.0
    except Exception:
        pass
    gates.append(
        {
            "name": "GEX",
            "ok": gex_ok,
            "value": f"+{gex_val:.1f}M" if gex_val >= 0 else f"{gex_val:.1f}M",
            "detail": (
                "Directional ok"
                if gex_ok
                else f"Rangebound: +{gex_val:.1f}M suppresses moves"
            ),
        }
    )

    # 4. Max pain proximity
    mp = float(dc_data.get("max_pain") or 0)
    spot = float(dc_data.get("spot") or 0)
    mp_ok = not (mp and spot and abs(spot - mp) < 20)
    gates.append(
        {
            "name": "Max pain",
            "ok": mp_ok,
            "value": f"{mp:.0f}" if mp else "N/A",
            "detail": (
                "Safe distance"
                if mp_ok
                else f"Spot pinned within 20pts of max pain {mp:.0f}"
            ),
        }
    )

    # 5. AutoTrade profile
    can_t, can_reason = profile.can_trade()
    gates.append(
        {
            "name": "Kill switch",
            "ok": can_t,
            "value": "ON" if can_t else "OFF",
            "detail": "Ready" if can_t else can_reason,
        }
    )

    open_count = AutoTrade.objects.filter(user=request.user, status="OPEN").count()
    slots_ok = open_count < profile.max_open_trades
    gates.append(
        {
            "name": "Trade slots",
            "ok": slots_ok,
            "value": f"{open_count}/{profile.max_open_trades}",
            "detail": (
                f"{profile.max_open_trades - open_count} slot(s) free"
                if slots_ok
                else "All slots full"
            ),
        }
    )

    gates_met = sum(1 for g in gates if g["ok"])
    all_clear = all(g["ok"] for g in gates)

    return JsonResponse(
        {
            "ok": all_clear,
            "gates_met": gates_met,
            "gates_total": len(gates),
            "gates": gates,
            "paper_mode": profile.paper_mode,
            "enabled": profile.enabled,
            "open_trades": open_count,
            "mode": "PAPER" if profile.paper_mode else "LIVE",
        }
    )


# ── P&L Summary (for My Algos live refresh) ─────────────────────────────────
@login_required
@require_GET
def pnl_summary(request):
    """Return aggregate P&L across all deployments for the logged-in user."""
    paper = request.session.get("trading_mode", "VIRTUAL") == "VIRTUAL"
    deployments = StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)
    total_pnl = 0.0
    dep_data = []
    for dep in deployments:
        today = dep.today_pnl()
        running = dep.running_pnl()
        combined = today + running
        total_pnl += combined
        dep_data.append({"id": dep.id, "pnl": round(combined, 2)})
    return JsonResponse(
        {"ok": True, "total_pnl": round(total_pnl, 2), "deployments": dep_data}
    )


# ── Set trading mode (Virtual / Live) ────────────────────────────────────────
@login_required
@require_POST
def set_trading_mode(request):
    """Store the virtual/live view-filter in the session.

    This is DISPLAY-ONLY: it changes which deployments the pages list, nothing
    more. Arming real trading requires go_live() (readiness-gated).
    """
    try:
        body = json.loads(request.body or b"{}")
        mode = body.get("mode", "VIRTUAL")
        if mode not in ("VIRTUAL", "LIVE"):
            return JsonResponse({"ok": False, "error": "Invalid mode"}, status=400)
        request.session["trading_mode"] = mode
        return JsonResponse({"ok": True, "mode": mode, "display_only": True})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)


# ── Go Live / Activate All / Virtual Switch ───────────────────────────────────
@login_required
@require_POST
def go_live(request):
    """
    Switch user's AutoTradeProfile from paper_mode to live, after safety checks.
    POST body: {"confirm": true}
    """
    from .models import AutoTradeProfile, StrategyDeployment

    try:
        body = json.loads(request.body)
        if not body.get("confirm"):
            return JsonResponse({"ok": False, "error": "Pass confirm:true"}, status=400)

        profile = AutoTradeProfile.objects.get(user=request.user)

        # Full readiness gate — same checks the execution path enforces
        # (subscription, risk agreement, broker-correct token, kill switch),
        # so a user can never flip LIVE into a state that silently no-ops —
        # including a connected broker the live order path refuses.
        from .services.live_readiness import live_switch_readiness

        _ready, _issues = live_switch_readiness(request.user, profile)
        if not _ready:
            first = _issues[0]
            return JsonResponse(
                {
                    "ok": False,
                    "error": first["msg"],
                    "step": first["step"],
                    "issues": _issues,
                },
                status=400,
            )
        if not StrategyDeployment.objects.filter(user=request.user).exists():
            return JsonResponse(
                {
                    "ok": False,
                    "error": "No algos deployed — deploy a strategy first.",
                    "step": "algo",
                },
                status=400,
            )
        if not profile.enabled:
            return JsonResponse(
                {
                    "ok": False,
                    "error": "Algo trading not enabled — toggle it in Settings.",
                    "step": "enable",
                },
                status=400,
            )

        profile.paper_mode = False
        profile.save(update_fields=["paper_mode"])

        # Switch all deployments to live mode
        StrategyDeployment.objects.filter(user=request.user).update(paper_mode=False)
        # Keep the session view-filter in sync, otherwise pages that read
        # session["trading_mode"] (e.g. active-bots) still list paper bots.
        request.session["trading_mode"] = "LIVE"

        return JsonResponse(
            {
                "ok": True,
                "mode": "LIVE",
                "message": "You are now LIVE. Real orders will be placed on next signal.",
            }
        )
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Profile not found"}, status=404)
    except Exception:
        # Internal detail goes to the log, never to the browser.
        logging.getLogger(__name__).exception("go_live failed for user %s", request.user.id)
        return JsonResponse(
            {"ok": False, "error": "Could not switch to Live — still in Paper mode. Try again or contact support."},
            status=500,
        )


@login_required
@require_POST
def activate_all_algos(request):
    """Enable algo trading + start all paused/stopped deployments."""
    from .models import AutoTradeProfile, StrategyDeployment

    from .views import _has_plan_access

    # Same boundary as the AutoTrade dashboard that hosts this button
    # (@pro_required: staff, trial or paid) — the API must not be a way round it.
    if not _has_plan_access(request.user):
        return JsonResponse(
            {"ok": False, "error": "AutoTrade needs an active plan or trial.", "step": "subscribe"},
            status=403,
        )
    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
        # can_trade() refuses every entry while the kill switch is on, so
        # "enabled" would be a false promise; clearing it stays a separate step.
        if profile.kill_switch:
            return JsonResponse(
                {"ok": False, "error": "Kill switch is active — clear it in Settings before enabling AutoTrade.",
                 "step": "settings"},
                status=409,
            )
        profile.enabled = True
        profile.save(update_fields=["enabled"])

        # Restart all non-running deployments
        deps = StrategyDeployment.objects.filter(user=request.user).exclude(
            state="RUNNING"
        )
        count = 0
        for dep in deps:
            try:
                dep.state = "WAITING"
                dep.save(update_fields=["state"])
                count += 1
            except Exception:
                pass

        return JsonResponse(
            {
                "ok": True,
                "activated": count,
                "message": f"Algo trading enabled · {count} strategies activated",
            }
        )
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Profile not found"}, status=404)
    except Exception:
        logging.getLogger(__name__).exception("activate_all failed for user %s", request.user.id)
        return JsonResponse({"ok": False, "error": "Could not enable AutoTrade. Try again."}, status=500)


@login_required
@require_POST
def switch_to_virtual(request):
    """Switch back to paper/virtual mode."""
    from .models import AutoTradeProfile

    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
        profile.paper_mode = True
        profile.save(update_fields=["paper_mode"])
        StrategyDeployment.objects.filter(user=request.user).update(paper_mode=True)
        request.session["trading_mode"] = "VIRTUAL"
        return JsonResponse(
            {"ok": True, "mode": "VIRTUAL", "message": "Switched to Virtual mode"}
        )
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


@login_required
@require_POST
def manual_execute_trade(request):
    """War Room manual execution: places a single trade for the requesting user."""
    _mh_ok, _mh_reason = _entries_allowed_now()
    if not _mh_ok:
        return JsonResponse({"ok": False, "error": _mh_reason}, status=400)
    try:
        body = json.loads(request.body)
        index = body.get("index", "NIFTY").upper()
        strike = int(body.get("strike", 0))
        option_type = body.get("option_type", "").upper()
        entry_price = float(body.get("entry_price", 0))
        sl_price = float(body.get("sl_price", 0))
        target_price = float(body.get("target_price", 0))
        strategy_source = (body.get("strategy_source") or "").upper()

        if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
            return JsonResponse({"ok": False, "error": "Invalid index"}, status=400)
        if option_type not in ("CE", "PE"):
            return JsonResponse({"ok": False, "error": "option_type must be CE or PE"}, status=400)
        if not strike or not entry_price or not sl_price or not target_price:
            return JsonResponse({"ok": False, "error": "Missing required trade parameters"}, status=400)

        profile = AutoTradeProfile.objects.filter(user=request.user).first()
        if not profile:
            return JsonResponse({"ok": False, "error": "No trading profile found. Set up AutoTrade first."}, status=400)

        # Night Plan is an overnight signal → execute as NRML so it survives
        # the 3:28 PM MIS square-off and can carry overnight.
        product_type = "NRML" if strategy_source == "NIGHTPLAN" else "MIS"

        from .services.instrument_lookup import get_instrument_key
        instrument_key, lot_size = get_instrument_key(index, strike, option_type)
        if not instrument_key:
            from .services.instrument_lookup import refresh_instruments
            refresh_instruments()
            instrument_key, lot_size = get_instrument_key(index, strike, option_type)

        if not instrument_key:
            return JsonResponse({"ok": False, "error": f"Could not find instrument for {index} {strike} {option_type}"}, status=400)

        from autotrade.tasks import _execute_for_user
        _execute_for_user(
            profile, instrument_key, lot_size,
            index, strike, option_type,
            entry_price, sl_price, target_price,
            "HIGH", f"war_room_manual:{strategy_source or 'MANUAL'}",
            product_type=product_type,
        )

        mode = "PAPER" if profile.paper_mode else "LIVE"
        _prod_note = " (NRML overnight)" if product_type == "NRML" else ""
        return JsonResponse({
            "ok": True,
            "message": f"{mode} trade placed: {option_type} {strike} @ ₹{entry_price:.1f}{_prod_note}",
            "mode": mode,
        })
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


# ── Strategy Builder Save / Draft ────────────────────────────────────────────


@login_required
@csrf_exempt
@require_POST
def save_strategy(request):
    """Save or update a custom strategy from the Algo Forge builder."""
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    name = (data.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "Strategy name is required"}, status=400)

    instrument = data.get("instrument", "NIFTY_FUT")
    timeframe = data.get("timeframe", "5m")
    description = data.get("description", "")
    entry_conditions = data.get("conditions", [])
    sl_value = float(data.get("sl_value", 50))
    target_rr = float(data.get("target_rr", 2.0))
    lots = int(data.get("lots", 1))
    max_daily_loss = float(data.get("max_daily_loss", 3000))
    status = data.get("status", "draft")

    from strategy.models import Strategy

    strategy_id = data.get("strategy_id")
    if strategy_id:
        try:
            strategy = Strategy.objects.get(pk=strategy_id, user=request.user)
            strategy.name = name
            strategy.description = description
            strategy.instrument = instrument
            strategy.timeframe = timeframe
            strategy.entry_conditions = entry_conditions
            strategy.sl_value = sl_value
            strategy.target_rr = target_rr
            strategy.lots = lots
            strategy.max_daily_loss = max_daily_loss
            strategy.status = status
            strategy.save()
        except Strategy.DoesNotExist:
            return JsonResponse({"error": "Strategy not found"}, status=404)
    else:
        strategy = Strategy.objects.create(
            user=request.user,
            name=name,
            description=description,
            instrument=instrument,
            timeframe=timeframe,
            entry_conditions=entry_conditions,
            sl_value=sl_value,
            target_rr=target_rr,
            lots=lots,
            max_daily_loss=max_daily_loss,
            status=status,
        )

    return JsonResponse({
        "ok": True,
        "strategy_id": strategy.id,
        "message": f"Strategy '{name}' saved as {status.upper()}",
    })


@csrf_exempt
def tradingview_webhook(request):
    """Receive TradingView alert webhooks — informational ingestion ONLY.

    Approved phase-9 decision D2: TradingView is REMOVED/DISABLED as an
    execution mechanism. This endpoint can never:
      * close live broker positions
      * submit broker orders (BUY or SELL)
      * bypass the canonical autotrade execution gateway
      * modify SL / targets / quantity / open positions (paper or live)

    It exists solely so alert software receives an acknowledgement and the
    event is recorded in the access log. No position is created, modified,
    or closed here; no broker API is called.

    Payload: {"token": "<webhook_token>", "action": "...", ...}
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)

    import json as _json
    try:
        body = _json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    token = body.get("token", "")
    if not token:
        return JsonResponse({"error": "token required"}, status=400)

    try:
        profile = AutoTradeProfile.objects.get(webhook_token=token)
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({"error": "Invalid token"}, status=403)

    action = (body.get("action") or "").upper()
    index = (body.get("index") or "").upper()

    logger = logging.getLogger("autotrade.webhook")
    logger.info(
        "TradingView webhook received (informational only, no execution): "
        "user=%s action=%s index=%s",
        profile.user_id, action or "<none>", index or "<none>",
    )

    return JsonResponse({
        "ok": True,
        "acknowledged": True,
        "executed": False,
        "message": (
            "TradingView webhook is DISABLED as an execution mechanism "
            "(phase 9 decision D2). Event received for logging only — no "
            "position was created, modified, or closed, and no broker order "
            "was submitted. Use AutoTrade's canonical gateway for execution."
        ),
    })



# ── In-app trade alerts (toast) ──────────────────────────────────────────────
_ALERT_WINDOW_H = 12      # never replay events older than this
_ALERT_LIMIT = 20


@login_required
@require_GET
def trade_alerts(request):
    """GET /autotrade/api/trade-alerts/?after=<epoch ms>

    The caller's OWN trades only, as events: ``OPEN`` when a trade is created
    and ``CLOSE`` when it is closed. Pull-based and stateless (no table): the
    browser keeps the cursor, so a page opened after a trade still shows it.
    Honours UserProfile.notify_order_alerts (default on).
    """
    import datetime as _dt

    from accounts.models import UserProfile

    now = timezone.now()
    try:
        after_ms = int(request.GET.get("after") or 0)
    except (TypeError, ValueError):
        after_ms = 0
    floor = now - _dt.timedelta(hours=_ALERT_WINDOW_H)
    after = max(_dt.datetime.fromtimestamp(after_ms / 1000, tz=_dt.timezone.utc), floor) if after_ms else floor
    up = UserProfile.objects.filter(user=request.user).only("notify_order_alerts").first()
    if up is not None and not up.notify_order_alerts:
        return JsonResponse({"ok": True, "events": [], "now": int(now.timestamp() * 1000), "enabled": False})

    from django.db.models import Q

    trades = (
        AutoTrade.objects.filter(user=request.user)
        .filter(Q(created_at__gt=after) | Q(closed_at__gt=after))
        .order_by("-created_at")[:_ALERT_LIMIT]
    )
    events = []
    for t in trades:
        mode = "Paper" if t.paper_trade else "Live"
        leg = f"{t.index} {t.strike} {t.option_type}"
        if t.created_at > after:
            events.append({
                "id": f"{t.id}:OPEN", "event": "OPEN", "tone": "open",
                "ts": int(t.created_at.timestamp() * 1000),
                "title": f"{mode} trade opened · {leg}",
                "detail": f"Qty {t.quantity} ({t.lots} lot{'s' if t.lots != 1 else ''}) @ ₹{float(t.entry_price):,.2f}"
                          f" · SL ₹{float(t.sl_price):,.2f} · Target ₹{float(t.target_price):,.2f}",
                "url": "/autotrade/open-trades/",
            })
        if t.closed_at and t.closed_at > after:
            pnl = float(t.pnl or 0)
            events.append({
                "id": f"{t.id}:CLOSE", "event": "CLOSE", "tone": "win" if pnl >= 0 else "loss",
                "ts": int(t.closed_at.timestamp() * 1000),
                "title": f"{mode} trade closed · {leg}",
                "detail": f"Exit ₹{float(t.exit_price or 0):,.2f} ({t.exit_reason or '-'}) · "
                          f"P&L {'+' if pnl >= 0 else '-'}₹{abs(pnl):,.0f}",
                "url": "/autotrade/orders/",
            })
    events.sort(key=lambda e: e["ts"])
    return JsonResponse({"ok": True, "events": events, "now": int(now.timestamp() * 1000), "enabled": True})
