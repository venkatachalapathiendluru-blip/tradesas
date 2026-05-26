"""Celery tasks for signal generation and Telegram delivery."""
import logging
import os
import requests

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="accounts.generate_trade_signals")
def generate_trade_signals():
    """Run every 20 min during market hours. Generates CE/PE signals and sends Telegram alerts."""
    from .signal_engine import generate_signals_now
    count = generate_signals_now()
    if count > 0:
        send_telegram_alerts.delay()
    return f"Generated {count} signals"


@shared_task(name="accounts.send_telegram_alerts")
def send_telegram_alerts():
    """Send latest HIGH-confidence signals to all subscribed Telegram users."""
    from .models import TradeSignal, UserProfile, Subscription
    from django.utils import timezone
    from datetime import timedelta

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        logger.info("TELEGRAM_BOT_TOKEN not set — skipping Telegram delivery")
        return

    # Latest unsent HIGH signals
    cutoff = timezone.now() - timedelta(minutes=25)
    signals = TradeSignal.objects.filter(
        confidence="HIGH",
        is_sent_telegram=False,
        generated_at__gte=cutoff,
    )

    if not signals.exists():
        return

    # Get all Pro users with Telegram set up
    pro_sub_ids = Subscription.objects.filter(
        status="active",
        plan__in=["monthly", "yearly"],
    ).values_list("user_id", flat=True)

    chat_ids = UserProfile.objects.filter(
        user_id__in=pro_sub_ids,
        telegram_chat_id__isnull=False,
    ).exclude(telegram_chat_id="").values_list("telegram_chat_id", flat=True)

    if not chat_ids:
        return

    for signal in signals:
        emoji = "🟢" if signal.direction == "CE" else "🔴"
        msg = (
            f"{emoji} *{signal.index} {signal.direction} Signal*\n"
            f"Confidence: *{signal.confidence}* ({signal.confidence_score}/100)\n\n"
            f"Strike: `{signal.strike}`\n"
            f"Entry: `{signal.entry_lo} – {signal.entry_hi}`\n"
            f"Target 1: `{signal.target1}`\n"
            f"Target 2: `{signal.target2}`\n"
            f"Stop Loss: `{signal.stop_loss}`\n\n"
            f"Reason: {signal.reason}\n"
            f"VIX: {signal.vix:.1f} | PCR: {signal.pcr:.2f}"
        )
        for chat_id in chat_ids:
            try:
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": msg,
                        "parse_mode": "Markdown",
                    },
                    timeout=5,
                )
            except Exception as e:
                logger.warning(f"Telegram send failed for {chat_id}: {e}")

        signal.is_sent_telegram = True
        signal.save(update_fields=["is_sent_telegram"])


@shared_task(name="accounts.resolve_signal_outcomes")
def resolve_signal_outcomes():
    """
    Run at 3:35 PM IST — resolve today's PENDING signals against closing spot.
    For LOSS signals, runs full post-mortem trap analysis and writes failure_reason.
    """
    from .models import TradeSignal
    from optionchain.services import _fetch_live_spot_and_vix, _bs_price
    from django.utils import timezone
    from datetime import date as _date

    today = timezone.localdate()
    pending = TradeSignal.objects.filter(
        generated_at__date=today,
        outcome="PENDING",
        direction__in=["CE", "PE"],
    )

    if not pending.exists():
        return "No pending signals"

    # Snapshot today's spot move for event post-mortem
    _record_event_move(today)

    resolved = 0
    for sig in pending:
        try:
            spot, vix = _fetch_live_spot_and_vix(sig.index)
            sigma = 0.26 if sig.index == "SENSEX" else vix / 100

            # Compute closing premium value
            from optionchain.services import _next_expiry
            next_exp  = _next_expiry(sig.index)
            is_expiry = (next_exp == today)

            if is_expiry:
                close_val = max(0, spot - sig.strike) if sig.direction == "CE" else max(0, sig.strike - spot)
            else:
                days_left = max(1, (next_exp - today).days)
                T = days_left / 365
                ce_p, pe_p, _ = _bs_price(spot, sig.strike, T, 0.065, sigma)
                close_val = ce_p if sig.direction == "CE" else pe_p

            entry_mid = (sig.entry_lo + sig.entry_hi) / 2

            if close_val >= sig.target2:
                outcome = "WIN_T2"
            elif close_val >= sig.target1:
                outcome = "WIN_T1"
            elif close_val <= sig.stop_loss:
                outcome = "LOSS"
            elif entry_mid > 0 and close_val < sig.entry_lo:
                outcome = "LOSS"
            else:
                outcome = "EXPIRED"

            pnl = round((close_val - entry_mid) / entry_mid * 100, 1) if entry_mid > 0 else 0

            update_fields = ["outcome", "exit_price", "pnl_pct"]
            sig.outcome    = outcome
            sig.exit_price = round(close_val, 1)
            sig.pnl_pct    = pnl

            # ── Post-mortem failure analysis for LOSS signals ──
            if outcome == "LOSS":
                try:
                    from .market_events import detect_trap_type
                    trap_code, reason_text = detect_trap_type(sig)
                    sig.trap_type      = trap_code
                    sig.failure_reason = reason_text
                    update_fields += ["trap_type", "failure_reason"]
                    logger.info(f"Trap analysis: {sig.index} {sig.direction} → {trap_code}")
                except Exception as te:
                    logger.warning(f"Trap analysis failed for signal {sig.id}: {te}")

            sig.save(update_fields=update_fields)
            resolved += 1
            logger.info(f"Resolved {sig.index} {sig.direction} → {outcome} (PnL {pnl}%)")

        except Exception as e:
            logger.warning(f"Outcome resolve failed for signal {sig.id}: {e}")

    return f"Resolved {resolved} signals"


def _record_event_move(today):
    """
    After market close, record actual Nifty day move in any MarketEvent for today.
    This builds a historical database of how much events actually moved the market.
    """
    try:
        from .models import MarketEvent
        events = MarketEvent.objects.filter(date=today, actual_nifty_move_pct__isnull=True)
        if not events.exists():
            return

        import yfinance as yf
        import warnings
        warnings.filterwarnings("ignore")
        df = yf.download("^NSEI", period="2d", interval="1d", progress=False, auto_adjust=True, timeout=10)
        if df is None or len(df) < 2:
            return

        prev_close = float(df["Close"].iloc[-2])
        today_close = float(df["Close"].iloc[-1])
        move_pct = round((today_close - prev_close) / prev_close * 100, 2)

        events.update(actual_nifty_move_pct=move_pct)
        logger.info(f"Recorded Nifty move {move_pct:+.2f}% for {events.count()} event(s) on {today}")
    except Exception as e:
        logger.debug(f"Event move recording failed: {e}")


@shared_task(name="accounts.cleanup_old_signals")
def cleanup_old_signals():
    """
    Run daily at 4:00 PM IST — keep last 7 days of signals, delete older rows.
    Prevents unbounded DB growth as the platform scales to 100K users.
    """
    from .models import TradeSignal
    from django.utils import timezone
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(days=7)
    deleted, _ = TradeSignal.objects.filter(generated_at__lt=cutoff).delete()
    logger.info(f"Cleanup: deleted {deleted} signals older than 7 days")
    return f"Deleted {deleted} old signals"


@shared_task(name="accounts.morning_email_digest")
def morning_email_digest():
    """Send 9:00 AM market open summary email to all active subscribers."""
    from .models import Subscription, TradeSignal
    from django.core.mail import send_mail
    from django.utils import timezone
    from datetime import timedelta
    from django.conf import settings

    today = timezone.localdate()
    signals = TradeSignal.objects.filter(generated_at__date=today).order_by("-confidence_score")[:6]

    if not signals:
        return

    lines = ["Good morning! Here are today's top trade signals:\n"]
    for s in signals:
        arrow = "CALL (CE)" if s.direction == "CE" else "PUT (PE)"
        lines.append(
            f"{s.index} — {arrow} | Strike {s.strike} | "
            f"Entry {s.entry_lo}-{s.entry_hi} | SL {s.stop_loss} | T1 {s.target1} [{s.confidence}]"
        )
    site_url = os.environ.get("SITE_URL", "https://tradeassist.in")
    lines.append(f"\nLogin to see full details: {site_url}/signals/")
    body = "\n".join(lines)

    emails = (
        Subscription.objects
        .filter(status="active", plan__in=["monthly", "yearly"])
        .values_list("user__email", flat=True)
    )

    for email in emails:
        try:
            send_mail(
                subject=f"[TradingAssistant] Today's Signals — {today}",
                message=body,
                from_email=settings.EMAIL_HOST_USER,
                recipient_list=[email],
                fail_silently=True,
            )
        except Exception as e:
            logger.warning(f"Morning digest email failed for {email}: {e}")


@shared_task(name="accounts.night_plan_alert")
def night_plan_alert():
    """
    Run daily at 3:00 PM IST (Mon–Fri).
    Computes the night holding plan for NIFTY and SENSEX and sends
    a Telegram + SMS alert to the owner.
    """
    import datetime
    from marketdata.night_engine import compute_night_plan

    now = datetime.datetime.now()
    # Skip weekends
    if now.weekday() >= 5:
        return "Weekend — skipped"

    results = []
    for index in ("NIFTY", "SENSEX"):
        try:
            plan = compute_night_plan(index)
            _send_night_plan_notification(index, plan)
            results.append(f"{index}: {plan.get('direction')} {plan.get('conf_pct')}%")
        except Exception as e:
            logger.error("night_plan_alert [%s]: %s", index, e)
            results.append(f"{index}: ERROR {e}")

    return " | ".join(results)


def _send_night_plan_notification(index: str, plan: dict):
    """Format and send Telegram + SMS for the night plan."""
    direction = plan.get("direction", "NEUTRAL")
    conf = plan.get("conf_pct", 0)
    conf_label = plan.get("conf_label", "LOW")
    trade = plan.get("trade")
    spot  = plan.get("spot", 0)
    vix   = plan.get("vix", 0)
    pcr   = plan.get("pcr", 0)
    expiry = plan.get("expiry", "")
    dte   = plan.get("dte", 0)
    ts    = plan.get("generated_at", "")

    icon = "📈" if direction == "BULLISH" else ("📉" if direction == "BEARISH" else "⚖")
    side = "CE (CALL)" if direction == "BULLISH" else ("PE (PUT)" if direction == "BEARISH" else "—")

    lines = [
        f"{icon} *{index} Night Holding Plan* — {ts}",
        f"━━━━━━━━━━━━━━━━━━",
        f"Direction : *{direction}* → Buy *{side}*",
        f"Confidence: *{conf}%* ({conf_label})",
        f"Spot ₹{spot:,.0f}  |  VIX {vix}  |  PCR {pcr}",
        f"Expiry: {expiry} ({dte}d to go)",
    ]
    if trade:
        lines += [
            f"━━━━━━━━━━━━━━━━━━",
            f"Strike : *{trade['strike']} {trade['side']}*",
            f"Premium: ₹{trade['prem']}",
            f"Entry  : ₹{trade['entry_lo']} – ₹{trade['entry_hi']}",
            f"SL     : ₹{trade['sl']}  (40%)",
            f"T1     : ₹{trade['t1']}  T2: ₹{trade['t2']}  T3: ₹{trade['t3']}",
            f"Capital: ₹{trade['capital']:.0f}  ({trade['lot']} qty)",
        ]
    else:
        lines.append("⚠ Confidence too low — *NO TRADE tonight*")

    tg_msg = "\n".join(lines)

    # ── Telegram ──
    try:
        import os
        from accounts.telegram_service import send
        owner_id = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "")
        if owner_id:
            send(owner_id, tg_msg, parse_mode="Markdown")
    except Exception as e:
        logger.warning("Night plan Telegram [%s]: %s", index, e)

    # ── SMS (compact) ──
    try:
        from accounts.sms_service import send_sms
        if trade:
            sms = (
                f"{index} Night Plan: {direction} {conf}%"
                f" | {trade['strike']}{trade['side']}"
                f" Prem {trade['prem']} SL {trade['sl']}"
                f" T1 {trade['t1']}"
            )
        else:
            sms = f"{index} Night Plan: {direction} {conf}% — NO TRADE tonight"
        send_sms(sms)
    except Exception as e:
        logger.warning("Night plan SMS [%s]: %s", index, e)


# ── Backtest & BHAV tasks (imported here so Celery auto-discovers them) ──────
# Actual logic lives in marketdata.backtest_engine to keep this file clean.

@shared_task(name="marketdata.tasks.download_nse_bhav")
def download_nse_bhav():
    """Download yesterday's NSE F&O BHAV copy and store option OI data."""
    from datetime import date, timedelta
    from marketdata.backtest_engine import download_bhav_for_date
    d = date.today() - timedelta(days=1)
    if d.weekday() >= 5:
        logger.info("BHAV skip: %s is weekend", d)
        return
    n = download_bhav_for_date(d)
    logger.info("BHAV downloaded %d rows for %s", n, d)
    return n


@shared_task(name="marketdata.tasks.run_all_backtests")
def run_all_backtests():
    """Weekly task: run 90-day backtest for all indices and persist results."""
    from marketdata.backtest_engine import run_backtest, save_backtest_result
    results = {}
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        logger.info("Running backtest: %s", idx)
        try:
            result = run_backtest(idx, days=90)
            run = save_backtest_result(result)
            results[idx] = {
                "accuracy": result.get("accuracy_pct", 0),
                "trades":   result.get("total_trades", 0),
                "run_id":   run.pk if run else None,
            }
        except Exception as e:
            logger.error("Backtest failed [%s]: %s", idx, e)
            results[idx] = {"error": str(e)}
    return results


@shared_task(name="marketdata.tasks.run_single_backtest")
def run_single_backtest(index: str, days: int = 90):
    """On-demand backtest triggered from the UI."""
    from marketdata.backtest_engine import run_backtest, save_backtest_result
    from marketdata.models import BacktestRun
    # Mark as running
    run = BacktestRun.objects.create(
        index=index, period_days=days, status="RUNNING",
        celery_task_id=run_single_backtest.request.id or "",
    )
    try:
        result = run_backtest(index, days=days)
        if "error" in result:
            run.status = "FAILED"
            run.error_msg = result["error"]
            run.save()
            return {"error": result["error"]}
        # Populate the existing run row
        run.status       = "DONE"
        run.total_trades = result["total_trades"]
        run.wins         = result["wins"]
        run.losses       = result["losses"]
        run.accuracy_pct = result["accuracy_pct"]
        run.total_pnl_pct= result.get("avg_pnl_pct", 0)
        run.data_quality = result["data_quality"]
        run.save()
        from marketdata.models import BacktestTrade
        from datetime import date as _date
        bt_rows = [BacktestTrade(
            run=run, trade_date=_date.fromisoformat(t["date"]),
            signal_dir=t["signal_dir"], confidence=t["confidence"],
            spot_entry=t["spot_entry"], spot_exit=t["spot_exit"],
            spot_chg_pct=t["spot_chg_pct"], option_entry=t["option_entry"],
            option_exit=t["option_exit"], pnl_pct=t["pnl_pct"],
            outcome=t["outcome"], signals_used=t["signals"],
            vix=t["vix"], pcr=t["pcr"], data_source=t["data_source"],
        ) for t in result["trades"]]
        BacktestTrade.objects.bulk_create(bt_rows)
        # Cache result for instant UI reads
        from django.core.cache import cache
        cache.set(f"backtest:result:{index}:{days}", result, timeout=3600)
        cache.set(f"backtest:run_id:{index}:{days}", run.pk, timeout=3600)
        return {"run_id": run.pk, "accuracy": result["accuracy_pct"]}
    except Exception as e:
        run.status = "FAILED"
        run.error_msg = str(e)
        run.save()
        logger.error("Backtest task failed [%s]: %s", index, e)
        raise
