"""
Publishes live position/P&L updates to users via Django Channels WebSocket.
Called by the Upstox WebSocket tick handler whenever option LTP changes.
Also exposed as a management command for ad-hoc broadcast.
"""
import logging
import pytz
from decimal import Decimal
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib.auth.models import User
from django.core.cache import cache

from .models import AutoTrade
from .tasks import _ltp_from_cache

logger = logging.getLogger(__name__)
_IST = pytz.timezone("Asia/Kolkata")

# In-memory cache of last published P&L per trade to avoid redundant pushes
_last_published: dict[int, dict] = {}


def _build_position_data(trade: AutoTrade):
    """Build a position dict matching the api_live_positions format."""
    quote = None
    try:
        from .services.instrument_lookup import get_instrument_key
        from .services.quote_gate import get_live_quote
        instrument_key = trade.instrument_token
        if not instrument_key:
            instrument_key, _ = get_instrument_key(trade.index, trade.strike, trade.option_type)
        quote = get_live_quote(instrument_key, trade.index) if instrument_key else None
    except Exception:
        quote = None
    ltp = quote.ltp if quote and quote.allowed else None
    entry = float(trade.entry_price)
    quantity = trade.quantity
    if not trade.paper_trade:
        # An accepted order is not a filled position. Mark only confirmed units
        # at the broker's average fill, preserving the requested order quantity.
        quantity = trade.fill_qty_actual
        actual_price = trade.fill_price_actual
        entry = float(actual_price) if actual_price is not None else entry
        fill_known = quantity is not None and quantity > 0 and actual_price is not None
    else:
        fill_known = True
    sl = float(trade.sl_price)
    tgt = float(trade.target_price)
    tgt2 = float(getattr(trade, "target2_price", None) or tgt * 1.25)
    is_stale = not ltp  # no genuine quote → stale, never fabricated as entry/0

    if ltp and fill_known:
        ltp = float(ltp)
        pnl_pts = round(ltp - entry, 2)
        pnl_rs = round(pnl_pts * quantity, 2)
        pnl_pct = round(pnl_pts / entry * 100, 2) if entry else 0
        t1_dist = tgt - entry
        progress = int(min(100, max(-100, (ltp - entry) / t1_dist * 100))) if t1_dist else 0
        sl_dist_pct = round((ltp - sl) / sl * 100, 1) if sl else 0
        t1_dist_pct = round((tgt - ltp) / ltp * 100, 1) if ltp else 0
    else:
        # Unknown quote data must remain unknown; zero would look like a real
        # mark and can contaminate portfolio summaries.
        pnl_pts = pnl_rs = pnl_pct = progress = sl_dist_pct = t1_dist_pct = None

    return {
        "id": trade.id,
        "index": trade.index,
        "strike": trade.strike,
        "option_type": trade.option_type,
        "lots": trade.lots,
        "quantity": quantity if quantity is not None else 0,
        "requested_quantity": trade.quantity,
        "execution_state": trade.execution_state,
        "fill_qty_actual": trade.fill_qty_actual,
        "fill_price_actual": float(trade.fill_price_actual) if trade.fill_price_actual is not None else None,
        "entry_price": entry,
        "ltp": round(ltp, 2) if ltp is not None else None,
        "is_stale": is_stale,
        "quote_source": quote.source if quote and quote.allowed else "",
        "quote_timestamp": quote.received_at if quote and quote.allowed else None,
        "quote_age": round(quote.age_s, 3) if quote and quote.allowed and quote.age_s is not None else None,
        "quote_status": "LIVE" if quote and quote.allowed else "UNAVAILABLE",
        "sl_price": sl,
        "target_price": tgt,
        "target2_price": round(tgt2, 2),
        "pnl_pts": pnl_pts,
        "pnl_rs": pnl_rs,
        "pnl_pct": pnl_pct,
        "paper_trade": trade.paper_trade,
        "status": trade.status,
        "created_at": trade.created_at.astimezone(_IST).strftime("%H:%M IST") if trade.created_at else "",
        "is_profit": pnl_rs is not None and pnl_rs >= 0,
        "progress_pct": progress,
        "sl_distance_pct": sl_dist_pct,
        "t1_distance_pct": t1_dist_pct,
    }


def publish_positions_for_user(user_id: int):
    """Push current positions for a single user via their WS group."""
    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer

    trades = AutoTrade.objects.filter(user_id=user_id, status="OPEN").select_related("user")
    positions = [_build_position_data(t) for t in trades]
    known_pnl = all(p["pnl_rs"] is not None for p in positions)
    total_pnl = round(sum(p["pnl_rs"] for p in positions), 2) if known_pnl else None
    total_invested = round(sum(p["entry_price"] * p["quantity"] for p in positions), 2)

    payload = {
        "positions": positions,
        "summary": {
            "open_count": len(positions),
            "total_pnl_rs": total_pnl,
            "total_invested": total_invested,
            "total_pnl_pct": (
                round(total_pnl / total_invested * 100, 2)
                if total_pnl is not None and total_invested
                else None
            ),
            "timestamp": __import__("datetime").datetime.now(_IST).strftime("%H:%M:%S IST"),
        },
    }

    # Only push if data changed (avoid redundant WS traffic)
    _key = f"pos_{user_id}"
    _prev = cache.get(_key)
    if _prev == payload:
        return False
    cache.set(_key, payload, timeout=300)

    try:
        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
            f"positions_{user_id}",
            {"type": "position_update", "data": payload},
        )
        logger.debug("Positions pushed to user %s (%d trades)", user_id, len(positions))
        return True
    except Exception as e:
        logger.warning("Failed to push positions for user %s: %s", user_id, e)
        return False


def publish_all_positions():
    """Push positions for ALL users with open trades. Called periodically."""
    user_ids = (
        AutoTrade.objects.filter(status="OPEN")
        .values_list("user_id", flat=True)
        .distinct()
    )
    count = 0
    for uid in user_ids:
        if publish_positions_for_user(uid):
            count += 1
    if count:
        logger.info("Published positions for %d users", count)
    return count
