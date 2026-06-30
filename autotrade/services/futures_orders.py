"""
Futures-specific order service — wraps the Upstox order API for index futures.
Handles NRML (overnight) futures orders with bracket/SL logic.
"""

import logging
from datetime import date
from typing import Optional

from autotrade.futures_config import FUTURES_META, get_futures_config, compute_required_margin  # noqa: F401

logger = logging.getLogger(__name__)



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


def get_futures_ltp(instrument: str, instrument_key: str = "") -> float:
    """
    Get real futures LTP from Upstox market-quote API.

    Tries in order:
    1. Upstox /v2/market-quote/quotes using the instrument_key
    2. Redis cache key "fut_ltp:{instrument}"
    3. Spot price from option chain cache (last resort — futures basis ignored)

    Args:
        instrument: e.g. "NIFTY_FUT"
        instrument_key: Upstox instrument key, e.g. "NSE_FO|12345" (optional)
    """
    from django.core.cache import cache

    cache_key = f"fut_ltp:{instrument}"

    # 1. Try Upstox live quote
    if not instrument_key:
        instrument_key = get_futures_instrument_key(instrument) or ""

    if instrument_key:
        try:
            access_token = cache.get("upstox_access_token")
            if access_token:
                import requests
                url = "https://api.upstox.com/v2/market-quote/quotes"
                headers = {
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                }
                resp = requests.get(
                    url,
                    params={"instrument_key": instrument_key},
                    headers=headers,
                    timeout=3,
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", {})
                    key = list(data.keys())[0] if data else None
                    if key:
                        ltp = float(data[key].get("last_price") or 0)
                        if ltp > 0:
                            cache.set(cache_key, ltp, 60)  # cache 60s
                            return ltp
        except Exception as exc:
            logger.debug("Upstox futures LTP fetch failed for %s: %s", instrument, exc)

    # 2. Redis cache fallback
    cached_ltp = cache.get(cache_key)
    if cached_ltp:
        return float(cached_ltp)

    # 3. Spot as last resort (note: futures price includes basis/roll premium)
    try:
        from optionchain.data_cache import get as _dc_get
        index = instrument.replace("_FUT", "")
        data = _dc_get(index)
        return float(data.get("spot", 0)) if data else 0.0
    except Exception:
        return 0.0
