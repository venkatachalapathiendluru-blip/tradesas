"""Download and cache Upstox F&O instrument keys, look up by index/strike/type."""

import gzip
import io
import json
import logging
from datetime import date, timedelta

import requests

logger = logging.getLogger(__name__)

LOT_SIZES = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
    "SENSEX": 20,
    "MIDCPNIFTY": 75,
    "FINNIFTY": 25,
}

TRACKED_NAMES = set(LOT_SIZES.keys())

# Upstox option-chain API instrument_key for each index
INDEX_INSTRUMENT_KEY = {
    "NIFTY":    "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX":   "BSE_INDEX|SENSEX",
    "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
    "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
}


def _upcoming_expiries(index: str, n: int = 3) -> list:
    """Return the next n expiry dates for the given index (heuristic using weekday rules)."""
    today = date.today()
    expiries = []
    d = today
    # NIFTY: weekly Tuesday. BANKNIFTY: monthly last Tuesday. SENSEX: weekly Thursday.
    target_weekday = {"NIFTY": 1, "BANKNIFTY": 1, "SENSEX": 3}.get(index.upper(), 1)
    while len(expiries) < n:
        if d.weekday() == target_weekday and d >= today:
            expiries.append(d)
        d += timedelta(days=1)
        if d > today + timedelta(days=90):
            break
    return expiries


def refresh_instruments() -> int:
    """
    Populate UpstoxInstrumentCache using the Upstox option-chain API.
    Falls back to zero-fill if the token is unavailable.
    Returns number of instruments cached.
    """
    from django.core.cache import cache
    from autotrade.models import UpstoxInstrumentCache

    token = cache.get("upstox_access_token")
    if not token:
        logger.warning("refresh_instruments: no Upstox token — cache not populated")
        return 0

    today = date.today()
    records = []

    for idx_name, inst_key in INDEX_INSTRUMENT_KEY.items():
        lot = LOT_SIZES.get(idx_name, 65)
        for expiry_date in _upcoming_expiries(idx_name, n=3):
            try:
                resp = requests.get(
                    "https://api.upstox.com/v2/option/chain",
                    params={
                        "instrument_key": inst_key,
                        "expiry_date": str(expiry_date),
                    },
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    timeout=15,
                )
                resp.raise_for_status()
                strikes = resp.json().get("data") or []
            except Exception as exc:
                logger.warning("Instrument chain fetch failed %s %s: %s", idx_name, expiry_date, exc)
                continue

            for row in strikes:
                strike_price = float(row.get("strike_price") or 0)
                for side, itype in (("call_options", "CE"), ("put_options", "PE")):
                    opt = row.get(side) or {}
                    ikey = opt.get("instrument_key")
                    if not ikey:
                        continue
                    records.append(UpstoxInstrumentCache(
                        instrument_key=ikey,
                        exchange=ikey.split("|")[0] if "|" in ikey else "NSE_FO",
                        name=idx_name,
                        tradingsymbol=opt.get("market_data", {}).get("tradingsymbol", ""),
                        expiry=expiry_date,
                        strike=strike_price,
                        lot_size=lot,
                        instrument_type=itype,
                    ))

    if records:
        UpstoxInstrumentCache.objects.all().delete()
        UpstoxInstrumentCache.objects.bulk_create(records, ignore_conflicts=True)
        logger.info("Instrument cache refreshed via API: %d records", len(records))
    else:
        logger.warning("refresh_instruments: 0 records — option chain returned no data")

    return len(records)


def get_instrument_key(index: str, strike: int | float, option_type: str):
    """
    Return (instrument_key, lot_size) for the nearest weekly/monthly expiry.
    Falls back to (None, default_lot_size) if not cached.
    """
    from autotrade.models import UpstoxInstrumentCache

    today = date.today()
    inst = (
        UpstoxInstrumentCache.objects.filter(
            name=index.upper(),
            strike=float(strike),
            instrument_type=option_type.upper(),
            expiry__gte=today,
        )
        .order_by("expiry")
        .first()
    )

    if inst:
        return inst.instrument_key, inst.lot_size

    return None, LOT_SIZES.get(index.upper(), 65)


def get_lot_size(index: str) -> int:
    return LOT_SIZES.get(index.upper(), 65)
