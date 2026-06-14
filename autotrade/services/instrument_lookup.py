"""Download and cache Upstox F&O instrument keys, look up by index/strike/type."""
import gzip
import io
import json
import logging
from datetime import date, timedelta

import requests

logger = logging.getLogger(__name__)

LOT_SIZES = {
    "NIFTY":       65,
    "BANKNIFTY":   15,
    "SENSEX":      10,
    "MIDCPNIFTY":  75,
    "FINNIFTY":    25,
}

INSTRUMENT_URLS = {
    "NSE": "https://assets.upstox.com/market-assets/instruments/v1/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-assets/instruments/v1/BSE.json.gz",
}

TRACKED_NAMES = set(LOT_SIZES.keys())


def refresh_instruments() -> int:
    """
    Download NSE + BSE F&O instrument master from Upstox and store in DB.
    Returns number of instruments cached.
    """
    from autotrade.models import UpstoxInstrumentCache

    today = date.today()
    cutoff = today + timedelta(days=21)   # next 3 weeks
    records = []

    for exchange, url in INSTRUMENT_URLS.items():
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            with gzip.open(io.BytesIO(resp.content)) as f:
                instruments = json.load(f)
        except Exception as e:
            logger.error("Instrument download failed (%s): %s", exchange, e)
            continue

        for inst in instruments:
            itype = inst.get("instrument_type", "")
            if itype not in ("CE", "PE"):
                continue
            name = inst.get("underlying_symbol") or inst.get("name", "")
            if name not in TRACKED_NAMES:
                continue
            expiry_str = (inst.get("expiry") or "")[:10]
            try:
                expiry = date.fromisoformat(expiry_str)
            except ValueError:
                continue
            if expiry < today or expiry > cutoff:
                continue

            records.append(UpstoxInstrumentCache(
                instrument_key  = inst["instrument_key"],
                exchange        = inst.get("exchange", exchange + "_FO"),
                name            = name,
                tradingsymbol   = inst.get("tradingsymbol", ""),
                expiry          = expiry,
                strike          = float(inst.get("strike_price", 0)),
                lot_size        = int(inst.get("lot_size") or LOT_SIZES.get(name, 65)),
                instrument_type = itype,
            ))

    if records:
        UpstoxInstrumentCache.objects.all().delete()
        UpstoxInstrumentCache.objects.bulk_create(records, ignore_conflicts=True)
        logger.info("Instrument cache refreshed: %d records", len(records))

    return len(records)


def get_instrument_key(index: str, strike: int | float, option_type: str):
    """
    Return (instrument_key, lot_size) for the nearest weekly/monthly expiry.
    Falls back to (None, default_lot_size) if not cached.
    """
    from autotrade.models import UpstoxInstrumentCache

    today = date.today()
    inst = (UpstoxInstrumentCache.objects
            .filter(
                name=index.upper(),
                strike=float(strike),
                instrument_type=option_type.upper(),
                expiry__gte=today,
            )
            .order_by("expiry")
            .first())

    if inst:
        return inst.instrument_key, inst.lot_size

    return None, LOT_SIZES.get(index.upper(), 65)


def get_lot_size(index: str) -> int:
    return LOT_SIZES.get(index.upper(), 65)
