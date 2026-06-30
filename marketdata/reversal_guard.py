"""
Reversal Guard — Detects intraday trend reversals before they become large losses.

Logic:
  1. Fetch 5-min NIFTY + VIX candles for today (cached 3 min)
  2. Compute HOD (High of Day) and LOD (Low of Day)
  3. Score the reversal risk: GREEN / YELLOW / RED
  4. Return a structured dict for the daily-setup template and signal engine

Signal engine integration:
  Call `should_block_signal(index, direction)` before allowing a new CE/PE signal.

Template integration:
  Call `get_reversal_context(index, spot)` — returns dict for the warning banner.
"""

import datetime
import logging

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────
_INDEX_YF = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
}
_CACHE_TTL = 180  # 3 minutes — intraday data


def _fetch_today_candles(index: str) -> tuple:
    """Return (closes_list, vix_list, hod, lod, open_price) for today.
    closes_list = [(datetime, float), ...]
    Uses Redis cache to avoid hammering yfinance every page load.
    """
    from django.core.cache import cache
    import pytz

    ck = f"reversal_guard_{index}_v2"
    hit = cache.get(ck)
    if hit is not None:
        return hit

    ist = pytz.timezone("Asia/Kolkata")
    today = datetime.datetime.now(ist).date()

    try:
        import yfinance as yf
        import warnings

        warnings.filterwarnings("ignore")

        sym = _INDEX_YF.get(index, "^NSEI")
        df = yf.Ticker(sym).history(period="2d", interval="5m", auto_adjust=True)
        vdf = yf.Ticker("^INDIAVIX").history(
            period="2d", interval="5m", auto_adjust=True
        )

        closes, vix_vals = [], []
        for ts, row in df.iterrows():
            ts_ist = ts.tz_convert(ist)
            if ts_ist.date() != today:
                continue
            closes.append((ts_ist, float(row["Close"])))

        for ts, row in vdf.iterrows():
            ts_ist = ts.tz_convert(ist)
            if ts_ist.date() != today:
                continue
            vix_vals.append((ts_ist, float(row["Close"])))

        if not closes:
            result = ([], [], None, None, None)
            cache.set(ck, result, 60)
            return result

        prices = [p for _, p in closes]
        hod = max(prices)
        lod = min(prices)
        open_price = closes[0][1]

        result = (closes, vix_vals, hod, lod, open_price)
        cache.set(ck, result, _CACHE_TTL)
        return result

    except Exception as e:
        logger.warning("reversal_guard fetch failed: %s", e)
        result = ([], [], None, None, None)
        cache.set(ck, result, 60)
        return result


def get_reversal_context(index: str, spot: float) -> dict:
    """
    Main function for the daily-setup template.
    Returns a dict with reversal risk level, key levels, and a human-readable message.

    Keys:
      level       : 'green' | 'yellow' | 'red'
      hod         : float
      lod         : float
      open_price  : float
      hod_drop    : float   (spot - hod, negative = below HOD)
      hod_drop_pct: float
      lod_gain    : float   (spot - lod, positive = above LOD)
      vix_change  : float   (today's VIX change from open)
      hod_time    : str     (e.g. "13:00")
      message     : str     (human-readable warning)
      block_ce    : bool    (True = signal engine should reject CE signals)
      block_pe    : bool    (True = signal engine should reject PE signals)
      has_data    : bool
    """
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.datetime.now(ist)
    ist_min = now.hour * 60 + now.minute

    # Only meaningful during market hours
    market_open = 9 * 60 + 15
    market_close = 15 * 60 + 30
    if ist_min < market_open or ist_min > market_close:
        return {
            "has_data": False,
            "level": "green",
            "block_ce": False,
            "block_pe": False,
        }

    closes, vix_vals, hod, lod, open_price = _fetch_today_candles(index)
    if not closes or hod is None:
        return {
            "has_data": False,
            "level": "green",
            "block_ce": False,
            "block_pe": False,
        }

    # Current price vs HOD/LOD
    hod_drop = spot - hod
    hod_drop_pct = (hod_drop / hod) * 100
    lod_gain = spot - lod
    lod_gain_pct = (lod_gain / lod) * 100

    # HOD / LOD timestamps and VIX at those moments
    hod_ts = max(closes, key=lambda x: x[1])[0]
    lod_ts = min(closes, key=lambda x: x[1])[0]
    hod_str = hod_ts.strftime("%H:%M")

    # VIX: compare current to VIX at the time HOD was made (not open)
    # This detects "VIX rising since HOD" = fear entering as price falls
    vix_latest = vix_vals[-1][1] if vix_vals else 0
    # Use the closest VIX candle to HOD/LOD timestamps (not first-match within 10 min).
    if vix_vals:
        vix_at_hod = min(vix_vals, key=lambda x: abs((x[0] - hod_ts).total_seconds()))[
            1
        ]
        vix_at_lod = min(vix_vals, key=lambda x: abs((x[0] - lod_ts).total_seconds()))[
            1
        ]
    else:
        vix_at_hod = 0.0
        vix_at_lod = 0.0

    # Positive = VIX rising since HOD (fear entering) = bearish confirmation
    vix_since_hod = vix_latest - vix_at_hod
    # Negative = VIX falling since LOD (calm returning) = bullish confirmation for PE exit
    vix_since_lod = vix_latest - vix_at_lod
    # Day-level change for display
    vix_change = vix_latest - (vix_vals[0][1] if vix_vals else vix_latest)

    # ── Scoring ──────────────────────────────────────────────────────────────
    # RED conditions — block new CE entries
    #   a) dropped >0.6% from HOD AND VIX has risen since HOD (double confirmation)
    #   b) dropped >1.0% from HOD regardless (clear breakdown)
    red_ce = (hod_drop_pct < -0.6 and vix_since_hod > 0.15) or hod_drop_pct < -1.0
    # RED conditions — block new PE entries
    #   a) risen >0.6% from LOD AND VIX has fallen since LOD (symmetric with CE: 0.10, not 0.15)
    #   b) risen >1.0% from LOD regardless
    red_pe = (lod_gain_pct > 0.6 and vix_since_lod < -0.10) or lod_gain_pct > 1.0

    # YELLOW conditions (caution, tighten SL)
    yellow_ce = (not red_ce) and (hod_drop_pct < -0.35 or vix_since_hod > 0.1)
    yellow_pe = (not red_pe) and (lod_gain_pct > 0.35 or vix_since_lod < -0.1)

    # Combine
    if red_ce or red_pe:
        level = "red"
    elif yellow_ce or yellow_pe:
        level = "yellow"
    else:
        level = "green"

    # ── Human-readable message ───────────────────────────────────────────────
    index_label = index.upper()
    msgs = []
    if red_ce:
        msgs.append(
            f"REVERSAL ACTIVE — {index_label} fell {abs(hod_drop):.0f} pts from HOD {hod:.0f} "
            f"(made at {hod_str}) and VIX rising +{vix_since_hod:.2f} since HOD. "
            f"Avoid CE entries. Exit existing CE positions immediately."
        )
    elif yellow_ce:
        msgs.append(
            f"Caution: {abs(hod_drop):.0f} pts below HOD {hod:.0f} (made at {hod_str}). "
            f"VIX +{vix_since_hod:.2f} since HOD. Tighten CE stop-losses."
        )
    if red_pe:
        msgs.append(
            f"RALLY ACTIVE — {index_label} rose {lod_gain:.0f} pts from LOD. "
            f"Avoid PE entries. Exit existing PE positions."
        )
    elif yellow_pe:
        msgs.append(f"Caution: {lod_gain:.0f} pts above LOD. Tighten PE stop-losses.")
    if not msgs:
        msgs.append(
            f"Trend stable. HOD {hod:.0f} at {hod_str}, LOD {lod:.0f}. No reversal signals."
        )

    return {
        "has_data": True,
        "level": level,
        "hod": round(hod, 0),
        "lod": round(lod, 0),
        "open_price": round(open_price, 0),
        "hod_drop": round(hod_drop, 0),
        "hod_drop_pct": round(hod_drop_pct, 2),
        "lod_gain": round(lod_gain, 0),
        "lod_gain_pct": round(lod_gain_pct, 2),
        "vix_change": round(vix_change, 2),
        "vix_since_hod": round(vix_since_hod, 2),
        "vix_latest": round(vix_latest, 2),
        "hod_time": hod_str,
        "message": " ".join(msgs),
        "block_ce": red_ce,
        "block_pe": red_pe,
    }


def should_block_signal(index: str, direction: str, spot: float) -> tuple:
    """
    Called by the signal engine before saving a new signal.
    Returns (blocked: bool, reason: str).
    """
    try:
        ctx = get_reversal_context(index, spot)
        if not ctx.get("has_data"):
            return False, ""
        if direction == "CE" and ctx.get("block_ce"):
            return True, ctx["message"]
        if direction == "PE" and ctx.get("block_pe"):
            return True, ctx["message"]
        return False, ""
    except Exception:
        return False, ""
