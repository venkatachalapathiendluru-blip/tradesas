"""Celery tasks for signal generation and Telegram delivery."""

import logging
import os
import requests

from celery import shared_task

from .signal_pnl import signal_pnl_pct

logger = logging.getLogger(__name__)


@shared_task(name="accounts.generate_trade_signals", acks_late=True)
def generate_trade_signals(rapid=False, index=None):
    """
    Generate CE/PE signals and send Telegram alerts.
    Called every 5 min by Celery beat, or immediately when a rapid market
    event is detected (rapid=True bypasses the time-window gate so sudden
    moves outside the normal windows are still captured).
    """
    from .signal_engine import generate_signals_now

    # Heartbeat for marketdata.pipeline_watchdog — the main engine had none
    try:
        import time as _hb_time
        from django.core.cache import cache as _hb_cache

        _hb_cache.set("hb:trade_signals", _hb_time.time(), 7200)
    except Exception:
        pass

    created_signal_ids = []
    count = generate_signals_now(
        rapid=rapid, index=index, created_signal_ids=created_signal_ids
    )
    if count > 0:
        send_telegram_alerts.delay()
        # Trigger copy trading replication for new signals
        try:
            from accounts.models import TradeSignal
            new_sigs = TradeSignal.objects.filter(
                id__in=created_signal_ids,
                direction__in=["CE", "PE"],
                strategy_source="TREND",
            ).values_list("id", flat=True)
            if new_sigs:
                from copytrade.tasks import copy_trade_signal
                for sig_id in new_sigs:
                    copy_trade_signal.delay(sig_id)
        except Exception as _e:
            logger.warning("Copy trade dispatch failed: %s", _e)
        # Outbound webhooks — fire signal.new for each new signal
        try:
            full_sigs = TradeSignal.objects.filter(
                id__in=created_signal_ids,
                direction__in=["CE", "PE"],
                strategy_source="TREND",
            )
            for sig in full_sigs:
                fire_webhook_event("signal.new", {
                    "id": sig.pk,
                    "index": sig.index,
                    "direction": sig.direction,
                    "strategy_source": sig.strategy_source,
                    "signal_type": sig.signal_type,
                    "strike": sig.strike,
                    "entry_lo": float(sig.entry_lo or 0),
                    "entry_hi": float(sig.entry_hi or 0),
                    "stop_loss": float(sig.stop_loss or 0),
                    "target1": float(sig.target1 or 0),
                    "target2": float(sig.target2 or 0),
                    "confidence": sig.confidence,
                    "confidence_score": float(sig.confidence_score or 0),
                    "spot": float(sig.spot or 0),
                    "vix": float(sig.vix or 0),
                    "pcr": float(sig.pcr or 0),
                })
        except Exception as _we:
            logger.warning("Webhook dispatch failed: %s", _we)
    index_msg = f", index={index}" if index else ""
    return f"Generated {count} signals (rapid={rapid}{index_msg})"


@shared_task(
    name="accounts.send_telegram_alerts",
    autoretry_for=(Exception,),
    max_retries=3,
    retry_backoff=True,          # 1s, 2s, 4s
    retry_backoff_max=60,
    retry_jitter=True,
)
def send_telegram_alerts():
    """Send the latest official calls to all subscribed Telegram users."""
    from .models import TradeSignal, UserProfile, Subscription
    from django.utils import timezone
    from datetime import timedelta

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        logger.info("TELEGRAM_BOT_TOKEN not set — skipping Telegram delivery")
        return

    # Latest unsent official calls — one open call per index, callable engines
    # only (accounts.official_call). Was: every HIGH signal of any engine,
    # shadow engines included; the HIGH label did not predict outcomes.
    cutoff = timezone.now() - timedelta(minutes=25)
    signals = TradeSignal.objects.filter(
        direction__in=["CE", "PE"],
        is_sent_telegram=False,
        generated_at__gte=cutoff,
    ).exclude(reason__startswith="[DUP-CONTRACT #")   # same contract already alerted
    from .official_call import _callable_engines, is_official

    _engines = _callable_engines()
    signals = [s for s in signals if is_official(s, _engines)]

    if not signals:
        return

    # Recipients = linked private chats of users with an ACTIVE plan (or admins)
    # who left Telegram + signal alerts on, per index (see telegram_access).
    from .telegram_access import mark_blocked, recipients
    from .telegram_format import fmt_signal_row, strip_tags

    if not recipients():
        return

    from autotrade.signal_tracking import source_label

    for signal in signals:
        chat_ids = recipients(signal.index)
        if not chat_ids:
            continue                      # nobody follows this index; stays unsent until the cutoff
        msg = fmt_signal_row(signal, f"{source_label(signal.strategy_source)} ({signal.strategy_source} · {signal.signal_type})")
        try:   # what the other engines say (display only — official_call.consensus_map)
            from .official_call import consensus_for, consensus_text

            msg += f"\n🧭 {consensus_text(consensus_for(signal))}"
        except Exception:
            logger.warning("telegram: consensus line failed for signal %s", signal.id, exc_info=True)
        delivered = 0
        from .sharing_risk import watermark_tag
        from .telegram_format import apply_watermark

        for chat_id, uid in recipients(signal.index, with_users=True):
            msg_w = apply_watermark(msg, watermark_tag(uid))       # per-account leak tracing
            try:
                payload = {"chat_id": chat_id, "text": msg_w, "parse_mode": "HTML", "disable_web_page_preview": True}
                resp = requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage", json=payload, timeout=5,
                )
                code = getattr(resp, "status_code", None)
                if code == 400:
                    # Telegram refused the markup: resend as plain text instead of dropping the alert.
                    payload = {"chat_id": chat_id, "text": strip_tags(msg_w), "disable_web_page_preview": True}
                    resp = requests.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage", json=payload, timeout=5,
                    )
                    code = getattr(resp, "status_code", None)
                if code == 200:
                    delivered += 1
                elif code == 403:
                    mark_blocked(chat_id)       # user blocked the bot: stop retrying for a day
                    logger.warning("Telegram chat %s blocked the bot", chat_id)
                else:
                    logger.warning("Telegram send rejected for %s: HTTP %s", chat_id, code)
            except Exception as e:
                logger.warning(f"Telegram send failed for {chat_id}: {e}")

        # Only mark sent once at least one delivery actually succeeded, so a
        # total outage is retried on the next run instead of silently dropped.
        if delivered:
            signal.is_sent_telegram = True
            signal.save(update_fields=["is_sent_telegram"])


def _check_intraday_sl_hit(sig, signal_date):
    """
    Use yfinance 5m bars for signal_date to estimate whether the option SL
    was triggered intraday. Returns (sl_hit: bool, worst_option_price: float | None).
    For CE: checks the intraday spot LOW; for PE: checks the intraday spot HIGH.
    """
    try:
        import datetime as dt
        import pytz
        import yfinance as yf
        from optionchain.services import _bs_price

        if not getattr(sig, "expiry", None):
            return False, None

        ticker_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        yfk = ticker_map.get(sig.index, "^NSEI")

        end_date = signal_date + dt.timedelta(days=1)
        df = yf.download(
            yfk,
            start=str(signal_date),
            end=str(end_date),
            interval="5m",
            progress=False,
        )
        if df.empty:
            return False, None

        generated_at = getattr(sig, "generated_at", None)
        if generated_at:
            ist = pytz.timezone("Asia/Kolkata")
            if generated_at.tzinfo is None:
                generated_at = ist.localize(generated_at)
            else:
                generated_at = generated_at.astimezone(ist)
            if getattr(df.index, "tzinfo", None) is None:
                generated_at = generated_at.replace(tzinfo=None)
            df = df[df.index >= generated_at]
            if df.empty:
                return False, None

        worst_spot = (
            float(df["Low"].min()) if sig.direction == "CE" else float(df["High"].max())
        )

        next_exp = getattr(sig, "expiry", None)
        if next_exp <= signal_date:
            worst_opt = (
                max(0.0, worst_spot - sig.strike)
                if sig.direction == "CE"
                else max(0.0, sig.strike - worst_spot)
            )
        else:
            days_left = max(1, (next_exp - signal_date).days)
            T = days_left / 365
            sigma = max(0.10, float(sig.vix or 15) / 100) if sig.vix else 0.15
            ce_p, pe_p, _ = _bs_price(worst_spot, sig.strike, T, 0.065, sigma)
            worst_opt = ce_p if sig.direction == "CE" else pe_p

        sl_hit = worst_opt <= sig.stop_loss
        return sl_hit, round(worst_opt, 1)
    except Exception:
        return False, None


def _live_strike_ltp(
    index, strike, direction, expiry=None, instrument_key=None, require_identity=False
):
    """
    Last traded premium for a specific strike from the live option-chain cache.
    Strict callers require exact contract identity, trusted provenance, and
    fresh data; missing evidence returns None.
    """
    try:
        from datetime import date, datetime

        from optionchain.data_cache import cache_expiry_date, get as dc_get

        side = str(direction or "").upper()
        if side not in ("CE", "PE"):
            return None
        if require_identity and (not expiry or not instrument_key):
            return None

        cached = dc_get(index)
        if not cached:
            return None
        source = str(cached.get("source") or "").strip().lower()
        data_source = str(cached.get("data_source") or "").strip().lower()
        if bool(source) != bool(data_source) or (source and source != data_source):
            return None
        sources = {source, data_source} - {""}
        if require_identity and not sources:
            return None
        if "synthetic" in sources:
            return None
        if sources and (
            len(sources) != 1 or not sources.issubset({"upstox", "angelone", "broker"})
        ):
            return None
        if sources:
            from optionchain.data_cache import get_age

            if get_age(index) > 180:
                return None

        row = (cached.get("chain") or {}).get(int(strike)) or {}

        if expiry:
            expected_expiry = (
                expiry.date() if isinstance(expiry, datetime) else expiry
            )
            if not isinstance(expected_expiry, date):
                expected_expiry = date.fromisoformat(str(expected_expiry)[:10])
            cached_expiry = cache_expiry_date(row.get("expiry") or cached.get("expiry"))
            if cached_expiry != expected_expiry:
                return None

        if instrument_key:
            row_key = row.get(
                "call_instrument_key" if side == "CE" else "put_instrument_key"
            )
            if str(row_key or "").strip() != str(instrument_key).strip():
                return None

        ltp = row.get("ce" if side == "CE" else "pe")
        return float(ltp) if ltp and float(ltp) > 0 else None
    except Exception:
        pass
    return None


def _overnight_close(sig, signal_date):
    """
    For NIGHTPLAN (overnight-hold) signals: closing spot of the NEXT trading
    day after signal_date. Returns (spot, sigma, exit_date) or (None, None, None).
    Fetching a 4-day window and using the first available day skips
    weekends/holidays automatically.
    """
    try:
        import yfinance as yf
        import datetime as dt

        ticker_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        yfk = ticker_map.get(sig.index, "^NSEI")
        df = yf.download(
            yfk,
            start=str(signal_date + dt.timedelta(days=1)),
            end=str(signal_date + dt.timedelta(days=5)),
            interval="5m",
            progress=False,
        )
        if df.empty:
            return None, None, None
        exit_date = df.index[0].date()
        day_rows = df[[d.date() == exit_date for d in df.index]]
        close_spot = float(day_rows["Close"].iloc[-1])
        daily_range = float(day_rows["High"].max() - day_rows["Low"].min())
        sigma = min(0.35, max(0.10, (daily_range / close_spot) * 16))
        return close_spot, sigma, exit_date
    except Exception:
        return None, None, None


def _spot_at_close(sig, signal_date):
    """Fetch closing NIFTY spot via yfinance for backdated resolution."""
    try:
        import yfinance as yf
        import datetime as dt

        ticker_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        yfk = ticker_map.get(sig.index, "^NSEI")
        end_date = signal_date + dt.timedelta(days=1)
        df = yf.download(
            yfk,
            start=str(signal_date),
            end=str(end_date),
            interval="5m",
            progress=False,
        )
        if df.empty:
            return None, None
        close_spot = float(df["Close"].iloc[-1])
        # VIX proxy from low/high range
        daily_range = float(df["High"].max() - df["Low"].min())
        sigma = min(0.35, max(0.10, (daily_range / close_spot) * 16))
        return close_spot, sigma
    except Exception:
        return None, None


@shared_task(
    name="accounts.resolve_signal_outcomes",
    acks_late=True,
    autoretry_for=(Exception,),
    max_retries=2,
    retry_backoff=30,            # retry after 30s, then 60s
    retry_jitter=False,
)
def resolve_signal_outcomes():
    """
    Run at 3:35 PM IST — resolve today's PENDING signals against closing spot.
    Also catches PENDING signals from previous market days (in case Celery was down).
    Uses intraday B-S SL check so stop-hunt patterns are correctly marked LOSS
    even when the closing price would show a WIN.
    """
    from .models import TradeSignal
    from optionchain.services import _fetch_live_spot_and_vix, _bs_price
    from django.utils import timezone
    import datetime as dt

    today = timezone.localdate()
    ist = __import__("pytz").timezone("Asia/Kolkata")

    # Resolve today + any stale PENDING from past 7 market days (handles Celery downtime)
    cutoff = today - dt.timedelta(days=7)
    pending = TradeSignal.objects.filter(
        generated_at__date__gte=cutoff,
        generated_at__date__lte=today,
        outcome="PENDING",
        direction__in=["CE", "PE"],
    )

    if pending.exists():
        _record_event_move(today)

    resolved = 0
    for sig in pending:
        try:
            sig_date = sig.generated_at.astimezone(ist).date()
            is_today = sig_date == today
            is_nightplan = (getattr(sig, "strategy_source", "") or "") == "NIGHTPLAN"

            # NIGHTPLAN is an overnight-hold strategy — booking it at the SAME
            # day's close guarantees a theta loss before the thesis can play out.
            # Leave it PENDING today; resolve at the next trading day's close.
            if is_nightplan and is_today:
                continue

            # The algo's own result decides when a trade was placed on this
            # signal (half at T1, trail, time stop) — see signal_grading.
            from .signal_grading import apply_grade, grade_from_path, grade_from_trade, linked_trade

            _tr = linked_trade(sig)
            _tg = grade_from_trade(sig, _tr) if _tr is not None else None
            if _tg:
                apply_grade(sig, _tg)
                resolved += 1
                continue

            if not getattr(sig, "expiry", None) or not getattr(
                sig, "instrument_key", ""
            ):
                # No contract identity: replay on recorded 5-min prices (the
                # expiry is inferred from the snapshots), never a guess.
                _pg = grade_from_path(sig)
                if _pg:
                    apply_grade(sig, _pg)
                    resolved += 1
                    continue
                sig.resolution_note = (
                    "Outcome unresolved: exact contract identity is missing. "
                    "No expiry, premium, or outcome was inferred."
                )
                sig.save(update_fields=["resolution_note"])
                logger.warning(
                    "Outcome resolve skipped for signal %s: missing expiry or instrument_key",
                    sig.id,
                )
                continue

            # ── Get closing spot ──────────────────────────────────────────────
            if is_today:
                spot, vix = _fetch_live_spot_and_vix(sig.index)
                # SENSEX vol tracks India VIX like NIFTY — hardcoded 0.26
                # doubled every BS premium at resolution
                sigma = max(0.10, (vix or 15) / 100)
                res_date = today
            elif is_nightplan:
                # Overnight hold: exit at the NEXT trading day's close
                spot, sigma, res_date = _overnight_close(sig, sig_date)
                if spot is None or res_date is None or res_date > today:
                    continue  # exit day not complete yet — resolve tomorrow
                vix = sigma * 100
            else:
                # Backdated: use yfinance close for that date
                spot, sigma = _spot_at_close(sig, sig_date)
                if spot is None:
                    _pg = grade_from_path(sig)
                    if _pg:
                        apply_grade(sig, _pg)
                        resolved += 1
                        continue
                    # Still can't get data — skip for now
                    logger.warning(
                        f"No historical spot for {sig.index} {sig_date} — skipping signal {sig.id}"
                    )
                    continue
                vix = sigma * 100
                res_date = sig_date

            next_exp = sig.expiry
            is_expiry = next_exp <= res_date

            if is_today:
                close_val = _live_strike_ltp(
                    sig.index,
                    sig.strike,
                    sig.direction,
                    expiry=sig.expiry,
                    instrument_key=sig.instrument_key,
                    require_identity=True,
                )
                if not close_val:
                    sig.resolution_note = (
                        "Outcome unresolved: fresh exact-contract LTP was unavailable "
                        "at resolution time. No modelled premium or outcome was used."
                    )
                    sig.save(update_fields=["resolution_note"])
                    logger.warning(
                        "Outcome resolve skipped for signal %s: exact live LTP unavailable",
                        sig.id,
                    )
                    continue
            elif is_expiry:
                close_val = (
                    max(0, spot - sig.strike)
                    if sig.direction == "CE"
                    else max(0, sig.strike - spot)
                )
            else:
                days_left = max(1, (next_exp - res_date).days)
                T = days_left / 365
                ce_p, pe_p, _ = _bs_price(spot, sig.strike, T, 0.065, sigma)
                close_val = ce_p if sig.direction == "CE" else pe_p

            entry_mid = (sig.entry_lo + sig.entry_hi) / 2

            # ── Real-candle replay (first touch) ─────────────────────────────
            # The contract's actual 1-minute path decides when available, with
            # the live tracker's first-touch rules. The close-based logic below
            # cannot see a target hit intraday: 2026-10-01 22400PE / 22350PE hit
            # T1 by 12:56 / 13:43, faded by the close, and were booked LOSS.
            # Overnight NIGHTPLAN holds are excluded (single-day replay).
            replay = None
            if not is_nightplan:
                try:
                    from .signal_replay import replay_signal

                    replay = replay_signal(sig, res_date)
                except Exception as _rp_exc:
                    logger.warning("Replay failed for signal %s: %s", sig.id, _rp_exc)
                    replay = None

            # ── Intraday SL check (before using close price) ──────────────────
            # If the option hit SL intraday before recovering, it's a real LOSS
            # regardless of the favourable closing price.
            sl_hit_intraday, worst_opt_price = (
                (False, None) if replay else _check_intraday_sl_hit(sig, res_date)
            )

            if replay:
                outcome = replay["outcome"]
                observed_close = close_val
                close_val = float(replay["exit_price"])  # exit at the level touched
                direction_note = ""
                if outcome == "LOSS":
                    sig.failure_reason = "SL_HIT"
            elif sl_hit_intraday and close_val >= sig.target1:
                # Stop-hunt pattern: SL hit then market reversed
                observed_close = close_val
                outcome = "LOSS"
                close_val = worst_opt_price  # Exit at the SL-breach price
                direction_note = (
                    f"⚠ Stop-hunt: intraday option estimate ~₹{worst_opt_price} hit SL ₹{sig.stop_loss:.0f}. "
                    f"Market then reversed (observed close ₹{observed_close:.0f}). "
                    f"Direction was correct but SL taken out."
                )
                sig.failure_reason = "STOP_HUNT"
            else:
                direction_note = ""
                if close_val >= sig.target2:
                    outcome = "WIN_T2"
                elif close_val >= sig.target1:
                    outcome = "WIN_T1"
                elif close_val <= sig.stop_loss or (
                    entry_mid > 0 and close_val < sig.entry_lo
                ):
                    outcome = "LOSS"
                else:
                    outcome = "EXPIRED"

            # For LOSS: exit at SL price, not EOD close (which can be far below SL
            # due to theta decay or continued adverse move — trader would have exited
            # at SL). Applies to EVERY loss path, including intraday-SL-hit: booking
            # the raw close used to record -100% "losses" on options that decayed to
            # ~0 by expiry when the strategy's actual max loss was the SL (~25%).
            if outcome == "LOSS":
                exit_val = max(close_val, float(sig.stop_loss or 0))
            elif outcome == "WIN_T2":
                # Symmetric with the loss rule: a resting T2 order exits at T2.
                exit_val = min(close_val, float(sig.target2))
            else:
                exit_val = close_val

            pnl = signal_pnl_pct(sig.entry_lo, sig.entry_hi, round(exit_val, 1))   # from the STORED (1-dp) exit price
            if pnl is None:          # unusable entry range: stored 0 before, unchanged
                pnl = 0

            update_fields = [
                "outcome",
                "exit_price",
                "pnl_pct",
                "resolved_at",
                "resolution_note",
            ]
            sig.outcome = outcome
            sig.exit_price = round(exit_val, 1)
            sig.pnl_pct = pnl
            sig.resolved_at = timezone.now()

            gen_time = sig.generated_at.astimezone(ist).strftime("%I:%M %p")
            entry_spot = sig.spot or 0
            spot_chg = round(spot - entry_spot, 0) if entry_spot else 0
            pct_chg = round(spot_chg / entry_spot * 100, 2) if entry_spot else 0
            backdated = f" [backdated from {sig_date}]" if not is_today else ""

            if outcome in ("WIN_T1", "WIN_T2"):
                sig.resolution_note = (
                    f"EOD{backdated}: {sig.index} premium ₹{close_val:.0f} "
                    f"(entry ₹{entry_mid:.0f}). Spot {spot_chg:+.0f} pts ({pct_chg:+.2f}%) "
                    f"from {entry_spot:.0f} @ {gen_time}. Target hit. {direction_note}"
                )
            elif outcome == "LOSS":
                # Loss-reason note must describe the ACTUAL resolution branch.
                # A close below the entry zone that never hit SL (signals 43/52:
                # EOD between SL and entry_lo) is NOT a stop-loss hit — for those,
                # close_val > stop_loss. Genuine SL branches (intraday stop-hunt or
                # EOD close ≤ SL) keep the "Stop-loss hit" wording.
                if close_val <= float(sig.stop_loss or 0):
                    sig.resolution_note = (
                        f"EOD{backdated}: {sig.index} exited at SL ₹{exit_val:.0f} "
                        f"(EOD ₹{close_val:.0f}). Entry ₹{entry_mid:.0f}. "
                        f"Spot {spot_chg:+.0f} pts ({pct_chg:+.2f}%). "
                        f"Stop-loss hit. {direction_note}"
                    )
                else:
                    sig.resolution_note = (
                        f"EOD{backdated}: {sig.index} EOD premium ₹{close_val:.0f} "
                        f"closed below entry zone (SL ₹{sig.stop_loss:.0f} not hit). "
                        f"Entry ₹{entry_mid:.0f}. "
                        f"Spot {spot_chg:+.0f} pts ({pct_chg:+.2f}%). {direction_note}"
                    )
            else:
                sig.resolution_note = (
                    f"EOD{backdated}: Expired without T1/SL. "
                    f"Premium ₹{close_val:.0f} vs entry ₹{entry_mid:.0f} @ {gen_time}."
                )

            if replay:
                sig.resolution_note = (
                    f"REPLAY{backdated}: {replay['note']} — first touch on the "
                    f"contract's real 1-min candles. Entry ₹{entry_mid:.0f}, "
                    f"exit ₹{close_val:.1f}; close-based estimate was ₹{observed_close:.0f}."
                )
                if outcome == "LOSS":
                    update_fields.append("failure_reason")

            # Post-mortem failure analysis for LOSS
            if outcome == "LOSS" and not getattr(sig, "failure_reason", None):
                try:
                    from .market_events import detect_trap_type

                    trap_code, reason_text = detect_trap_type(sig)
                    sig.trap_type = trap_code
                    sig.failure_reason = reason_text
                    update_fields += ["trap_type", "failure_reason"]
                except Exception as te:
                    logger.warning(f"Trap analysis failed for signal {sig.id}: {te}")
            elif outcome == "LOSS" and sig.failure_reason:
                update_fields += ["failure_reason"]

            sig.save(update_fields=update_fields)
            resolved += 1
            logger.info(
                f"Resolved {sig.index} {sig.direction} {sig_date} → {outcome} (PnL {pnl}%)"
            )

        except Exception as e:
            logger.warning(f"Outcome resolve failed for signal {sig.id}: {e}")

    # Signals the live tracker closed intraday are regraded on their trade's
    # actual result once that trade has closed.
    regraded = 0
    try:
        from .signal_grading import NOTE_TRADE, apply_grade, grade_from_trade, linked_trade

        recent = (TradeSignal.objects.filter(generated_at__date__gte=cutoff)
                  .exclude(outcome="PENDING").exclude(resolution_note__startswith=NOTE_TRADE))
        for sig in recent:
            _tr = linked_trade(sig)
            _tg = grade_from_trade(sig, _tr) if _tr is not None else None
            if _tg:
                apply_grade(sig, _tg)
                regraded += 1
    except Exception as e:
        logger.warning("Trade-truth regrade pass failed: %s", e)

    return f"Resolved {resolved} signals, regraded {regraded} on trade results"


@shared_task(name="accounts.track_live_signal_outcomes")
def track_live_signal_outcomes():
    """
    Run every 5 min during market hours (9:15 AM – 3:30 PM IST).
    Checks each PENDING TradeSignal against live option chain LTP.
    Marks WIN_T1 / WIN_T2 / LOSS immediately when hit — no more signals
    staying PENDING all day while SL was blown hours ago.

    Also detects stop-hunt: SL hit intraday but price recovered past T1.
    """
    import pytz
    from django.utils import timezone
    from .models import TradeSignal

    ist = pytz.timezone("Asia/Kolkata")
    now_ist = timezone.now().astimezone(ist)
    # Only run during market hours
    if not (
        now_ist.weekday() < 5
        and (now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 15))
        and (now_ist.hour < 15 or (now_ist.hour == 15 and now_ist.minute <= 30))
    ):
        return "Outside market hours"

    # Opening range protection: first 40 min (9:15-9:55 AM) are extremely volatile.
    # Institutional stop-hunts regularly dip below SL then recover. Block LOSS resolution
    # during this window — only allow WIN resolution (T1/T2 hits are valid even early).
    _in_opening_range = now_ist.hour == 9 and now_ist.minute < 55

    today = now_ist.date()
    # NIGHTPLAN is an overnight hold: resolve_signal_outcomes leaves it PENDING
    # on its own day and settles it after the next session. Tracking it live
    # booked S433 (13 Oct 2026) as WIN_T1 +42% at 14:35 the same afternoon.
    pending = TradeSignal.objects.filter(
        generated_at__date=today,
        outcome="PENDING",
        direction__in=["CE", "PE"],
    ).exclude(strategy_source="NIGHTPLAN")
    if not pending.exists():
        return "No PENDING signals today"

    resolved = 0
    for sig in pending:
        try:
            live_ltp = _live_strike_ltp(
                sig.index,
                sig.strike,
                sig.direction,
                expiry=getattr(sig, "expiry", None),
                instrument_key=getattr(sig, "instrument_key", "") or None,
                require_identity=True,
            )
            if not live_ltp or live_ltp <= 0:
                continue

            entry_mid = (sig.entry_lo + sig.entry_hi) / 2

            def _pl(x, _s=sig):          # canonical P&L for the note text
                return signal_pnl_pct(_s.entry_lo, _s.entry_hi, round(float(x), 1)) or 0.0

            outcome = None
            failure_reason = ""
            resolution_note = ""
            now_str = now_ist.strftime("%H:%M IST")

            if live_ltp >= sig.target2:
                outcome = "WIN_T2"
                resolution_note = (
                    f"T2 HIT LIVE at {now_str}: LTP ₹{live_ltp:.0f} ≥ T2 ₹{sig.target2:.0f}. "
                    f"Booked at T2. P&L: +{_pl(min(live_ltp, sig.target2)):.1f}%"
                )
            elif live_ltp >= sig.target1:
                outcome = "WIN_T1"
                resolution_note = (
                    f"T1 HIT LIVE at {now_str}: LTP ₹{live_ltp:.0f} ≥ T1 ₹{sig.target1:.0f}. "
                    f"P&L: +{_pl(live_ltp):.1f}%"
                )
            elif live_ltp <= sig.stop_loss:
                if _in_opening_range:
                    # Opening range (9:15-9:50 AM): stop-hunt zone — do NOT resolve LOSS.
                    # Price regularly pierces SL in the first 35 min then recovers.
                    logger.info(
                        "Opening-range SL skip: %s %s LTP ₹%.0f ≤ SL ₹%.0f (wait until 9:50)",
                        sig.index,
                        sig.direction,
                        live_ltp,
                        sig.stop_loss,
                    )
                else:
                    outcome = "LOSS"
                    failure_reason = "SL_HIT"
                    resolution_note = (
                        f"SL HIT LIVE at {now_str}: LTP ₹{live_ltp:.0f} ≤ SL ₹{sig.stop_loss:.0f}. "
                        f"P&L: {_pl(sig.stop_loss):.1f}%"
                    )

            if outcome:
                # For live SL hits: exit is at SL trigger price, not the LTP which may overshoot
                if outcome == "LOSS":
                    exit_ltp = (
                        sig.stop_loss
                    )  # exit at SL, not the live LTP which may be below SL
                elif outcome == "WIN_T2":
                    # Same resting-order assumption as the stop: a T2 sell order
                    # fills at T2, not at whatever later price the tracker saw.
                    # 15 Oct 2026 #457: T2 ₹328 was booked at ₹529 (+141.8 %).
                    exit_ltp = min(live_ltp, float(sig.target2))
                else:
                    exit_ltp = live_ltp
                pnl = signal_pnl_pct(sig.entry_lo, sig.entry_hi, round(exit_ltp, 1))   # from the STORED (1-dp) exit price
                if pnl is None:          # unusable entry range: stored 0 before, unchanged
                    pnl = 0
                sig.outcome = outcome
                sig.exit_price = round(exit_ltp, 1)
                sig.pnl_pct = pnl
                sig.resolved_at = timezone.now()
                sig.resolution_note = resolution_note
                update_fields = [
                    "outcome",
                    "exit_price",
                    "pnl_pct",
                    "resolved_at",
                    "resolution_note",
                ]
                if failure_reason:
                    sig.failure_reason = failure_reason
                    update_fields.append("failure_reason")
                sig.save(update_fields=update_fields)
                resolved += 1
                logger.info(
                    f"LIVE resolve: {sig.index} {sig.direction} {sig.strike} → {outcome} @ ₹{live_ltp}"
                )

        except Exception as e:
            logger.warning(f"Live outcome track failed for signal {sig.id}: {e}")

    # Auto-expire scalp signals past their hold window (15 min) if not yet resolved.
    # The 15-min hold belongs to the SCALP engine (scalp_engine.SCALP_HOLD_MIN).
    # VOLPROFILE / SMARTMONEY / OCCHAIN also carry signal_type="SCALP" but publish
    # intraday-sized targets (_clamp_intraday_targets caps T1 at ~+22%); expiring
    # them at 15 min judged them on a horizon their own plan never had, and the
    # premature EXPIREDs tripped _engine_cold_today. They resolve on live T1/SL
    # tracking or at EOD instead, like TREND.
    _scalp_pending = TradeSignal.objects.filter(
        generated_at__date=today,
        outcome="PENDING",
        signal_type="SCALP",
        strategy_source="SCALP",
    )
    for _sc in _scalp_pending:
        _age_min = (timezone.now() - _sc.generated_at).total_seconds() / 60
        if _age_min < 15:
            continue

        _exit_ltp = _live_strike_ltp(
            _sc.index,
            _sc.strike,
            _sc.direction,
            expiry=getattr(_sc, "expiry", None),
            instrument_key=getattr(_sc, "instrument_key", "") or None,
            require_identity=True,
        )
        if not _exit_ltp or _exit_ltp <= float(_sc.stop_loss or 0):
            continue

        _entry_mid = ((_sc.entry_lo or 0) + (_sc.entry_hi or 0)) / 2
        _sc.outcome = "EXPIRED"
        _sc.resolved_at = timezone.now()
        _sc.exit_price = round(_exit_ltp, 1)
        _sc.pnl_pct = signal_pnl_pct(_sc.entry_lo, _sc.entry_hi, round(_exit_ltp, 1))   # from the STORED (1-dp) exit price
        if _sc.pnl_pct is None:          # unusable entry range: stored 0 before, unchanged
            _sc.pnl_pct = 0
        _sc.resolution_note = (
            f"Scalp auto-expired after {int(_age_min)}min — T1 not reached in hold "
            f"window. Exit ₹{_exit_ltp:.0f} ({_sc.pnl_pct:+.1f}%)"
        )
        _sc.save(
            update_fields=[
                "outcome",
                "resolved_at",
                "exit_price",
                "pnl_pct",
                "resolution_note",
            ]
        )
        logger.info(
            "Scalp expired: %s %s %s after %.0fmin",
            _sc.index,
            _sc.direction,
            _sc.strike,
            _age_min,
        )
        resolved += 1

    return f"Live-resolved {resolved} signals"


def _record_event_move(today):
    """
    After market close, record actual market move in any MarketEvent for today.
    Uses NIFTY (^NSEI) as primary proxy; falls back to SENSEX if unavailable.
    """
    try:
        from .models import MarketEvent

        events = MarketEvent.objects.filter(
            date=today, actual_nifty_move_pct__isnull=True
        )
        if not events.exists():
            return

        import yfinance as yf
        import warnings

        warnings.filterwarnings("ignore")
        move_pct = None
        for _yfk in ["^NSEI", "^BSESN"]:  # NIFTY preferred, SENSEX fallback
            df = yf.download(
                _yfk,
                period="2d",
                interval="1d",
                progress=False,
                auto_adjust=True,
                timeout=10,
            )
            if df is not None and len(df) >= 2:
                prev_close = float(df["Close"].iloc[-2])
                today_close = float(df["Close"].iloc[-1])
                move_pct = round((today_close - prev_close) / prev_close * 100, 2)
                break
        if move_pct is None:
            return

        events.update(actual_nifty_move_pct=move_pct)
        logger.info(
            f"Recorded market move {move_pct:+.2f}% for {events.count()} event(s) on {today}"
        )
    except Exception as e:
        logger.debug(f"Event move recording failed: {e}")


@shared_task(name="accounts.cleanup_old_signals")
def cleanup_old_signals():
    """
    Run daily at 4:00 PM IST — delete signals older than RETAIN_SIGNALS_DAYS
    (default 365; 0 = keep all). Signals are platform-wide (~10 a day), not
    per user; the old hardcoded 7 days erased the backtest/track-record
    history and orphaned AutoTrade.signal_ref links.
    """
    from .models import TradeSignal
    from django.conf import settings
    from django.utils import timezone
    from datetime import timedelta

    days = int(getattr(settings, "RETAIN_SIGNALS_DAYS", 365) or 0)
    if days <= 0:
        return "Signal retention disabled — nothing deleted"
    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = TradeSignal.objects.filter(generated_at__lt=cutoff).delete()
    logger.info(f"Cleanup: deleted {deleted} signals older than {days} days")
    return f"Deleted {deleted} old signals"


@shared_task(name="accounts.check_upstox_auth")
def check_upstox_auth():
    """
    Run at 9:00 AM Mon-Fri. If Upstox is not authenticated, sends a Telegram
    alert to the owner so they can reconnect before trading starts.
    """
    try:
        from optionchain.upstox import is_authenticated

        if is_authenticated():
            logger.info("Upstox auth check: already connected — OK")
            return "upstox_ok"

        import os

        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "")
        if not bot_token or not chat_id:
            logger.warning(
                "Upstox not connected but Telegram not configured — skipping alert"
            )
            return "no_telegram"

        msg = (
            "⚠️ *Upstox Not Connected*\n\n"
            "Option prices are currently estimated (not live traded prices).\n\n"
            "🔌 *Connect now:*\n"
            "http://127.0.0.1:8002/marketdata/upstox/auth/\n\n"
            "Do this before 9:15 AM for accurate CE/PE prices, real OI and bid/ask data."
        )
        import requests as _req

        _req.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": __import__("accounts.telegram_format", fromlist=["x"]).markdown_to_html(msg), "parse_mode": "HTML"},
            timeout=8,
        )
        logger.warning("Upstox not connected at 9:00 AM — Telegram alert sent")
        return "alert_sent"
    except Exception as e:
        logger.error("check_upstox_auth task error: %s", e)
        return "error"


@shared_task(
    name="accounts.morning_email_digest",
    autoretry_for=(Exception,),
    max_retries=2,
    retry_backoff=120,           # retry after 2 min, then 4 min
    retry_jitter=True,
)
def morning_email_digest():
    """Send 9:00 AM market open summary email to all active subscribers."""
    from .models import Subscription, TradeSignal
    from django.core.mail import send_mail
    from django.utils import timezone
    from datetime import timedelta
    from django.conf import settings

    today = timezone.localdate()
    signals = TradeSignal.objects.filter(generated_at__date=today).order_by(
        "-confidence_score"
    )[:6]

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

    from django.contrib.auth.models import User as _U

    from .models import entitled_user_ids

    emails = (
        _U.objects.filter(id__in=entitled_user_ids())
        .exclude(email="")
        # Trader Profile → Notifications → Morning Digest Email (no profile = on)
        .exclude(profile__notify_morning_digest=False)
        .values_list("email", flat=True)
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
            # Log the plan users are actually sent, as the day's official row.
            if not plan.get("error"):
                from marketdata.views import _save_night_plan_log

                _save_night_plan_log(plan, index, force=True)
            _send_night_plan_notification(index, plan)
            results.append(
                f"{index}: {plan.get('direction_bias')} {plan.get('trade_permission')} {plan.get('confidence')}%"
            )
        except Exception as e:
            logger.error("night_plan_alert [%s]: %s", index, e)
            results.append(f"{index}: ERROR {e}")

    # BANKNIFTY has a Swing Brief tab but no alert — log its 3 PM plan anyway
    # so its track record exists (it only got rows from 15:00–15:30 page views).
    try:
        plan = compute_night_plan("BANKNIFTY")
        if not plan.get("error"):
            from marketdata.views import _save_night_plan_log

            _save_night_plan_log(plan, "BANKNIFTY", force=True)
    except Exception as e:
        logger.error("night_plan_alert [BANKNIFTY log]: %s", e)

    return " | ".join(results)


def _send_night_plan_notification(index: str, plan: dict):
    """Format and send Telegram + SMS for the night plan."""
    direction_bias = plan.get("direction_bias", "NEUTRAL")
    trade_permission = plan.get("trade_permission", "WAIT")
    conf = plan.get("confidence", 0)
    conf_label = plan.get("confidence_label", "LOW")
    trade = plan.get("trade")
    spot = plan.get("spot", 0)
    vix = plan.get("vix", 0)
    pcr = plan.get("pcr", 0)
    expiry = plan.get("expiry", "")
    dte = plan.get("dte", 0)
    ts = plan.get("generated_at", "")
    risk = plan.get("risk_level", "MODERATE")
    scenario = plan.get("scenario", {})
    closing = plan.get("closing_pattern", "")

    icon = (
        "📈"
        if direction_bias == "BULLISH"
        else ("📉" if direction_bias == "BEARISH" else "⚖")
    )

    lines = [
        f"{icon} *{index} Night Plan* — {ts}",
        f"━━━━━━━━━━━━━━━━━━",
        f"Bias: *{direction_bias}*  |  Trade: *{trade_permission}*  |  Risk: {risk}",
        f"Confidence: *{conf}%* ({conf_label})",
        f"Spot ₹{spot:,.0f}  |  VIX {vix}  |  PCR {pcr}",
        f"Expiry: {expiry} ({dte}d)  |  Close: {closing}",
    ]
    if scenario:
        lines.append(
            f"Scenario: Bull {scenario.get('bullish_prob',0)}% / "
            f"Side {scenario.get('sideways_prob',0)}% / "
            f"Bear {scenario.get('bearish_prob',0)}%"
        )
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
                f"{index} Night Plan: {direction_bias} {conf}%"
                f" | {trade['strike']}{trade['side']}"
                f" Prem {trade['prem']} SL {trade['sl']}"
                f" T1 {trade['t1']}"
            )
        else:
            sms = f"{index} Night Plan: {direction_bias} {conf}% — NO TRADE tonight"
        send_sms(sms)
    except Exception as e:
        logger.warning("Night plan SMS [%s]: %s", index, e)


# ── Backtest & BHAV tasks (imported here so Celery auto-discovers them) ──────
# Actual logic lives in marketdata.backtest_engine to keep this file clean.


@shared_task(name="marketdata.tasks.download_nse_bhav")
def download_nse_bhav():
    """
    Download the most recent NSE F&O BHAV copy and store option OI data.

    Walk back up to 7 days to find the latest trading-day BHAV that is
    actually available (handles weekends, NSE market holidays, and late
    publication — file is usually online by 4 PM on the SAME day).
    """
    from datetime import date, timedelta
    from marketdata.backtest_engine import download_bhav_for_date
    from marketdata.models import HistoricalOptionSnapshot

    # Start from yesterday and look back up to 7 calendar days
    for offset in range(1, 8):
        d = date.today() - timedelta(days=offset)
        if d.weekday() >= 5:
            continue  # skip Saturday (5) and Sunday (6)
        # Skip if we already have data for this date
        if HistoricalOptionSnapshot.objects.filter(date=d).exists():
            logger.info("BHAV %s: already in DB, nothing to do", d)
            return 0
        n = download_bhav_for_date(d)
        if n > 0:
            logger.info("BHAV downloaded %d rows for %s", n, d)
            return n
        logger.warning("BHAV %s: no data (404/holiday?), trying previous day", d)

    logger.error("BHAV: could not find any downloadable BHAV in last 7 days")
    return 0


@shared_task(name="marketdata.tasks.run_all_backtests")
def run_all_backtests():
    """Weekly task: run 90-day backtest for all indices and persist results."""
    from marketdata.backtest_engine import run_backtest, save_backtest_result
    from django.core.cache import cache

    results = {}
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        logger.info("Running backtest: %s", idx)
        try:
            result = run_backtest(idx, days=90)
            run = save_backtest_result(result)
            acc = result.get("accuracy_pct", 0)
            results[idx] = {
                "accuracy": acc,
                "trades": result.get("total_trades", 0),
                "run_id": run.pk if run else None,
            }
            # Cache win rate (signal-engine context, 7-day TTL). A run with no
            # trades is a data failure, not a 0 % strategy: 18 Oct 2026 ran
            # with the network down and cached 0.0 for SENSEX/BANKNIFTY.
            if result.get("total_trades"):
                cache.set(f"backtest_wr_{idx}", acc / 100, timeout=7 * 24 * 3600)
            else:
                logger.warning("Backtest %s: no trades — win rate not cached", idx)
                continue
            logger.info("Backtest %s: %.1f%% win rate cached", idx, acc)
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
        index=index,
        period_days=days,
        status="RUNNING",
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
        run.status = "DONE"
        run.total_trades = result["total_trades"]
        run.wins = result["wins"]
        run.losses = result["losses"]
        run.accuracy_pct = result["accuracy_pct"]
        run.total_pnl_pct = result.get("avg_pnl_pct", 0)
        run.data_quality = result["data_quality"]
        run.save()
        from marketdata.models import BacktestTrade
        from datetime import date as _date

        bt_rows = [
            BacktestTrade(
                run=run,
                trade_date=_date.fromisoformat(t["date"]),
                signal_dir=t["signal_dir"],
                confidence=t["confidence"],
                spot_entry=t["spot_entry"],
                spot_exit=t["spot_exit"],
                spot_chg_pct=t["spot_chg_pct"],
                option_entry=t["option_entry"],
                option_exit=t["option_exit"],
                pnl_pct=t["pnl_pct"],
                # BacktestTrade.outcome choices are WIN/LOSS/SKIP (max_length=6);
                # PostgreSQL rejects the 18-char "DIRECTION_WIN_LOSS" outright.
                outcome="LOSS" if t["outcome"] == "DIRECTION_WIN_LOSS" else t["outcome"],
                signals_used=t["signals"],
                vix=t["vix"],
                pcr=t["pcr"],
                data_source=t["data_source"],
            )
            for t in result["trades"]
        ]
        BacktestTrade.objects.bulk_create(bt_rows)
        # Cache result for instant UI reads + signal engine win rate
        from django.core.cache import cache

        cache.set(f"backtest:result:{index}:{days}", result, timeout=3600)
        cache.set(f"backtest:run_id:{index}:{days}", run.pk, timeout=3600)
        if result.get("total_trades"):   # no trades = data failure, not 0 % (see run_all_backtests)
            cache.set(
                f"backtest_wr_{index}", result["accuracy_pct"] / 100, timeout=7 * 24 * 3600
            )
        return {"run_id": run.pk, "accuracy": result["accuracy_pct"]}
    except Exception as e:
        run.status = "FAILED"
        run.error_msg = str(e)
        run.save()
        logger.error("Backtest task failed [%s]: %s", index, e)
        raise


@shared_task(name="marketdata.tasks.refresh_fii_dii")
def refresh_fii_dii():
    """Refresh FII/DII data from Groww — runs daily at 4:15 PM after market close."""
    from marketdata.views import update_fii_dii_data

    try:
        result = update_fii_dii_data()
        logger.info("FII/DII refresh: %s", result)
        return result
    except Exception as e:
        logger.error("FII/DII refresh failed: %s", e)
        raise


@shared_task(name="accounts.monitor_trade_alerts")
def monitor_trade_alerts():
    """Run every 2 min during market hours — checks open alerts, trails SL, closes expired."""
    from marketdata.alert_engine import monitor_alerts

    monitor_alerts()

    # ── Previous Day VP level alerts ──────────────────────────────────────
    try:
        import pytz, datetime as _dt
        from django.core.cache import cache
        from marketdata.pdvp_signal_engine import get_pdvp_signal
        from marketdata.free_live_data import get_index_quote

        ist = pytz.timezone("Asia/Kolkata")
        now = _dt.datetime.now(ist)
        # Only during market hours 9:15–15:30
        _mins = now.hour * 60 + now.minute
        if 555 <= _mins <= 930 and now.weekday() < 5:
            for _idx in ("NIFTY", "SENSEX"):
                try:
                    _q = get_index_quote(_idx)
                    _spot = float(_q.get("price") or 0)
                    if not _spot:
                        continue
                    _sig = get_pdvp_signal(_idx, _spot)
                    _action = _sig.get("action", "WAIT")
                    if _action in ("WATCH_CE", "WATCH_PE", "BUY_CE", "BUY_PE"):
                        # Throttle: send once per 30 min per zone
                        _throttle_key = f"pdvp_alert_sent:{_idx}:{_sig.get('zone','')}"
                        if not cache.get(_throttle_key):
                            cache.set(_throttle_key, True, 1800)
                            _trigger = _sig.get("trigger", "")
                            _desc = _sig.get("description", "")
                            _vp = _sig.get("pdvp") or {}
                            _msg = (
                                f"📊 PDVP ALERT — {_idx}\n"
                                f"{_trigger}\n"
                                f"Spot: {_spot:,.0f} | VAH: {_vp.get('vah',0):,} | "
                                f"POC: {_vp.get('poc',0):,} | VAL: {_vp.get('val',0):,}\n"
                                f"{_desc}"
                            )
                            try:
                                from accounts.telegram_service import send_owner_message

                                send_owner_message(_msg)
                            except Exception:
                                pass
                except Exception:
                    pass
    except Exception:
        pass

    return "Alerts monitored"


@shared_task(name="accounts.signal_orchestrator")
def signal_orchestrator():
    """
    Run every 2 min during market hours.
    Orchestrates live signal updates, confidence evolution, trade health,
    entry re-validation, Smart Hold/Exit, and WebSocket broadcast.
    """
    import datetime

    now = datetime.datetime.now()
    if now.weekday() >= 5:
        return "Weekend — skipped"

    from marketdata.signal_orchestrator import orchestrate

    for index in ("NIFTY", "SENSEX"):
        try:
            result = orchestrate(index)
            logger.info(
                "Orchestrator [%s]: conf=%s health=%s",
                index,
                result.get("confidence", {}).get("current"),
                result.get("trade_health", {}).get("verdict"),
            )
        except Exception as e:
            logger.error("Orchestrator [%s] failed: %s", index, e)
    return "Orchestration complete"


@shared_task(name="accounts.eod_report")
def eod_report():
    """Send end-of-day report to all Telegram subscribers at 3:45 PM IST."""
    import datetime
    import pytz
    from marketdata.models import TradeAlert, TradeResult

    ist = pytz.timezone("Asia/Kolkata")
    today = datetime.date.today()

    report = {}
    for index in ("NIFTY", "SENSEX"):
        results = TradeResult.objects.filter(
            alert__index=index, alert__signal_date=today
        ).select_related("alert")

        wins = results.filter(outcome="WIN").count()
        losses = results.filter(outcome="LOSS").count()

        # Chase-avoided count: alerts that had CHASE/EXPIRED status but no trade result
        avoided = TradeAlert.objects.filter(
            index=index, signal_date=today, status="EXPIRED"
        ).count()

        best = results.filter(outcome="WIN").order_by("-pnl_pct").first()
        best_gain = float(best.pnl_pct) if best else 0
        best_trade = f"{best.alert.strike} {best.alert.direction}" if best else "—"

        # Tomorrow bias from night engine
        try:
            from marketdata.night_engine import compute_night_plan

            night = compute_night_plan(index)
            tomorrow_bias = (
                night.get("direction_bias", "NEUTRAL") if night else "NEUTRAL"
            )
        except Exception:
            tomorrow_bias = "NEUTRAL"

        if wins + losses > 0:
            report[index] = {
                "wins": wins,
                "losses": losses,
                "avoided": avoided,
                "best_gain": best_gain,
                "best_trade": best_trade,
                "tomorrow_bias": tomorrow_bias,
            }

    if report:
        from accounts.telegram_service import notify_eod_report

        notify_eod_report(report)
        logger.info("EOD report sent for %d indices", len(report))


@shared_task(name="accounts.ai_eod_summary")
def ai_eod_summary():
    """
    AI-powered EOD narrative summary — runs at 3:50 PM IST Mon-Fri.
    Generates a 3-5 sentence AI narrative (bull/bear score, today's signals,
    tomorrow's watchlist) and sends it to Pro-tier Telegram subscribers only.
    """
    import datetime
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    today = datetime.date.today()

    try:
        from marketdata.services.ai_provider import get_ai_provider
        from accounts.models import TradeSignal

        provider = get_ai_provider()

        summaries = []
        for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
            sigs = list(
                TradeSignal.objects.filter(
                    index=index,
                    generated_at__date=today,
                ).order_by("-generated_at")[:3]
            )
            if not sigs:
                continue

            last_sig = sigs[0]
            wins  = sum(1 for s in sigs if s.outcome in ("WIN_T1", "WIN_T2"))
            total = len(sigs)

            context = {
                "index": index,
                "direction": last_sig.direction,
                "spot": float(last_sig.spot or 0),
                "confidence_score": float(last_sig.confidence_score or 0),
                "quality_grade": getattr(last_sig, "quality_grade", "C"),
                "wins_today": wins,
                "signals_today": total,
                "vix": float(last_sig.vix or 0),
                "pcr": float(last_sig.pcr or 0),
            }

            try:
                narrative = provider.eod_summary(context)
            except AttributeError:
                # Provider doesn't have eod_summary — use morning_brief as fallback
                signals_list = [{"direction": s.direction, "outcome": s.outcome} for s in sigs]
                narrative = provider.morning_brief(signals_list, context)

            summaries.append({"index": index, "narrative": narrative, "context": context})

        if summaries:
            from accounts.telegram_service import notify_ai_eod_summary
            notify_ai_eod_summary(summaries, today)
            logger.info("AI EOD summary sent for %d indices", len(summaries))

    except Exception as exc:
        logger.warning("ai_eod_summary error: %s", exc)


@shared_task(name="marketdata.tasks.fetch_market_news")
def fetch_market_news():
    """
    Fetch latest market news from RSS feeds, classify sentiment,
    save new articles to DB, and update the Redis intelligence bundle.
    Runs every 5 minutes during market hours.
    """
    try:
        from marketdata.news_engine import get_news_intelligence, save_articles_to_db

        # Reuse the bundle marketdata.refresh_news_engine force-fetched (every
        # 3 min, 4-min cache). Forcing here too fetched every RSS provider
        # twice per cycle; a missing/expired bundle still triggers a fetch.
        bundle = get_news_intelligence(force=False)
        saved = save_articles_to_db(bundle["articles"])
        score = bundle["news_sentiment_score"]
        alert = bundle.get("high_impact_alert")
        logger.info(
            "News fetch: %d articles, sentiment=%s (%d), saved=%d, alert=%s",
            bundle["total_count"],
            bundle["sentiment"]["label"],
            score,
            saved,
            alert["title"][:40] if alert else "None",
        )
        return f"News OK: {bundle['total_count']} articles, score={score}"
    except Exception as e:
        logger.warning("News fetch failed: %s", e)
        return f"News fetch error: {e}"


# ── Stock F&O Screener Tasks ──────────────────────────────────────────────────


@shared_task(name="marketdata.tasks.run_stock_screener_scan")
def run_stock_screener_scan():
    """
    Scan top 50 F&O stocks for CE/PE and Futures signals.
    Saves results to StockSignal model and updates Redis cache.
    Runs every 30 min during market hours.
    """
    try:
        from marketdata.models_indicators import VIXIndicator
        from django.core.cache import cache
        import json as _json

        vix_row = VIXIndicator.objects.order_by("-date").first()
        vix = float(vix_row.vix_value) if vix_row else 15.0

        from marketdata.stock_signal_engine import scan_stocks

        signals = scan_stocks(vix=vix)

        if signals:
            import datetime as _dt

            cache.set(
                "stock_screener:results",
                {"signals": signals, "cached_at": _dt.datetime.now().strftime("%H:%M")},
                timeout=1800,
            )

            # Persist top signals to DB
            from marketdata.models import StockSignal
            import datetime as _dt2

            today = _dt2.date.today()
            saved = 0
            for s in signals[:30]:
                if StockSignal.objects.filter(
                    symbol=s["symbol"], scan_date=today
                ).exists():
                    continue
                StockSignal.objects.create(
                    symbol=s["symbol"],
                    sector=s.get("sector", ""),
                    signal_type=(
                        "OPTION_CE" if s["direction"] == "BULLISH" else "OPTION_PE"
                    ),
                    direction=s["direction"],
                    grade=s.get("grade", "C"),
                    score=s.get("score", 0),
                    spot=s["spot"],
                    strike=s.get("strike"),
                    expiry=s.get("expiry", ""),
                    dte=s.get("dte", 7),
                    lot=s.get("lot", 100),
                    entry_lo=s["entry_lo"],
                    entry_hi=s["entry_hi"],
                    stop_loss=s["sl"],
                    target1=s["t1"],
                    target2=s["t2"],
                    rsi=s.get("rsi"),
                    ema20=s.get("ema20"),
                    ema50=s.get("ema50"),
                    atr_pct=s.get("atr_pct"),
                    vol_ratio=s.get("vol_ratio"),
                    chg_pct=s.get("chg_pct"),
                )
                saved += 1

            logger.info(
                "Stock scan: %d signals, %d saved, VIX=%.1f", len(signals), saved, vix
            )
            return f"Stock scan OK: {len(signals)} signals, {saved} saved"
        else:
            logger.info("Stock scan: no signals above threshold")
            return "Stock scan: 0 signals"
    except Exception as e:
        logger.error("run_stock_screener_scan error: %s", e)
        return f"Stock scan error: {e}"


@shared_task(name="marketdata.tasks.resolve_stock_signal_outcomes")
def resolve_stock_signal_outcomes():
    """
    Resolve PENDING stock signals using next-day closing prices.
    Runs at 4:00 PM after market close.
    """
    try:
        import datetime as _dt
        import yfinance as yf
        from marketdata.models import StockSignal

        yesterday = _dt.date.today() - _dt.timedelta(days=1)
        pending = StockSignal.objects.filter(
            outcome="PENDING", scan_date__lte=yesterday
        )

        if not pending.exists():
            return "No pending stock signals to resolve"

        symbols = list(pending.values_list("symbol", flat=True).distinct())
        tickers = [f"{s}.NS" for s in symbols]

        try:
            data = yf.download(
                tickers,
                period="2d",
                interval="1d",
                auto_adjust=True,
                progress=False,
                threads=True,
            )
        except Exception as e:
            return f"yf download error: {e}"

        resolved = 0
        for sig in pending:
            try:
                col = f"{sig.symbol}.NS"
                if len(symbols) == 1:
                    closes = data["Close"].dropna().tolist()
                else:
                    closes = (
                        data["Close"][col].dropna().tolist()
                        if col in data["Close"]
                        else []
                    )

                if not closes:
                    continue

                close_price = closes[-1]
                entry_mid = (float(sig.entry_lo) + float(sig.entry_hi)) / 2

                if close_price >= float(sig.target2):
                    sig.outcome = "WIN_T2"
                    sig.exit_price = sig.target2
                elif close_price >= float(sig.target1):
                    sig.outcome = "WIN_T1"
                    sig.exit_price = sig.target1
                elif close_price <= float(sig.stop_loss):
                    sig.outcome = "LOSS"
                    sig.exit_price = sig.stop_loss
                else:
                    sig.outcome = "EXPIRED"
                    sig.exit_price = round(close_price, 2)

                _stock_pnl = signal_pnl_pct(sig.entry_lo, sig.entry_hi, sig.exit_price)
                if _stock_pnl is not None:
                    sig.pnl_pct = _stock_pnl

                from django.utils import timezone

                sig.resolved_at = timezone.now()
                sig.save(
                    update_fields=["outcome", "exit_price", "pnl_pct", "resolved_at"]
                )
                resolved += 1
            except Exception as e:
                logger.warning("resolve stock signal %s: %s", sig.id, e)

        logger.info("Resolved %d stock signals", resolved)
        return f"Resolved {resolved} stock signals"
    except Exception as e:
        logger.error("resolve_stock_signal_outcomes error: %s", e)
        return f"Error: {e}"


# ── Nightly DB Backup ──────────────────────────────────────────────────────────

@shared_task(name="accounts.db_backup")
def db_backup():
    """
    Nightly database backup at 11 PM IST.

    Strategy by database backend:
      - SQLite (dev): copies db.sqlite3 → backups/db_YYYYMMDD.sqlite3
      - PostgreSQL (prod): runs pg_dump → backups/db_YYYYMMDD.sql.gz

    Retains last 30 backup files; deletes older ones.
    Returns a summary dict so Celery result backend records it.
    """
    import gzip
    import shutil
    import subprocess
    from datetime import date, timedelta
    from pathlib import Path

    from django.conf import settings as django_settings

    backup_dir = Path(django_settings.BASE_DIR) / "backups"
    backup_dir.mkdir(exist_ok=True)

    today = date.today().strftime("%Y%m%d")
    db = django_settings.DATABASES.get("default", {})
    engine = db.get("ENGINE", "")

    result = {"date": today, "backend": engine.split(".")[-1], "file": None, "error": None}

    try:
        if "sqlite3" in engine:
            src = Path(django_settings.BASE_DIR) / "db.sqlite3"
            dst = backup_dir / f"db_{today}.sqlite3"
            if not dst.exists():
                shutil.copy2(src, dst)
            result["file"] = str(dst)
            result["size_mb"] = round(dst.stat().st_size / 1_048_576, 2)

        elif "postgresql" in engine or "postgres" in engine:
            dst = backup_dir / f"db_{today}.sql.gz"
            if not dst.exists():
                pg_env = {
                    "PGHOST": db.get("HOST", "localhost"),
                    "PGPORT": str(db.get("PORT", 5432)),
                    "PGUSER": db.get("USER", ""),
                    "PGPASSWORD": db.get("PASSWORD", ""),
                    "PGDATABASE": db.get("NAME", ""),
                }
                dump_args = ["--format=plain", "--no-acl", "--no-owner", pg_env["PGDATABASE"]]
                # pg_dump refuses a newer server (host client 14 vs Docker
                # postgres:16 — every backup failed 2026-10-03..09). When the DB
                # runs in Docker, dump with the server's own pg_dump instead.
                container = __import__("os").getenv("PG_BACKUP_DOCKER_CONTAINER", "").strip()
                if container:
                    cmd = ["docker", "exec", "-e", "PGPASSWORD", container,
                           "pg_dump", "-U", pg_env["PGUSER"], *dump_args]
                else:
                    cmd = ["pg_dump", *dump_args]
                proc = subprocess.run(
                    cmd,
                    capture_output=True, env={**__import__("os").environ, **pg_env}, timeout=300,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"pg_dump failed: {proc.stderr.decode()[:500]}")
                with gzip.open(dst, "wb") as gz:
                    gz.write(proc.stdout)
            result["file"] = str(dst)
            result["size_mb"] = round(dst.stat().st_size / 1_048_576, 2)

        else:
            result["error"] = f"Unsupported DB backend: {engine}"
            logger.warning("[BACKUP] %s", result["error"])
            return result

        # Prune: keep the last 30 NIGHTLY files of this backend's series only.
        # Manual snapshots (db_before_*, pg_before_*, env backups) and the other
        # backend's files share this folder and were being pruned by age with
        # them (24 Oct 2026) — never touched now.
        import re as _re

        _nightly = _re.compile(r"^db_\d{8}\.sqlite3$" if "sqlite3" in engine else r"^db_\d{8}\.sql\.gz$")
        backups = sorted((p for p in backup_dir.iterdir() if p.is_file() and _nightly.match(p.name)),
                         key=lambda p: p.stat().st_mtime)
        to_delete = backups[:-30] if len(backups) > 30 else []
        for old in to_delete:
            old.unlink(missing_ok=True)
            logger.info("[BACKUP] Pruned old backup: %s", old.name)

        logger.info("[BACKUP] Completed: %s (%.1f MB)", result["file"], result["size_mb"])

    except Exception as exc:
        result["error"] = str(exc)
        logger.error("[BACKUP] Failed: %s", exc)

    return result


# ── Outbound Webhooks ─────────────────────────────────────────────────────────

@shared_task(name="accounts.deliver_webhook", max_retries=3, default_retry_delay=30)
def deliver_webhook(webhook_id: int, event: str, payload: dict) -> dict:
    """
    Deliver a signed JSON payload to a user's OutboundWebhook endpoint.
    Retried up to 3× with 30s delay on network / 5xx errors.
    HMAC-SHA256 signature sent as X-Webhook-Signature header when secret is set.
    """
    import hashlib
    import hmac
    import json
    import requests
    from django.db import models as dj_models
    from django.utils import timezone
    from accounts.models import OutboundWebhook

    try:
        wh = OutboundWebhook.objects.get(pk=webhook_id, is_active=True)
    except OutboundWebhook.DoesNotExist:
        return {"skipped": True, "reason": "webhook not found or inactive"}
    from accounts.telegram_access import entitled_ids

    if wh.user_id not in entitled_ids():          # plan lapsed after the delivery was queued
        return {"skipped": True, "reason": "plan not active"}

    body = json.dumps({"event": event, "data": payload, "timestamp": timezone.now().isoformat()})

    headers = {
        "Content-Type": "application/json",
        "X-StrykeX-Event": event,
        "User-Agent": "StrykeX-Webhook/1.0",
    }
    if wh.secret:
        sig = hmac.new(wh.secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        headers["X-Webhook-Signature"] = f"sha256={sig}"

    try:
        resp = requests.post(wh.url, data=body, headers=headers, timeout=10)
        OutboundWebhook.objects.filter(pk=webhook_id).update(
            last_fired_at=timezone.now(),
            last_status_code=resp.status_code,
            failure_count=0 if resp.ok else dj_models.F("failure_count") + 1,
        )
        return {"status": resp.status_code, "ok": resp.ok}
    except requests.RequestException as exc:
        OutboundWebhook.objects.filter(pk=webhook_id).update(
            failure_count=dj_models.F("failure_count") + 1,
        )
        raise deliver_webhook.retry(exc=exc)


def fire_webhook_event(event: str, payload: dict) -> None:
    """
    Enqueue deliver_webhook for all active webhooks subscribed to `event`.
    Called from signal generation and autotrade at the appropriate moment.
    """
    from accounts.models import OutboundWebhook
    # Webhooks stream live signals to an external URL, so they are a paid feature:
    # free, expired and trial-lapsed accounts must never receive them. (Before this
    # check, any registered account got every signal pushed to its own URL.)
    from accounts.telegram_access import entitled_ids

    allowed = entitled_ids()
    for wh in OutboundWebhook.objects.filter(is_active=True, user_id__in=allowed):
        if wh.subscribes_to(event):
            deliver_webhook.delay(wh.pk, event, payload)



@shared_task(name="accounts.sharing_watch", max_retries=0, ignore_result=True)
def sharing_watch():
    """Daily: message the owner the paid accounts that look shared by several people.
    Flags only; the admin page /admin-panel/sharing/ has the detail and the decision is human."""
    import os

    from django.core.cache import cache
    from django.utils import timezone

    from .sharing_risk import sharing_report
    from .telegram_format import card, esc, row

    rows = [r for r in sharing_report(days=7) if r["suspicious"]]
    if not rows:
        return "none"
    owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    if not owner or not cache.add(f"sharing_watch_sent:{timezone.now().date()}", 1, 23 * 3600):
        return f"{len(rows)} flagged (not sent)"
    body = [row(f"{r['username'][:18]:18s}", f"score {r['score']} · " + ", ".join(r["flags"])) for r in rows[:8]]
    from accounts.telegram_service import send

    send(owner, card(f"{len(rows)} account(s) may be shared", body, footer="Details: /admin-panel/sharing/", emoji="🕵️"))
    return f"{len(rows)} flagged"


@shared_task(name="accounts.signal_quality_report_weekly")
def signal_quality_report_weekly():
    """Sunday: write the read-only signal quality report (30 days) to
    logs/signal_quality/<date>.md — re-run the 2026-10-11 analysis on fresh
    data before changing any engine rule."""
    from .signal_quality_report import save_report

    return save_report(30)
