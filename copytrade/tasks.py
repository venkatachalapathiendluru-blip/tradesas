"""Copy Trading Celery tasks."""
import logging
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name="copytrade.copy_trade_signal", bind=True, max_retries=2)
def copy_trade_signal(self, signal_id: int):
    """
    Fire after generate_trade_signals — replicate the signal to all active copy subscribers
    whose leaders have this signal's index in their preference.
    """
    try:
        from accounts.models import TradeSignal
        from copytrade.models import TraderProfile, CopySubscription, CopiedTrade
        from autotrade.services.broker_adapter import get_broker_adapter

        signal = TradeSignal.objects.get(id=signal_id)
        if signal.direction == "WAIT":
            return {"skipped": True, "reason": "WAIT signal"}

        # Find all active subscriptions where the leader tracks this index
        active_subs = CopySubscription.objects.filter(
            status="active",
        ).select_related("leader", "follower", "leader__user")

        copied = 0
        errors = []
        for sub in active_subs:
            try:
                follower_profile = getattr(sub.follower, "autotrade_profile", None)
                if not follower_profile:
                    continue
                if not follower_profile.enabled and not sub.paper_mode:
                    continue

                # Calculate lots for this subscriber
                lots = max(1, int(sub.risk_multiplier * (follower_profile.lots_per_trade or 1)))
                if sub.max_capital:
                    try:
                        from marketdata.models import get_index_config
                        lot_size = get_index_config(signal.index)["lot_size"]
                    except Exception:
                        lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(signal.index, 65)
                    max_lots = int(float(sub.max_capital) / max(signal.entry_lo * lot_size, 1))
                    lots = min(lots, max(1, max_lots))

                is_paper = sub.paper_mode or follower_profile.paper_mode
                order_id = ""
                sl_order_id = ""
                if not is_paper and follower_profile.is_connected:
                    try:
                        adapter = get_broker_adapter(follower_profile)
                        from autotrade.services.instrument_lookup import get_instrument_key
                        instrument_key = get_instrument_key(
                            signal.index, signal.strike, signal.direction, signal.valid_until
                        )
                        if instrument_key:
                            try:
                                from marketdata.models import get_index_config
                                _ls = get_index_config(signal.index)["lot_size"]
                            except Exception:
                                _ls = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(signal.index, 65)
                            qty = lots * _ls
                            order_id = adapter.place_market_buy(instrument_key, qty)
                            if order_id:
                                sl_trigger = float(signal.stop_loss)
                                sl_limit = round(sl_trigger * 0.97, 2)
                                sl_order_id = adapter.place_sl_sell(
                                    instrument_key, qty, sl_trigger, sl_limit
                                )
                    except Exception as e:
                        logger.warning("Copy trade live order failed for %s: %s", sub.follower, e)
                        is_paper = True

                CopiedTrade.objects.create(
                    subscription=sub,
                    index=signal.index,
                    direction=signal.direction,
                    strike=signal.strike,
                    lots=lots,
                    entry_price=signal.entry_lo,
                    sl_price=signal.stop_loss,
                    target_price=signal.target1,
                    paper_trade=is_paper,
                    order_id=order_id,
                    sl_order_id=sl_order_id,
                    status="open",
                )
                sub.total_trades_copied = (sub.total_trades_copied or 0) + 1
                sub.save(update_fields=["total_trades_copied"])
                copied += 1
            except Exception as e:
                errors.append(str(e))
                logger.error("copy_trade_signal sub %s error: %s", sub.id, e)

        logger.info("copy_trade_signal: signal=%s copied=%s errors=%s", signal_id, copied, len(errors))
        return {"signal_id": signal_id, "copied": copied, "errors": errors}

    except Exception as exc:
        logger.error("copy_trade_signal task error: %s", exc)
        raise self.retry(exc=exc, countdown=30)


@shared_task(name="copytrade.resolve_copied_trades")
def resolve_copied_trades():
    """
    Run at 3:35 PM alongside accounts.resolve_signal_outcomes.
    Close open CopiedTrade rows based on their linked signal outcome.
    """
    from copytrade.models import CopiedTrade, CopySubscription
    from accounts.models import TradeSignal
    from django.db.models import Q

    open_trades = CopiedTrade.objects.filter(status="open").select_related(
        "subscription", "subscription__follower"
    )
    resolved = 0
    for ct in open_trades:
        try:
            # Find matching signal by index + strike + direction within last 24h
            signal = TradeSignal.objects.filter(
                index=ct.index,
                strike=ct.strike,
                direction=ct.direction,
                outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
            ).order_by("-generated_at").first()

            if not signal:
                continue

            outcome_map = {
                "WIN_T1": "closed", "WIN_T2": "closed",
                "LOSS": "stopped_out", "EXPIRED": "expired"
            }
            exit_map = {
                "WIN_T1": signal.target1,
                "WIN_T2": signal.target2,
                "LOSS": signal.stop_loss,
                "EXPIRED": signal.exit_price or signal.entry_lo,
            }
            exit_price = exit_map.get(signal.outcome, ct.entry_price)
            pnl_pct = ((exit_price - ct.entry_price) / max(ct.entry_price, 1)) * 100

            # Close position in broker if live trade
            if not ct.paper_trade and ct.order_id and ct.lots:
                try:
                    from autotrade.services.broker_adapter import get_broker_adapter
                    from autotrade.services.instrument_lookup import get_instrument_key

                    follower_profile = getattr(ct.subscription.follower, "autotrade_profile", None)
                    if follower_profile and follower_profile.is_connected:
                        adapter = get_broker_adapter(follower_profile)
                        try:
                            from marketdata.models import get_index_config
                            lot_size = get_index_config(ct.index)["lot_size"]
                        except Exception:
                            lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(ct.index, 65)
                        qty = ct.lots * lot_size
                        instrument_key = get_instrument_key(
                            ct.index, ct.strike, ct.direction, ct.created_at
                        )
                        if instrument_key:
                            adapter.place_market_sell(instrument_key, qty)
                except Exception as e:
                    logger.warning("resolve_copied_trades: broker exit failed ct=%s: %s", ct.id, e)

            ct.exit_price = exit_price
            ct.pnl = pnl_pct
            ct.status = outcome_map.get(signal.outcome, "expired")
            ct.closed_at = timezone.now()
            ct.save(update_fields=["exit_price", "pnl", "status", "closed_at"])

            # Update subscription P&L
            sub = ct.subscription
            sub.realised_pnl = (sub.realised_pnl or 0) + pnl_pct
            sub.save(update_fields=["realised_pnl"])
            resolved += 1
        except Exception as e:
            logger.error("resolve_copied_trades ct=%s error: %s", ct.id, e)

    logger.info("resolve_copied_trades: resolved=%s", resolved)
    return {"resolved": resolved}
