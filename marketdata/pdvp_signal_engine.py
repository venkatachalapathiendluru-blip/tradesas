"""
marketdata/pdvp_signal_engine.py

Previous Day Volume Profile (PDVP) Signal Engine.

Logic:
  1. Compute yesterday's VP (VAH / POC / VAL) from 5-min OHLCV data.
  2. Evaluate current spot price relative to those levels.
  3. Return an actionable trade signal dict usable in the UI and Celery alerts.

Trade triggers (standard VP reaction plays):
  BOUNCE_FROM_VAL  → BUY CE  (price touched VAL and is bouncing up)
  REJECTION_AT_VAH → BUY PE  (price touched VAH and is rejecting down)
  BREAKOUT_ABOVE_VAH → BUY CE (price broke above VAH and is holding)
  BREAKDOWN_BELOW_VAL → BUY PE (price broke below VAL and is holding)
  INSIDE_VA        → WAIT   (price inside Value Area — no VP edge)
  AT_POC           → WAIT   (price at equilibrium — wait for direction)

Cached in Redis with 5-min TTL so yfinance is not hit on every page load.
"""

from __future__ import annotations
import logging
import math
import datetime
from typing import Optional

logger = logging.getLogger(__name__)

def _lot(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)
_STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}

# How close (% of price) before we say "price is at this level"
_NEAR_PCT = 0.20  # 0.20% — within ~48 pts on NIFTY at 24000
_AT_POC_PCT = 0.15  # tighter for POC

# SL / Target ratios for VP trades
_SL_PCT = 0.20  # 20% of premium
_T1_PCT = 0.35  # 35%
_T2_PCT = 0.65  # 65%


# ── Previous Day data fetch ───────────────────────────────────────────────────


def _fetch_prev_day_bars(index: str) -> Optional[object]:
    """
    Fetch previous trading day's 5-min bars for index + ETF volume proxy.
    Returns a merged DataFrame or None.
    """
    try:
        import yfinance as yf
        import warnings
        import pytz

        _SYMBOLS = {
            "NIFTY": "^NSEI",
            "SENSEX": "^BSESN",
            "BANKNIFTY": "^NSEBANK",
        }
        _VOL_PROXIES = {
            "NIFTY": "NIFTYBEES.NS",
            "SENSEX": "SENSEXBEES.BO",
            "BANKNIFTY": "BANKBEES.NS",
        }

        price_sym = _SYMBOLS.get(index)
        vol_sym = _VOL_PROXIES.get(index)
        if not price_sym:
            return None

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            price_df = yf.Ticker(price_sym).history(
                period="4d", interval="5m", auto_adjust=True
            )
            vol_df = (
                yf.Ticker(vol_sym).history(period="4d", interval="5m", auto_adjust=True)
                if vol_sym
                else None
            )

        if price_df is None or price_df.empty:
            return None

        # Normalize to IST for date filtering
        ist = pytz.timezone("Asia/Kolkata")
        if price_df.index.tzinfo is not None:
            price_df.index = price_df.index.tz_convert(ist)
        else:
            price_df.index = price_df.index.tz_localize("UTC").tz_convert(ist)

        # Determine previous trading day date
        today_ist = datetime.datetime.now(ist).date()
        dates_in_data = sorted(set(price_df.index.date))
        # Remove today; take the most recent day before today
        prev_dates = [d for d in dates_in_data if d < today_ist]
        if not prev_dates:
            return None
        prev_day = prev_dates[-1]

        # Filter to previous day only
        mask = price_df.index.date == prev_day
        day_df = price_df[mask].copy()

        if day_df.empty:
            return None

        # Merge volume from ETF proxy
        if vol_df is not None and not vol_df.empty:
            if vol_df.index.tzinfo is not None:
                vol_df.index = vol_df.index.tz_convert(ist)
            else:
                vol_df.index = vol_df.index.tz_localize("UTC").tz_convert(ist)
            vol_mask = vol_df.index.date == prev_day
            vol_day = vol_df[vol_mask]
            if not vol_day.empty:
                # Re-index vol to price bars (nearest 5m)
                day_df["Volume"] = vol_day["Volume"].reindex(
                    day_df.index,
                    method="nearest",
                    tolerance=datetime.timedelta(minutes=5),
                )
                day_df["Volume"] = day_df["Volume"].fillna(0)

        return day_df, str(prev_day)

    except Exception as exc:
        logger.debug("PDVP fetch failed for %s: %s", index, exc)
        return None


def _build_histogram(data, step: int) -> dict:
    """Volume histogram: {price_bucket: total_volume}."""
    try:
        total_vol = float(data["Volume"].sum())
    except Exception:
        total_vol = 0.0
    use_vol = total_vol > 0

    vol_by_price: dict = {}
    for _, row in data.iterrows():
        try:
            high = float(row["High"])
            low = float(row["Low"])
            close = float(row["Close"])
            if high <= 0:
                continue
            volume = float(row["Volume"]) if use_vol else 1.0
            typical = (high + low + close) / 3.0
            bucket = round(typical / step) * step
            vol_by_price[bucket] = vol_by_price.get(bucket, 0.0) + volume
        except Exception:
            continue
    return vol_by_price


def _value_area(vol_by_price: dict, poc: int) -> tuple:
    """Expand from POC until 70% of volume is enclosed. Returns (vah, val)."""
    sorted_prices = sorted(vol_by_price.keys())
    total_volume = sum(vol_by_price.values())
    target = total_volume * 0.70

    if poc not in sorted_prices:
        return poc, poc

    va_vol = vol_by_price[poc]
    lo_idx = sorted_prices.index(poc)
    hi_idx = lo_idx

    while va_vol < target:
        can_up = hi_idx + 1 < len(sorted_prices)
        can_dn = lo_idx - 1 >= 0
        if not can_up and not can_dn:
            break
        up_vol = vol_by_price.get(sorted_prices[hi_idx + 1], 0) if can_up else 0
        dn_vol = vol_by_price.get(sorted_prices[lo_idx - 1], 0) if can_dn else 0
        if up_vol >= dn_vol and can_up:
            hi_idx += 1
            va_vol += up_vol
        elif can_dn:
            lo_idx -= 1
            va_vol += dn_vol
        else:
            hi_idx += 1
            va_vol += up_vol

    return sorted_prices[hi_idx], sorted_prices[lo_idx]


# ── Core PDVP computation ─────────────────────────────────────────────────────


def compute_pdvp(index: str) -> Optional[dict]:
    """
    Compute Previous Day's Volume Profile for `index`.
    Returns {poc, vah, val, step, prev_day, high, low, open, close, range_pts}
    or None on failure.
    """
    index = (index or "NIFTY").upper()
    step = _STEP_MAP.get(index, 50)

    result = _fetch_prev_day_bars(index)
    if result is None:
        return None
    day_df, prev_day = result

    hist = _build_histogram(day_df, step)
    if not hist or len(hist) < 3:
        return None

    poc = max(hist, key=hist.get)
    vah, val = _value_area(hist, poc)

    try:
        day_high = float(day_df["High"].max())
        day_low = float(day_df["Low"].min())
        day_open = float(day_df["Close"].iloc[0])
        day_close = float(day_df["Close"].iloc[-1])
    except Exception:
        day_high = day_low = day_open = day_close = 0.0

    # Build level list for histogram bars (top 10 volume nodes)
    total_vol = sum(hist.values())
    levels = sorted(
        [
            {"price": p, "vol": v, "vol_pct": round(v / total_vol * 100, 1)}
            for p, v in hist.items()
        ],
        key=lambda x: x["vol"],
        reverse=True,
    )[:10]

    return {
        "poc": poc,
        "vah": vah,
        "val": val,
        "step": step,
        "prev_day": prev_day,
        "high": round(day_high, 2),
        "low": round(day_low, 2),
        "open": round(day_open, 2),
        "close": round(day_close, 2),
        "range_pts": round(day_high - day_low, 0),
        "va_range": vah - val,
        "levels": levels,
    }


def compute_pdvp_cached(index: str, ttl: int = 300) -> Optional[dict]:
    """Redis-cached PDVP. Refreshes every 5 minutes."""
    cache_key = f"pdvp:{index.upper()}"
    try:
        from django.core.cache import cache

        hit = cache.get(cache_key)
        if hit:
            return hit
    except Exception:
        pass

    result = compute_pdvp(index)
    if result:
        try:
            from django.core.cache import cache

            cache.set(cache_key, result, ttl)
        except Exception:
            pass
    return result


# ── Signal evaluation ─────────────────────────────────────────────────────────


def _atm_premium(spot: float, vix: float, dte: int, index: str) -> float:
    """Estimate ATM option premium using simplified Black-Scholes proxy."""
    try:
        prem = (spot * vix / 100 * math.sqrt(max(dte, 1) / 365)) / 2.5
        return max(prem, 30.0)
    except Exception:
        return 80.0


def get_pdvp_signal(
    index: str,
    spot: float,
    vix: float = 15.0,
    dte: int = 5,
    atm_ce_ltp: float = 0,
    atm_pe_ltp: float = 0,
) -> dict:
    """
    Evaluate current spot against previous day VP and return a trade signal.

    Returns a dict:
      action      — 'BUY_CE' | 'BUY_PE' | 'WATCH_CE' | 'WATCH_PE' | 'WAIT'
      trigger     — short string describing the setup
      description — human-readable explanation
      pdvp        — the computed PDVP dict (VAH/POC/VAL)
      zone        — 'ABOVE_VAH' | 'NEAR_VAH' | 'INSIDE_VA' | 'AT_POC' | 'NEAR_VAL' | 'BELOW_VAL'
      trade       — dict with strike/entry/sl/t1/t2/prem/lot_risk or None
      alert_color — 'green' | 'amber' | 'red' | 'blue' | 'grey'
      confidence  — 0-100
    """
    empty = {
        "action": "WAIT",
        "trigger": "NO_VP_DATA",
        "description": "Previous day VP not available",
        "pdvp": None,
        "zone": "UNKNOWN",
        "trade": None,
        "alert_color": "grey",
        "confidence": 0,
    }

    pdvp = compute_pdvp_cached(index)
    if not pdvp or not spot:
        return empty

    poc = pdvp["poc"]
    vah = pdvp["vah"]
    val = pdvp["val"]
    step = pdvp["step"]

    # Distance bands
    near_pts = spot * _NEAR_PCT / 100
    poc_pts = spot * _AT_POC_PCT / 100

    # Zone classification
    if spot > vah + step:
        zone = "ABOVE_VAH"
    elif abs(spot - vah) <= near_pts:
        zone = "NEAR_VAH"
    elif abs(spot - poc) <= poc_pts:
        zone = "AT_POC"
    elif abs(spot - val) <= near_pts:
        zone = "NEAR_VAL"
    elif spot < val - step:
        zone = "BELOW_VAL"
    else:
        zone = "INSIDE_VA"

    # Select ATM premium
    lot = _lot(index)
    atm = round(spot / step) * step

    # Zone → action mapping
    if zone == "NEAR_VAL":
        action = "WATCH_CE"
        side = "CE"
        trigger = f"Price near VAL {val:,} — BOUNCE SETUP"
        desc = (
            f"Price is touching previous day's Value Area Low ({val:,}). "
            f"Wait for 1 candle to close above {val:,} + confirm bounce, then BUY CE."
        )
        alert_color = "green"
        confidence = 72

    elif zone == "BELOW_VAL":
        action = "BUY_PE"
        side = "PE"
        trigger = f"Price broke below VAL {val:,} — BREAKDOWN"
        desc = (
            f"Price has broken below the Value Area Low ({val:,}). "
            f"Sellers in control. BUY PUT — target POC {poc:,}, then VAL {val:,}."
        )
        alert_color = "red"
        confidence = 68

    elif zone == "NEAR_VAH":
        action = "WATCH_PE"
        side = "PE"
        trigger = f"Price near VAH {vah:,} — REJECTION SETUP"
        desc = (
            f"Price is testing previous day's Value Area High ({vah:,}). "
            f"Wait for 1 candle to close below {vah:,} as rejection confirmation, then BUY PE."
        )
        alert_color = "amber"
        confidence = 70

    elif zone == "ABOVE_VAH":
        action = "BUY_CE"
        side = "CE"
        trigger = f"Price above VAH {vah:,} — BREAKOUT"
        desc = (
            f"Price has broken above the Value Area High ({vah:,}) and is in breakout territory. "
            f"BUY CALL — momentum trade. SL: back below {vah:,}."
        )
        alert_color = "green"
        confidence = 65

    elif zone == "AT_POC":
        action = "WAIT"
        side = None
        trigger = f"Price at POC {poc:,} — EQUILIBRIUM"
        desc = (
            f"Price is at the Point of Control ({poc:,}) — the highest volume node. "
            f"This is market equilibrium. Wait: CE above {vah:,}, PE below {val:,}."
        )
        alert_color = "blue"
        confidence = 0

    else:  # INSIDE_VA
        action = "WAIT"
        side = None
        trigger = f"Inside Value Area ({val:,}–{vah:,}) — NO EDGE"
        desc = (
            f"Price is inside the value area ({val:,}–{vah:,}). "
            f"No VP edge here. Wait for price to test VAH or VAL before trading."
        )
        alert_color = "grey"
        confidence = 0

    # Momentum confirmation for breakout/breakdown BUYs. A static zone is not
    # a trade: "above VAH" stays true for hours while price FALLS back toward
    # the value area (Jul 7 gap-up fade: 19 BUY_CE persisted, 0 wins). The
    # short-term tape must agree with the claimed breakout direction.
    if action in ("BUY_CE", "BUY_PE"):
        try:
            from marketdata.scalp_engine import _short_term_pct

            _mom = _short_term_pct(index)
        except Exception:
            _mom = 0.0
        if (action == "BUY_CE" and _mom < 0.03) or (
            action == "BUY_PE" and _mom > -0.03
        ):
            action = "WATCH_CE" if side == "CE" else "WATCH_PE"
            desc += (
                f" HOLD: 15-min momentum ({_mom:+.2f}%) does not confirm the "
                f"{'breakout' if side == 'CE' else 'breakdown'} — price is drifting "
                f"against the zone. Enter only when momentum turns."
            )
            trigger += " — awaiting momentum confirmation"

    # Build trade levels if actionable
    trade = None
    if side and confidence > 0:
        raw_prem = atm_ce_ltp if side == "CE" else atm_pe_ltp
        prem = (
            raw_prem
            if raw_prem and raw_prem > 20
            else _atm_premium(spot, vix, dte, index)
        )
        prem = round(prem, 1)

        sl = round(prem * (1 - _SL_PCT), 1)
        t1 = round(prem * (1 + _T1_PCT), 1)
        t2 = round(prem * (1 + _T2_PCT), 1)
        rr = round(_T1_PCT / _SL_PCT, 1)

        # Contextual SL/T1 based on VP range when it's a level-touch play
        va_range = vah - val
        if zone in ("NEAR_VAL", "NEAR_VAH") and va_range > step * 2:
            # T1 = move across value area (~VA range × 0.6 = % of option prem move)
            pass  # keep standard prem-based; VA distance is shown as context

        trade = {
            "side": side,
            "strike": atm,
            "prem": prem,
            "entry_lo": round(prem * 0.97, 1),
            "entry_hi": round(prem * 1.03, 1),
            "sl": sl,
            "t1": t1,
            "t2": t2,
            "sl_pct": int(_SL_PCT * 100),
            "t1_pct": int(_T1_PCT * 100),
            "t2_pct": int(_T2_PCT * 100),
            "rr": rr,
            "lot": lot,
            "lot_risk": round(sl * lot),  # max loss per lot
            "lot_t1": round(t1 * lot),
            "lot_t2": round(t2 * lot),
            "capital": round(prem * lot),
            # VP context for display
            "vp_trigger": vah if side == "PE" else val,
            "vp_target": val if side == "PE" else vah,
        }

    return {
        "action": action,
        "trigger": trigger,
        "description": desc,
        "pdvp": pdvp,
        "zone": zone,
        "trade": trade,
        "alert_color": alert_color,
        "confidence": confidence,
        "spot": spot,
        "dist_vah": round(spot - vah, 0),
        "dist_val": round(spot - val, 0),
        "dist_poc": round(spot - poc, 0),
    }
