"""
Futures-specific order service — wraps the Upstox order API for index futures.
Handles NRML (overnight) futures orders with bracket/SL logic.
"""

import logging
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

FUTURES_META = {
    "NIFTY_FUT": {
        "lot_size": 65,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "NSE_FO",
    },
    "BANKNIFTY_FUT": {
        "lot_size": 15,
        "tick_size": 0.05,
        "margin_pct": 0.12,
        "exchange": "NSE_FO",
    },
    "SENSEX_FUT": {
        "lot_size": 10,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "BSE_FO",
    },
    "FINNIFTY_FUT": {
        "lot_size": 25,
        "tick_size": 0.05,
        "margin_pct": 0.11,
        "exchange": "NSE_FO",
    },
    "MIDCPNIFTY_FUT": {
        "lot_size": 75,
        "tick_size": 0.05,
        "margin_pct": 0.12,
        "exchange": "NSE_FO",
    },
}


def get_futures_instrument_key(instrument: str, expiry: str = "near") -> Optional[str]:
    """Look up the Upstox instrument key for a futures contract."""
    from autotrade.models import UpstoxInstrumentCache

    base = instrument.replace("_FUT", "")
    today = date.today()
    qs = UpstoxInstrumentCache.objects.filter(
        name=base, instrument_type="FUT", expiry__gte=today
    ).order_by("expiry")
    if expiry == "near":
        rec = qs.first()
    else:
        recs = list(qs[:2])
        rec = recs[1] if len(recs) > 1 else None
    return rec.instrument_key if rec else None


def place_futures_market_order(
    access_token: str, instrument: str, direction: str, lots: int, paper: bool = True
) -> dict:
    """
    Place a market order for a futures contract.
    direction: "BUY" or "SELL"
    """
    meta = FUTURES_META.get(instrument, {})
    lot_size = meta.get("lot_size", 65)
    qty = lots * lot_size
    instrument_key = get_futures_instrument_key(instrument)

    if paper:
        from optionchain.data_cache import get as _dc_get

        index = instrument.replace("_FUT", "")
        cached = _dc_get(index)
        price = float(cached.get("spot", 0)) if cached else 0
        return {
            "status": "success",
            "order_id": f"PAPER_FUT_{instrument}_{direction}",
            "price": price,
            "qty": qty,
            "paper": True,
        }

    if not instrument_key:
        return {"status": "error", "message": f"No instrument key for {instrument}"}

    try:
        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(access_token)
        resp = svc._post(
            "/order/place",
            {
                "quantity": qty,
                "product": "NRML",
                "validity": "DAY",
                "price": 0,
                "instrument_token": instrument_key,
                "order_type": "MARKET",
                "transaction_type": direction,
                "tag": "TA_FUT",
                "is_amo": False,
            },
        )
        return resp
    except Exception as e:
        logger.error(f"Futures order error: {e}")
        return {"status": "error", "message": str(e)}


def place_futures_sl_order(
    access_token: str,
    instrument: str,
    direction: str,
    lots: int,
    sl_price: float,
    paper: bool = True,
) -> dict:
    """Place a stop-loss sell/buy order for futures (opposite direction to close)."""
    meta = FUTURES_META.get(instrument, {})
    lot_size = meta.get("lot_size", 65)
    qty = lots * lot_size
    instrument_key = get_futures_instrument_key(instrument)
    close_side = "SELL" if direction == "BUY" else "BUY"

    if paper:
        return {
            "status": "success",
            "order_id": f"PAPER_FUT_SL_{instrument}",
            "paper": True,
        }

    if not instrument_key:
        return {"status": "error", "message": f"No instrument key for {instrument}"}

    try:
        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(access_token)
        resp = svc._post(
            "/order/place",
            {
                "quantity": qty,
                "product": "NRML",
                "validity": "DAY",
                "price": round(sl_price * 0.99, 2),
                "trigger_price": round(sl_price, 2),
                "instrument_token": instrument_key,
                "order_type": "SL",
                "transaction_type": close_side,
                "tag": "TA_FUT_SL",
                "is_amo": False,
            },
        )
        return resp
    except Exception as e:
        logger.error(f"Futures SL order error: {e}")
        return {"status": "error", "message": str(e)}


def get_futures_ltp(instrument: str) -> float:
    """Get current LTP for a futures contract from data_cache (spot as proxy)."""
    try:
        from optionchain.data_cache import get as _dc_get

        index = instrument.replace("_FUT", "")
        cached = _dc_get(index)
        return float(cached.get("spot", 0)) if cached else 0.0
    except Exception:
        return 0.0


def compute_required_margin(instrument: str, lots: int, price: float) -> float:
    """Estimate SPAN margin required for a futures position."""
    meta = FUTURES_META.get(instrument, {})
    lot_size = meta.get("lot_size", 65)
    margin_pct = meta.get("margin_pct", 0.12)
    return round(price * lots * lot_size * margin_pct * 1.15, 2)
