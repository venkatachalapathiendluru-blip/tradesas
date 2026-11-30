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


# Public Upstox instrument-master files (no auth required) — used to resolve
# real FUT contract keys. The option-chain API above only ever returns
# CE/PE strikes, so UpstoxInstrumentCache never had a single FUT row and
# every futures deployment (candles + order placement) silently starved.
_FUTURES_MASTER_URLS = {
    "NSE_FO": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE_FO": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}


def _download_futures_records() -> list:
    """
    Fetch the near-month FUT instrument key for every index + stock future
    declared in autotrade.futures_config. Returns UpstoxInstrumentCache
    instances (unsaved) — one per underlying symbol.
    """

    from autotrade.models import UpstoxInstrumentCache
    from autotrade.futures_config import FUTURES_CONFIG, STOCK_FUTURES_CONFIG

    # symbol → exchange segment it trades on
    wanted: dict[str, str] = {}
    for cfg in FUTURES_CONFIG.values():
        wanted[cfg["index"]] = cfg["exchange"]
    for cfg in STOCK_FUTURES_CONFIG.values():
        wanted[cfg["sym"]] = "NSE_FO"

    by_exchange: dict[str, set] = {}
    for sym, exch in wanted.items():
        by_exchange.setdefault(exch, set()).add(sym)

    records = []
    for exch, url in _FUTURES_MASTER_URLS.items():
        symbols = by_exchange.get(exch)
        if not symbols:
            continue
        try:
            resp = requests.get(url, timeout=45)
            resp.raise_for_status()
            data = json.loads(gzip.decompress(resp.content))
        except Exception as exc:
            logger.warning("Futures instrument master download failed (%s): %s", exch, exc)
            continue

        nearest: dict = {}
        for row in data:
            if row.get("instrument_type") != "FUT":
                continue
            sym = row.get("underlying_symbol") or row.get("asset_symbol")
            expiry_ms = row.get("expiry")
            if sym not in symbols or not expiry_ms:
                continue
            cur = nearest.get(sym)
            if cur is None or expiry_ms < cur["expiry"]:
                nearest[sym] = {"expiry": expiry_ms, "row": row}

        for sym, entry in nearest.items():
            row = entry["row"]
            records.append(UpstoxInstrumentCache(
                instrument_key=row["instrument_key"],
                exchange=row.get("segment") or exch,
                name=sym,
                tradingsymbol=row.get("trading_symbol", ""),
                expiry=date.fromtimestamp(entry["expiry"] / 1000),
                strike=0,
                lot_size=int(row.get("lot_size") or 1),
                instrument_type="FUT",
            ))

    return records


def refresh_instruments() -> int:
    """
    Populate UpstoxInstrumentCache using the Upstox option-chain API (needs
    the platform token) plus the public instrument-master files for futures
    (no auth needed — refreshed even if today's token isn't set yet).
    Returns number of instruments cached.
    """
    from django.core.cache import cache
    from autotrade.models import UpstoxInstrumentCache

    today = date.today()
    records = []

    try:
        records.extend(_download_futures_records())
    except Exception as exc:
        logger.warning("refresh_instruments: futures download failed: %s", exc)

    token = cache.get("upstox_access_token")
    if not token:
        logger.warning("refresh_instruments: no Upstox token — option chain not refreshed")
        # Never destroy cached option rows on a token-less morning: contract
        # identity is what lets execute_auto_trade trade a signal and
        # resolve_signal_outcomes score it. Refresh only the FUT rows (public
        # master, no auth) and keep the existing CE/PE cache so identity
        # survives until the token is re-authenticated.
        UpstoxInstrumentCache.objects.filter(instrument_type="FUT").delete()
        if records:
            UpstoxInstrumentCache.objects.bulk_create(records, ignore_conflicts=True)
        return UpstoxInstrumentCache.objects.count()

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


def resolve_contract_identity(
    index: str,
    strike: int | float,
    option_type: str,
    expiry=None,
    source: str = "",
):
    """
    Durable contract-identity fallback: (expiry, instrument_key, segment, lot_size).

    A signal's identity normally comes from the live option-chain cache. When
    that cache is stale or empty — feed outage, DNS failure, Upstox token not
    yet re-authenticated — the signal is saved with expiry/instrument_key
    missing, after which it can never be executed (execute_auto_trade
    fail-closes on unknown contracts) nor resolved to a win/loss. This reads
    the daily-refreshed UpstoxInstrumentCache instead, which is local DB state
    and therefore unaffected by a transient network outage.

    ``expiry`` pins the exact contract when the caller already knows it;
    otherwise the shared expiry calendar supplies it — the same value the
    pricing engines use, so identity matches what the signal was priced
    against rather than a re-resolved nearest-expiry guess.

    ``source`` is the chain's data provenance. A ``synthetic`` chain prices
    premiums with Black-Scholes because no genuine quote was available; those
    premiums do not correspond to a real tradable contract, so attaching a
    real instrument key would let a fabricated price reach a live order. Such
    signals stay fail-closed.

    Returns (None, "", "", None) when nothing matches, so callers stay fail
    closed instead of trading a contract they cannot identify.
    """
    from autotrade.models import UpstoxInstrumentCache
    from marketdata.models import get_index_config

    if (source or "").strip().lower() == "synthetic":
        return None, "", "", None

    idx = (index or "").upper()
    if not idx:
        return None, "", "", None
    if expiry is None:
        try:
            from optionchain.services import _next_expiry

            expiry = _next_expiry(idx)
        except Exception:
            expiry = None
    if not expiry:
        return None, "", "", None

    try:
        inst = UpstoxInstrumentCache.objects.filter(
            name=idx,
            strike=float(strike),
            instrument_type=(option_type or "").strip().upper(),
            expiry=expiry,
        ).first()
    except Exception as exc:
        logger.debug("resolve_contract_identity(%s %s) failed: %s", idx, strike, exc)
        inst = None

    if inst is None or not inst.instrument_key:
        return None, "", "", None

    ikey = inst.instrument_key
    segment = ikey.split("|")[0] if "|" in ikey else ""
    lot = inst.lot_size or get_index_config(idx).get("lot_size")
    return expiry, ikey, segment, lot


def get_lot_size(index: str) -> int:
    return LOT_SIZES.get(index.upper(), 65)
