"""
autotrade/services/futures_copy.py

Futures Copy Trading — replicates a FuturesPosition to all active
StrategySubscription followers when a creator opens a new position.

Called by futures_executor.execute_futures_signal() after the leader's
position is created. Each subscriber gets a proportional position
scaled by their risk_multiplier and capped by max_capital.

Flow:
    execute_futures_signal() → FuturesPosition.create() → copy_to_subscribers()
      → for each active StrategySubscription:
          → scale lots (risk_multiplier, max_capital cap)
          → execute_futures_signal() for subscriber (paper or live)
          → create CopiedFuturesPosition linking leader pos + follower pos
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional

from django.utils import timezone

logger = logging.getLogger(__name__)


def copy_to_subscribers(leader_position, deployment_id: Optional[int] = None) -> int:
    """
    Find all active StrategySubscription followers for the listing linked to
    `deployment_id` and open a proportional FuturesPosition for each.

    Args:
        leader_position: the FuturesPosition just opened by the creator
        deployment_id: StrategyDeployment.id — used to look up the StrategyListing

    Returns:
        Number of positions successfully copied
    """
    if deployment_id is None:
        return 0

    try:
        from autotrade.models import StrategyDeployment, StrategyListing, StrategySubscription

        # Find the listing for this deployment
        listing = StrategyListing.objects.filter(
            deployment_id=deployment_id,
            status="active",
            is_approved=True,
        ).first()

        if not listing:
            return 0

        active_subs = list(
            StrategySubscription.objects.filter(
                listing=listing,
                status="active",
            ).select_related("subscriber", "subscriber__autotrade_profile")
        )

        if not active_subs:
            return 0

        logger.info(
            "[COPY] Leader pos=%d listing=%d instrument=%s → %d subscribers",
            leader_position.id, listing.id, leader_position.instrument, len(active_subs),
        )

        copied = 0
        for sub in active_subs:
            try:
                if _execute_copy_for_subscriber(leader_position, sub):
                    copied += 1
            except Exception as exc:
                logger.error("[COPY] Subscriber %d copy failed: %s", sub.subscriber_id, exc)

        return copied

    except Exception as exc:
        logger.error("[COPY] copy_to_subscribers failed: %s", exc)
        return 0


def _execute_copy_for_subscriber(leader_pos, sub) -> bool:
    """
    Open a proportional FuturesPosition for a single subscriber.
    Returns True on success.
    """
    from marketdata.holidays import closed_day_reason

    if closed_day_reason():
        return False

    from autotrade.models import AutoTradeProfile, FuturesPosition
    from autotrade.futures_config import get_futures_config

    subscriber = sub.subscriber

    # Get or skip if no AutoTradeProfile
    try:
        profile = subscriber.autotrade_profile
    except AutoTradeProfile.DoesNotExist:
        logger.debug("[COPY] Subscriber %s has no AutoTradeProfile", subscriber.username)
        return False

    # Subscription expiry check
    if sub.expires_at and sub.expires_at < timezone.now():
        sub.status = "expired"
        sub.save(update_fields=["status"])
        return False

    cfg = get_futures_config(leader_pos.instrument)
    lot_size = cfg["lot_size"]
    entry_price = float(leader_pos.entry_price)

    # Scale lots: leader_lots × risk_multiplier, capped by max_capital
    base_lots = leader_pos.lots
    scaled_lots = max(1, round(base_lots * sub.risk_multiplier))
    if sub.max_capital and entry_price > 0:
        capital_lots = int(float(sub.max_capital) / (entry_price * lot_size))
        scaled_lots = min(scaled_lots, max(1, capital_lots))

    paper = sub.paper_mode or profile.futures_paper_mode

    # Dedup: don't copy if subscriber already has this instrument open today
    from django.utils import timezone as tz
    today = tz.now().date()
    already = FuturesPosition.objects.filter(
        user=subscriber,
        instrument=leader_pos.instrument,
        opened_at__date=today,
        status="OPEN",
    ).exists()
    if already:
        logger.debug(
            "[COPY] Subscriber %s already has open %s position today — skipping",
            subscriber.username, leader_pos.instrument,
        )
        return False

    # Create follower position (paper copies use leader's entry price directly)
    follower_pos = FuturesPosition.objects.create(
        user=subscriber,
        strategy_name=f"COPY:{leader_pos.id}:{leader_pos.strategy_name[:60]}",
        instrument=leader_pos.instrument,
        instrument_key=leader_pos.instrument_key,
        expiry=leader_pos.expiry,
        direction=leader_pos.direction,
        lots=scaled_lots,
        lot_size=lot_size,
        quantity=scaled_lots * lot_size,
        entry_price=leader_pos.entry_price,
        sl_price=leader_pos.sl_price,
        target_price=leader_pos.target_price,
        buy_order_id="COPY_PAPER" if paper else "",
        status="OPEN",
        paper_trade=paper,
        notes=f"Copied from leader pos {leader_pos.id} | listing {sub.listing_id} | mult={sub.risk_multiplier}",
    )

    # Audit trail — copy position opened
    try:
        from autotrade.services.futures_audit import write_audit_event
        write_audit_event(
            "COPY_OPENED", position=follower_pos,
            detail={"leader_pos_id": leader_pos.id, "listing_id": sub.listing_id,
                    "risk_multiplier": sub.risk_multiplier},
        )
    except Exception:
        pass

    # Update subscription counter
    sub.total_trades_copied = (sub.total_trades_copied or 0) + 1
    sub.save(update_fields=["total_trades_copied", "updated_at"])

    logger.info(
        "[COPY] Subscriber %s → pos=%d %s %s lots=%d entry=%.2f paper=%s",
        subscriber.username, follower_pos.id, leader_pos.direction,
        leader_pos.instrument, scaled_lots, entry_price, paper,
    )
    return True


def sync_copy_close(leader_position) -> int:
    """
    When a leader's FuturesPosition is closed, close all copied follower positions.
    Called by close_futures_position() after a position is resolved.

    Returns number of follower positions closed.
    """
    try:
        from autotrade.models import FuturesPosition
        from autotrade.services.futures_executor import close_futures_position

        # Find all copy positions referencing this leader pos
        copies = FuturesPosition.objects.filter(
            strategy_name__startswith=f"COPY:{leader_position.id}:",
            status="OPEN",
        )
        count = 0
        exit_price = float(leader_position.exit_price or 0)
        for copy_pos in copies:
            close_futures_position(copy_pos, exit_reason="COPY_SYNC", exit_price=exit_price)
            count += 1

        if count:
            logger.info("[COPY] Synced close of %d follower positions for leader pos=%d", count, leader_position.id)
        return count

    except Exception as exc:
        logger.error("[COPY] sync_copy_close failed for pos=%d: %s", leader_position.id, exc)
        return 0
