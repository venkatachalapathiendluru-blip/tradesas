"""Copy Trading Celery tasks."""
import logging
from celery import shared_task
from django.utils import timezone

from autotrade.services.order_outcome import SubmissionUncertain

logger = logging.getLogger(__name__)


# COPY-TRADE LIVE ACTIVATION REQUIRES SEPARATE OWNER APPROVAL.
COPY_LIVE_EXECUTION_ENABLED = False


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

        # Event protection (shared gate; fails closed) — paper and live copies
        from autotrade.services.buyer_protection import event_entry_gate

        _ev_ok, _ev_reason = event_entry_gate()
        if not _ev_ok:
            logger.warning("copy_trade_signal %s skipped: %s", signal_id, _ev_reason)
            return {"skipped": True, "reason": _ev_reason}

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

                # Live copy routing has never functioned (the instrument lookup
                # below is called with a wrong signature) and is explicitly
                # disabled until the owner approves activation. Do NOT "fix"
                # the call without also flipping this flag deliberately.
                from autotrade.services.live_policy import live_path_block

                is_paper = (
                    sub.paper_mode or follower_profile.paper_mode
                    or not COPY_LIVE_EXECUTION_ENABLED
                    or bool(live_path_block("copytrade"))
                )
                order_id = ""
                sl_order_id = ""
                copy_status = "open"
                if not is_paper and follower_profile.is_connected:
                    try:
                        # Centralized execution safety gate — a real-money copy
                        # order must satisfy the same fail-closed boundary as
                        # every other live order (execution guard, live readiness,
                        # validated context, genuine fresh quote, idempotency).
                        try:
                            from autotrade.services.execution_guard import pre_trade_gate
                            _g_ok, _g_reason = pre_trade_gate(signal.index, paper_trade=False)
                            if not _g_ok:
                                logger.warning("copy live blocked %s: execution guard: %s",
                                               sub.follower, _g_reason)
                                continue
                        except Exception as _ge_exc:
                            logger.warning("copy live blocked %s (fail-closed): %s",
                                           sub.follower, _ge_exc)
                            continue
                        try:
                            from autotrade.services.live_readiness import (
                                live_readiness, notify_not_ready,
                            )
                            _ready, _issues = live_readiness(sub.follower, follower_profile)
                            if not _ready:
                                notify_not_ready(sub.follower, _issues, context="copy trading")
                                continue
                        except Exception as _lr_exc:
                            logger.warning("copy live blocked %s (fail-closed): %s",
                                           sub.follower, _lr_exc)
                            continue
                        adapter = get_broker_adapter(follower_profile)
                        from autotrade.services.instrument_lookup import get_instrument_key
                        from autotrade.services.quote_gate import (
                            claim_idempotency, get_live_quote, validate_execution_context,
                        )
                        instrument_key = get_instrument_key(
                            signal.index, signal.strike, signal.direction, signal.valid_until
                        )
                        if instrument_key:
                            _ctx_ok, _ctx_reason = validate_execution_context(
                                instrument_key, signal.index, signal.strike, signal.direction
                            )
                            if not _ctx_ok:
                                logger.warning("copy live blocked %s: context %s",
                                               sub.follower, _ctx_reason)
                                continue
                            _quote = get_live_quote(instrument_key, signal.index)
                            if not _quote.allowed:
                                logger.warning("copy live blocked %s: %s",
                                               sub.follower, _quote.reason)
                                continue
                            _req_key = f"COPY:{signal.id}:{sub.id}"
                            if not claim_idempotency(str(sub.follower.id), _req_key):
                                logger.warning("copy live blocked %s: duplicate request",
                                               sub.follower)
                                continue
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
                                try:
                                    sl_order_id = adapter.place_sl_sell(
                                        instrument_key, qty, sl_trigger, sl_limit
                                    )
                                except SubmissionUncertain as _sl_exc:
                                    # The stop may exist: recorded without one
                                    # and flagged — never re-sent blindly.
                                    sl_order_id = ""
                                    logger.critical(
                                        "Copy trade %s: SL outcome UNKNOWN (%s) — check the broker",
                                        sub.follower, _sl_exc,
                                    )
                    except SubmissionUncertain as e:
                        # The BUY may exist (and have filled) at the broker: a
                        # live record in state "unknown" for manual review —
                        # never a paper fallback that hides a real position.
                        logger.critical("Copy trade live BUY outcome UNKNOWN for %s: %s", sub.follower, e)
                        is_paper = False
                        copy_status = "unknown"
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
                    status=copy_status,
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


def _exit_execution_state_note(ct, state, note):
    """Persist an observable failure/partial/unknown exit state (live only)."""
    ct.exit_execution_state = state
    if note:
        ct.resolution_note = (ct.resolution_note or "")[:380] + f" | {note}"
    ct.save(update_fields=["exit_execution_state", "resolution_note"])


def _submit_live_copytrade_exit(ct) -> str:
    """Gate-stacked live SELL exit for one copied trade. Returns the order id.

    Run ONLY for live trades (``not ct.paper_trade``). Fail-closed sequence —
    any failure returns "" and leaves an observable ``exit_execution_state``
    on the row without marking it resolved or booking simulated P&L.

    1. Account authorization      — follower profile exists + connected to broker
    2. Execution guard            — pre_trade_gate (circuit breakers, WS/redis/chain freshness)
    3. live_readiness             — subscription / risk agreement / token / kill-switch
    4. Instrument mapping sanity  — validate_execution_context (index↔exchange)
    5. Genuine fresh quote        — get_live_quote (trusted provenance, ≤120s age;
                                    rejects synthetic / stale / missing / untrusted)
    6. Idempotency                — claim_idempotency per leg (filled-qty aware) so a
                                    duplicate submission (repeated celery run, duplicate
                                    signal resolve, retry, worker restart, duplicate
                                    broker event) can never place a second order
    7. Broker submission          — market SELL via the user's broker adapter
    """
    follower_profile = getattr(ct.subscription.follower, "autotrade_profile", None)
    if not follower_profile or not follower_profile.is_connected:
        _exit_execution_state_note(
            ct, "FAILED", "exit blocked: follower broker not connected"
        )
        return ""
    user = ct.subscription.follower

    from autotrade.services.broker_adapter import get_broker_adapter
    from autotrade.services.instrument_lookup import get_instrument_key
    from autotrade.services.quote_gate import (
        claim_idempotency, get_live_quote, validate_execution_context,
    )

    # 2. Execution guard (fail-closed). Blocks on stale/missing WS or chain,
    # open circuit breakers, synthetic option chain.
    try:
        from autotrade.services.execution_guard import pre_trade_gate
        _g_ok, _g_reason = pre_trade_gate(ct.index, paper_trade=False)
        if not _g_ok:
            _exit_execution_state_note(
                ct, "FAILED", f"exit blocked: execution guard: {_g_reason}"
            )
            return ""
    except Exception as _ge_exc:
        _exit_execution_state_note(
            ct, "FAILED", f"exit blocked (fail-closed execution guard): {_ge_exc}"
        )
        return ""

    # 3. live_readiness — subscription, risk agreement, broker token, kill switch.
    try:
        from autotrade.services.live_readiness import live_readiness, notify_not_ready
        _ready, _issues = live_readiness(user, follower_profile)
        if not _ready:
            notify_not_ready(user, _issues, context="copy trade exit")
            _exit_execution_state_note(
                ct, "FAILED", "exit blocked: live readiness: "
                + "; ".join(i["code"] for i in _issues)
            )
            return ""
    except Exception as _lr_exc:
        _exit_execution_state_note(
            ct, "FAILED", f"exit blocked (fail-closed live readiness): {_lr_exc}"
        )
        return ""

    # Instrument key for this copied trade's expiry series.
    instrument_key = get_instrument_key(
        ct.index, ct.strike, ct.direction, ct.created_at
    )
    if not instrument_key:
        _exit_execution_state_note(
            ct, "FAILED", "exit blocked: instrument key unavailable"
        )
        return ""

    # 4. Instrument mapping sanity (index ↔ exchange).
    try:
        _ctx_ok, _ctx_reason = validate_execution_context(
            instrument_key, ct.index, ct.strike, ct.direction
        )
        if not _ctx_ok:
            _exit_execution_state_note(
                ct, "FAILED", f"exit blocked: execution context: {_ctx_reason}"
            )
            return ""
    except Exception as _ctx_exc:
        _exit_execution_state_note(
            ct, "FAILED", f"exit blocked (fail-closed context): {_ctx_exc}"
        )
        return ""

    # 5. Genuine, trusted, fresh live quote. Rejects synthetic / stale /
    # missing / cross-provenance / wrong-index / invalid-LTP.
    try:
        _quote = get_live_quote(instrument_key, ct.index)
    except Exception as _q_exc:
        _exit_execution_state_note(
            ct, "FAILED", f"exit blocked (fail-closed quote): {_q_exc}"
        )
        return ""
    if not _quote.allowed:
        _exit_execution_state_note(ct, "FAILED", f"exit blocked: {_quote.reason}")
        return ""

    # Quantity from the CURRENT lot size config (authoritative, not a stale dict).
    try:
        from marketdata.models import get_index_config
        lot_size = get_index_config(ct.index)["lot_size"]
    except Exception:
        lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(ct.index, 65)
    qty = ct.lots * lot_size

    # 5b. The follower's broker stop is retired on confirmed evidence before
    # the SELL: a stop left working on a flat position sells it short. Not
    # proven cancelled → no SELL (the stop still protects the position); it
    # executed → no SELL (it is the exit), confirmed at the broker by hand.
    if ct.sl_order_id:
        from autotrade.services.live_protection import ops_for_adapter, retire_order

        try:
            _state, _why = retire_order(
                ops_for_adapter(get_broker_adapter(follower_profile), instrument_key), ct.sl_order_id
            )
        except Exception as _rt_exc:  # noqa: BLE001
            _state, _why = "UNKNOWN", f"cancel error: {_rt_exc}"
        if _state == "TRIGGERED":
            _exit_execution_state_note(
                ct, "UNKNOWN", f"exit SELL withheld: follower stop {ct.sl_order_id} executed ({_why}) — "
                "confirm the fill at the broker",
            )
            return ""
        if _state != "DEAD":
            _exit_execution_state_note(
                ct, "FAILED", f"exit SELL withheld: follower stop {ct.sl_order_id} not cancelled ({_why}) — "
                "no naked short",
            )
            return ""
        ct.sl_order_id = ""
        ct.save(update_fields=["sl_order_id"])

    # 6. Idempotency — one claim per (user, copied trade, filled-leg). The
    # filled-qty suffix means a PARTIAL fill updates the key so the REMAINDER
    # can be exited later, while a duplicate submission of the SAME leg (from a
    # re-run of this task, worker restart, or duplicate broker event) is blocked.
    _req_key = f"COPYEXIT:{ct.id}:filled{ct.exit_fill_qty_actual or 0}"
    if not claim_idempotency(str(user.id), _req_key):
        _exit_execution_state_note(
            ct, ct.exit_execution_state or "UNKNOWN",
            f"exit blocked: duplicate request (key {_req_key})",
        )
        return ""

    # 7. Broker submission.
    try:
        adapter = get_broker_adapter(follower_profile)
        exit_order_id = adapter.place_market_sell(instrument_key, qty)
    except SubmissionUncertain as _s_exc:
        # The SELL may exist (and fill) — not a failure; the idempotency claim
        # above blocks a second SELL for this leg until it is reconciled.
        _exit_execution_state_note(ct, "UNKNOWN", f"exit submission outcome unclear: {_s_exc}")
        return ""
    except Exception as _s_exc:
        # Submission ambiguous or failed — observable failure, never fabricated.
        _exit_execution_state_note(
            ct, "FAILED", f"exit submission error: {_s_exc}"
        )
        return ""

    if not exit_order_id:
        _exit_execution_state_note(
            ct, "UNKNOWN", "exit submission returned no order id (ambiguous)"
        )
        return ""

    ct.exit_order_id = exit_order_id
    # ACCEPTED != FILLED — the broker ACKed the order; fill is NOT confirmed yet.
    ct.exit_execution_state = "ACCEPTED"
    ct.save(update_fields=["exit_order_id", "exit_execution_state"])
    return exit_order_id


def _confirm_live_copytrade_exit(ct, qty):
    """Poll the broker for the exit order fill and record broker-confirmed facts.

    Only Upstox has a wired order-details endpoint today
    (autotrade.services.upstox_orders.UpstoxOrderService.get_order_status);
    for any other broker the exit stays ACCEPTED/UNKNOWN — fill facts are never
    fabricated and P&L is never booked from a simulated price.
    """
    follower_profile = getattr(ct.subscription.follower, "autotrade_profile", None)
    broker = (getattr(follower_profile, "broker", None) or "upstox").lower()
    if broker != "upstox" or not follower_profile.upstox_access_token:
        ct.exit_execution_state = "UNKNOWN"
        ct.resolution_note = (
            ct.resolution_note or ""
        ) + " | exit fill confirmation unavailable for broker (not fabricated)"
        ct.save(update_fields=["exit_execution_state", "resolution_note"])
        return "UNKNOWN"

    from autotrade.services.order_fill_verifier import verify_fill
    from autotrade.services.upstox_orders import UpstoxOrderService

    try:
        svc = UpstoxOrderService(follower_profile.upstox_access_token)
        result = verify_fill(svc, ct.exit_order_id, qty)
    except Exception as _v_exc:
        ct.exit_execution_state = "UNKNOWN"
        ct.resolution_note = (
            ct.resolution_note or ""
        ) + f" | exit fill verification error: {_v_exc} (not fabricated)"
        ct.save(update_fields=["exit_execution_state", "resolution_note"])
        return "UNKNOWN"

    if result.status == "FILLED":
        # Broker-confirmed full fill: actual qty + avg price are authoritative.
        ct.exit_fill_verified = True
        ct.exit_fill_price_actual = float(result.fill_price or 0)
        ct.exit_fill_qty_actual = int(result.filled_qty or qty)
        ct.exit_is_partial = False
        ct.exit_execution_state = "FILLED"
        ct.save(
            update_fields=[
                "exit_fill_verified",
                "exit_fill_price_actual",
                "exit_fill_qty_actual",
                "exit_is_partial",
                "exit_execution_state",
            ]
        )
        return "FILLED"

    if result.status == "PARTIAL":
        # Partial fill stays PARTIAL — actuals recorded, trade left open for the
        # remainder, P&L not booked (it is not a full close).
        ct.exit_fill_verified = True
        ct.exit_fill_price_actual = float(result.fill_price or 0)
        ct.exit_fill_qty_actual = int(result.filled_qty or 0)
        ct.exit_is_partial = True
        ct.exit_execution_state = "PARTIALLY_FILLED"
        ct.resolution_note = (
            ct.resolution_note or ""
        ) + f" | partial exit fill {ct.exit_fill_qty_actual}/{qty} @ ₹{ct.exit_fill_price_actual:.2f}"
        ct.save(
            update_fields=[
                "exit_fill_verified",
                "exit_fill_price_actual",
                "exit_fill_qty_actual",
                "exit_is_partial",
                "exit_execution_state",
                "resolution_note",
            ]
        )
        return "PARTIALLY_FILLED"

    if result.status == "REJECTED":
        _exit_execution_state_note(
            ct, "REJECTED", f"exit order rejected by broker: {result.reject_reason}"
        )
        return "REJECTED"

    # TIMEOUT / ERROR — submission unconfirmed. Unknown semantics; no fabrication.
    _exit_execution_state_note(
        ct, "UNKNOWN", f"exit fill unconfirmed: {result.status} — not fabricated"
    )
    return "UNKNOWN"


@shared_task(name="copytrade.resolve_copied_trades")
def resolve_copied_trades():
    """
    Run at 3:35 PM alongside accounts.resolve_signal_outcomes.
    Close open CopiedTrade rows based on their linked signal outcome.

    Safety: LIVE exits run the full fail-closed execution stack before any
    broker order; simulated signal prices are never recorded as broker fill
    facts; unconfirmed/failed live exits stay open with an observable state
    instead of being falsely marked resolved.
    """
    from copytrade.models import CopiedTrade
    from accounts.models import TradeSignal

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

            # ── LIVE trade: exit through the broker with the full safety stack ──
            if not ct.paper_trade:
                # Already exited (fully/partially) — only finish the row if the
                # broker confirmed a full fill in a previous run.
                if ct.exit_execution_state == "FILLED":
                    if not ct.exit_fill_price_actual or not ct.exit_fill_qty_actual:
                        _exit_execution_state_note(
                            ct, "UNKNOWN", "FILLED state but missing broker fill facts"
                        )
                        continue
                    actual_exit = ct.exit_fill_price_actual
                    actual_qty = ct.exit_fill_qty_actual
                    entry = ct.entry_price or 0
                    pnl_rs = round((actual_exit - entry) * actual_qty, 2)
                    pnl_pct = round((actual_exit - entry) / entry * 100, 2) if entry else None
                    ct.exit_price = actual_exit  # actual fill price is authoritative
                    ct.pnl = pnl_pct
                    ct.pnl_pct = pnl_pct
                    ct.status = outcome_map.get(signal.outcome, "expired")
                    ct.closed_at = timezone.now()
                    ct.resolution_note = (
                        ct.resolution_note or ""
                    ) + f" | broker-confirmed exit @ ₹{actual_exit:.2f} x {actual_qty} (P&L ₹{pnl_rs})"
                    ct.save(
                        update_fields=[
                            "exit_price", "pnl", "pnl_pct", "status", "closed_at",
                            "resolution_note",
                        ]
                    )
                    sub = ct.subscription
                    sub.realised_pnl = (sub.realised_pnl or 0) + (pnl_pct or 0)
                    sub.save(update_fields=["realised_pnl"])
                    # Phase 8: deterministic trade memory (fail-soft, idempotent)
                    try:
                        from .trade_memory_bridge import capture_copytrade

                        capture_copytrade(ct)
                    except Exception:
                        pass
                    resolved += 1
                    continue

                # Partially filled exit — not a complete close; leave open so the
                # remainder can be exited on a later run. No P&L booked.
                if ct.exit_execution_state == "PARTIALLY_FILLED":
                    ct.resolution_note = (
                        ct.resolution_note or ""
                    ) + " | partial exit remains open; remainder not exited this run"
                    ct.save(update_fields=["resolution_note"])
                    continue

                # Not yet exited, or in a failure/unknown state. Run the gated
                # exit; if it reaches ACCEPTED, confirm the fill. Any failure
                # leaves an observable state and the row open (never falsely
                # resolved, never simulated P&L).
                if not ct.order_id and not ct.lots:
                    _exit_execution_state_note(
                        ct, "FAILED", "live copied trade has no entry order — cannot exit"
                    )
                    continue

                exit_order_id = _submit_live_copytrade_exit(ct)
                if not exit_order_id:
                    # Observable failure state already written by the helper.
                    # Do NOT mark resolved and do NOT book simulated P&L.
                    continue

                try:
                    from marketdata.models import get_index_config
                    lot_size = get_index_config(ct.index)["lot_size"]
                except Exception:
                    lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(ct.index, 65)
                qty = ct.lots * lot_size

                fill_state = _confirm_live_copytrade_exit(ct, qty)
                if fill_state == "FILLED":
                    # P&L booked from broker-confirmed fill facts only.
                    actual_exit = ct.exit_fill_price_actual
                    actual_qty = ct.exit_fill_qty_actual
                    entry = ct.entry_price or 0
                    pnl_rs = round((actual_exit - entry) * actual_qty, 2)
                    pnl_pct = round((actual_exit - entry) / entry * 100, 2) if entry else None
                    ct.exit_price = actual_exit
                    ct.pnl = pnl_pct
                    ct.pnl_pct = pnl_pct
                    ct.status = outcome_map.get(signal.outcome, "expired")
                    ct.closed_at = timezone.now()
                    ct.resolution_note = (
                        ct.resolution_note or ""
                    ) + f" | broker-confirmed exit @ ₹{actual_exit:.2f} x {actual_qty} (P&L ₹{pnl_rs})"
                    ct.save(
                        update_fields=[
                            "exit_price", "pnl", "pnl_pct", "status", "closed_at",
                            "resolution_note",
                        ]
                    )
                    sub = ct.subscription
                    sub.realised_pnl = (sub.realised_pnl or 0) + (pnl_pct or 0)
                    sub.save(update_fields=["realised_pnl"])
                    # Phase 8: deterministic trade memory (fail-soft, idempotent)
                    try:
                        from .trade_memory_bridge import capture_copytrade

                        capture_copytrade(ct)
                    except Exception:
                        pass
                    resolved += 1
                # PARTIALLY_FILLED / REJECTED / UNKNOWN: row stays open, no P&L.
                continue

            # ── PAPER trade: existing simulated resolution (no broker involved) ──
            exit_price = exit_map.get(signal.outcome, ct.entry_price)
            pnl_pct = ((exit_price - ct.entry_price) / max(ct.entry_price, 1)) * 100

            ct.exit_price = exit_price
            ct.pnl = pnl_pct
            ct.pnl_pct = pnl_pct
            ct.status = outcome_map.get(signal.outcome, "expired")
            ct.closed_at = timezone.now()
            ct.exit_execution_state = "FILLED"  # paper fill at simulated price
            ct.exit_fill_verified = False         # NOT a broker-confirmed fill
            ct.resolution_note = (ct.resolution_note or "") + " | paper simulated exit (no broker)"
            ct.save(
                update_fields=[
                    "exit_price", "pnl", "pnl_pct", "status", "closed_at",
                    "exit_execution_state", "exit_fill_verified", "resolution_note",
                ]
            )

            # Update subscription P&L
            sub = ct.subscription
            sub.realised_pnl = (sub.realised_pnl or 0) + pnl_pct
            sub.save(update_fields=["realised_pnl"])
            # Phase 8: deterministic trade memory (fail-soft, idempotent)
            try:
                from .trade_memory_bridge import capture_copytrade

                capture_copytrade(ct)
            except Exception:
                pass
            resolved += 1
        except Exception as e:
            logger.error("resolve_copied_trades ct=%s error: %s", ct.id, e)

    logger.info("resolve_copied_trades: resolved=%s", resolved)
    return {"resolved": resolved}
