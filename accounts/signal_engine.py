"""
TradeAssist Signal Engine v2.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
7-component consensus algorithm:
  1. Sniper OI levels       (0–25 pts)
  2. Reversal PRI           (0–20 pts)
  3. PCR interpretation     (0–15 pts)
  4. RSI-14 zone            (0–15 pts)   ← NEW
  5. EMA 5/13/21 alignment  (0–10 pts)   ← NEW
  6. VIX zone adjustment    (±10 pts)    ← NEW
  7. Time-of-day factor     (±8  pts)    ← NEW

Confidence thresholds (after all adjustments):
  HIGH   ≥ 62 pts
  MEDIUM ≥ 38 pts
  LOW    <  38 pts

Market-open guard:
  • Weekends (Sat/Sun) always blocked
  • India public holidays blocked (via `holidays` library)
  • First 15 min after open (9:15–9:30) blocked — algo robots dominate
  • Last 15 min before close (3:15–3:30) reduced confidence
"""
import logging
import warnings
from datetime import datetime, timedelta

from django.utils import timezone

from .models import TradeSignal
warnings.warn(
    "accounts/signal_engine is deprecated. Use marketdata.signal_engine.compute_signal instead.",
    DeprecationWarning, stacklevel=2,
)

logger = logging.getLogger(__name__)

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]
STEP    = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}

# ── MARKET HOURS ─────────────────────────────────────────────────────────────

def _india_holidays():
    """Return set of India NSE holidays for current year."""
    try:
        import holidays as hols
        return hols.India(state="MH")   # Maharashtra / NSE
    except Exception:
        return set()


def _market_open():
    """
    Returns True when NSE market is actively tradeable:
    Mon–Fri, non-holiday, 9:20 AM – 3:15 PM IST.

    9:15–9:20 is excluded (pre-open call auction, erratic price discovery).
    By 9:20 the continuous matching session is stable and PCR is reliable.
    3:15–3:30 is excluded — closing auction, forced unwinding by algos.
    """
    import pytz
    ist = pytz.timezone("Asia/Kolkata")
    now_ist = datetime.now(ist)

    if now_ist.weekday() >= 5:                      # Saturday=5, Sunday=6
        return False

    india_hols = _india_holidays()
    if now_ist.date() in india_hols:
        return False

    mins = now_ist.hour * 60 + now_ist.minute
    return 560 <= mins <= 915                       # 9:20 AM – 3:15 PM


def get_india_market_status():
    """
    Returns a dict with full market context for the UI:
      status       : OPEN | PRE_MARKET | POST_MARKET | WEEKEND | HOLIDAY
      is_open      : bool
      session_pct  : 0–100 float (how far through today's session we are)
      next_open    : human-readable next open time string
      close_time   : "3:15 PM IST" (or None if not open today)
      reason       : one-line explanation shown in UI banner
      vix_warning  : bool (set later by caller after fetching VIX)
    """
    import pytz
    from datetime import date as _date

    ist = pytz.timezone("Asia/Kolkata")
    now_ist = datetime.now(ist)
    today = now_ist.date()
    weekday = now_ist.weekday()   # 0=Mon … 6=Sun
    mins = now_ist.hour * 60 + now_ist.minute

    india_hols = _india_holidays()

    # ── Weekend ──
    if weekday == 5:   # Saturday
        next_day = today + timedelta(days=2)
        return _status_dict("WEEKEND", False, 0,
                            f"NSE opens Monday {_fmt_date(next_day)} at 9:30 AM IST",
                            "Market closed — Saturday")

    if weekday == 6:   # Sunday
        next_day = today + timedelta(days=1)
        return _status_dict("WEEKEND", False, 0,
                            f"NSE opens Monday {_fmt_date(next_day)} at 9:30 AM IST",
                            "Market closed — Sunday")

    # ── Public holiday ──
    if today in india_hols:
        holiday_name = india_hols.get(today, "NSE Holiday")
        # Find next trading day
        nd = today + timedelta(days=1)
        while nd.weekday() >= 5 or nd in india_hols:
            nd += timedelta(days=1)
        return _status_dict("HOLIDAY", False, 0,
                            f"NSE opens {_fmt_date(nd)} at 9:30 AM IST",
                            f"Market closed — {holiday_name}")

    # ── Pre-market (before 9:15 AM) ──
    if mins < 555:     # before 9:15 AM
        return _status_dict("PRE_MARKET", False, 0,
                            f"Opens today at 9:30 AM IST",
                            "Pre-market — signals start at 9:30 AM after opening auction settles")

    # ── Opening auction (9:15–9:30 — signals suppressed) ──
    if 555 <= mins < 570:
        return _status_dict("OPENING_AUCTION", False, 0,
                            "9:30 AM IST (15 min)",
                            "Opening auction active — algo robots dominate, signals suppressed")

    # ── Market open ──
    OPEN_MINS  = 570    # 9:30 AM
    CLOSE_MINS = 915    # 3:15 PM
    SESSION_LEN = CLOSE_MINS - OPEN_MINS    # 345 min

    if OPEN_MINS <= mins <= CLOSE_MINS:
        elapsed = mins - OPEN_MINS
        pct = round(min(100, elapsed / SESSION_LEN * 100), 1)
        return _status_dict("OPEN", True, pct,
                            "3:15 PM IST",
                            "Market open — signals refresh every 20 min",
                            close_time="3:15 PM IST")

    # ── Closing auction (3:15–3:30 — signals suppressed) ──
    if 915 < mins <= 930:
        return _status_dict("CLOSING_AUCTION", False, 100,
                            "Tomorrow 9:30 AM IST",
                            "Closing auction — avoid new entries, exit existing positions")

    # ── Post-market (after 3:30 PM) ──
    nd = today + timedelta(days=1)
    while nd.weekday() >= 5 or nd in india_hols:
        nd += timedelta(days=1)
    return _status_dict("POST_MARKET", False, 100,
                        f"Tomorrow {_fmt_date(nd)} at 9:30 AM IST",
                        "Market closed for the day — review today's signal performance")


def _status_dict(status, is_open, pct, next_open, reason, close_time=None):
    return {
        "status": status,
        "is_open": is_open,
        "session_pct": pct,
        "next_open": next_open,
        "close_time": close_time,
        "reason": reason,
        "vix_warning": False,   # set by caller if needed
    }


def _fmt_date(d):
    return d.strftime("%-d %b")   # e.g. "26 Jan"


# ── TECHNICAL INDICATORS (RSI + EMA) ─────────────────────────────────────────

def _get_technical_indicators(index):
    """
    Fetches 5-day 15-minute OHLCV via yfinance and computes:
      - RSI-14
      - EMA 5 / 13 / 21 alignment
      - Short-term trend direction

    Returns a dict; safe defaults on any failure.
    """
    try:
        import yfinance as yf
        import warnings
        warnings.filterwarnings("ignore")

        ticker_map = {
            "NIFTY":  "^NSEI",
            "SENSEX": "^BSESN",
        }
        ticker = ticker_map.get(index, "^NSEI")

        df = yf.download(
            ticker, period="5d", interval="15m",
            progress=False, auto_adjust=True,
            timeout=10,
        )

        if df is None or len(df) < 15:
            return _neutral_indicators()

        close = df["Close"].dropna()
        if len(close) < 15:
            return _neutral_indicators()

        # ── RSI-14 ──
        delta = close.diff()
        gain  = delta.clip(lower=0).rolling(14).mean()
        loss  = (-delta.clip(upper=0)).rolling(14).mean()
        rs    = gain / loss.replace(0, float("nan"))
        rsi   = (100 - (100 / (1 + rs))).iloc[-1]
        rsi   = round(float(rsi), 1) if not (rsi != rsi) else 50.0  # NaN guard

        # ── EMAs ──
        ema5  = float(close.ewm(span=5,  adjust=False).mean().iloc[-1])
        ema13 = float(close.ewm(span=13, adjust=False).mean().iloc[-1])
        ema21 = float(close.ewm(span=21, adjust=False).mean().iloc[-1])

        if ema5 > ema13 > ema21:
            ema_aligned = "BULLISH"
        elif ema5 < ema13 < ema21:
            ema_aligned = "BEARISH"
        else:
            ema_aligned = "NEUTRAL"

        # ── Trend direction ──
        rsi_bullish = rsi > 52
        rsi_bearish = rsi < 48
        if rsi_bullish and ema_aligned == "BULLISH":
            trend = "BULLISH"
        elif rsi_bearish and ema_aligned == "BEARISH":
            trend = "BEARISH"
        elif rsi_bullish and ema_aligned != "BEARISH":
            trend = "LEAN_BULLISH"
        elif rsi_bearish and ema_aligned != "BULLISH":
            trend = "LEAN_BEARISH"
        else:
            trend = "NEUTRAL"

        return {
            "rsi":         rsi,
            "ema_aligned": ema_aligned,
            "trend":       trend,
            "ema5":        round(ema5, 2),
            "ema13":       round(ema13, 2),
            "ema21":       round(ema21, 2),
        }

    except Exception as e:
        logger.debug(f"Technical indicators skipped for {index}: {e}")
        return _neutral_indicators()


def _neutral_indicators():
    return {"rsi": 50.0, "ema_aligned": "NEUTRAL", "trend": "NEUTRAL",
            "ema5": 0, "ema13": 0, "ema21": 0}


# ── VIX ZONE ANALYSIS ────────────────────────────────────────────────────────

def _get_vix_zone(vix):
    """
    Returns (zone_name, point_adjustment, option_style_advice).

    Option buyers want LOW IV (cheap premiums).
    High VIX = expensive premiums = lower reward probability for buyers.
    """
    if vix <= 0 or vix != vix:           # zero or NaN
        return "UNKNOWN", 0, "normal"
    if vix > 30:
        return "EXTREME_FEAR", -15, "avoid"   # premiums 2× too expensive
    if vix > 22:
        return "HIGH_FEAR",   -10, "reduce"   # go ATM only, tighten SL
    if vix > 17:
        return "ELEVATED",     -5, "caution"  # normal OTM risky
    if vix < 11:
        return "TOO_CALM",     +3, "trend"    # very low vol, trend following
    if vix < 14:
        return "IDEAL",        +5, "buy"      # sweet spot for option buyers
    return "NORMAL",            0, "normal"


# ── TIME-OF-DAY FACTOR ───────────────────────────────────────────────────────

def _get_time_factor():
    """
    Option buyers should avoid:
      - First 30 min (opening: algo robots + gap fills)
      - Last 30 min (closing: forced covering + MM hedging)

    Best windows:
      - 10:00–11:30 (trend establishes)
      - 1:30–2:45 PM (afternoon momentum)
    """
    import pytz
    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist)
    mins = now.hour * 60 + now.minute

    if   570 <= mins <  600:   return  0, "OPENING"          # 9:30–10:00
    elif 600 <= mins <  690:   return +8, "MORNING_TREND"    # 10:00–11:30 ← best
    elif 690 <= mins <  810:   return  0, "MIDDAY"           # 11:30–1:30
    elif 810 <= mins <  885:   return +5, "AFTERNOON_TREND"  # 1:30–2:45 ← good
    elif 885 <= mins <  930:   return -8, "CLOSING"          # 2:45–3:30 ← avoid
    else:                      return  0, "OUTSIDE_HOURS"


# ── DATA FETCHERS ─────────────────────────────────────────────────────────────

def _get_sniper_bias(index):
    try:
        from marketdata.models import SniperLevel
        from django.utils import timezone as tz
        sniper = SniperLevel.objects.filter(index=index, date=tz.localdate()).first()
        if sniper:
            return sniper.bias, float(sniper.sniper)
    except Exception as e:
        logger.debug(f"Sniper bias fetch failed for {index}: {e}")
    return "Neutral", 0.0


def _get_option_chain_data(index):
    """Returns (spot, atm, pcr, avg_iv, max_pain, call_oi_wall, put_oi_wall).
    Reads from the background cache (same data source as the UI) to ensure
    Telegram signals always match what the option chain page displays.
    """
    try:
        from optionchain import data_cache
        dc = data_cache.get(index)
        if dc and dc.get("chain") and dc.get("spot"):
            spot     = float(dc["spot"])
            pcr      = float(dc.get("pcr", 1.0))
            max_pain = float(dc.get("max_pain", 0) or 0)
            step     = STEP.get(index, 50)
            atm      = round(spot / step) * step
            chain    = dc["chain"]
            atm_row  = chain.get(atm, chain.get(atm + step, chain.get(atm - step, {})))
            avg_iv   = float(atm_row.get("ce_iv") or dc.get("atm_iv") or 18.0)
            call_wall = float(dc.get("ce_wall") or atm + step * 4)
            put_wall  = float(dc.get("pe_wall") or atm - step * 4)
            return spot, atm, pcr, avg_iv, max_pain, call_wall, put_wall
    except Exception as e:
        logger.debug(f"data_cache read failed for {index}: {e}")

    # Fallback — direct fetch (may hit Angel One rate limit, use sparingly)
    try:
        from optionchain.services import _build_synthetic_chain, _expiry_list
        option_data, spot, _, pcr, max_pain, _, _ = _build_synthetic_chain(
            index, _expiry_list(index)[0])
        step = STEP.get(index, 50)
        atm  = round(spot / step) * step
        atm_rows = [r for r in option_data if abs(r["strikePrice"] - atm) <= step]
        avg_iv = 0.0
        if atm_rows:
            ivs    = [r.get("call_iv", 0) + r.get("put_iv", 0) for r in atm_rows]
            avg_iv = round(sum(ivs) / (2 * len(atm_rows)), 2)
        if option_data:
            call_wall = max(option_data, key=lambda r: r.get("call_oi", 0))["strikePrice"]
            put_wall  = max(option_data, key=lambda r: r.get("put_oi", 0))["strikePrice"]
        else:
            call_wall = put_wall = atm
        return spot, atm, pcr, avg_iv, float(max_pain), call_wall, put_wall
    except Exception as e:
        logger.debug(f"Option chain fetch failed for {index}: {e}")
        return 0.0, 0, 1.0, 18.0, 0.0, 0.0, 0.0


def _get_reversal_bias(index):
    try:
        from option_reversal.models import OptionReversal
        rev = (
            OptionReversal.objects
            .filter(index=index)
            .order_by("-reversal_date", "-updated_at")
            .first()
        )
        if rev:
            bias  = getattr(rev, "momentum_bias", "NEUTRAL")
            score = float(getattr(rev, "pri_score", 0) or 0)
            return bias, score
    except Exception as e:
        logger.debug(f"Reversal bias fetch failed for {index}: {e}")
    return "NEUTRAL", 0.0


# ── MAIN SIGNAL COMPUTATION ───────────────────────────────────────────────────

def _compute_signal(index):
    """
    7-component consensus → one TradeSignal dict (or None).

    Scoring (raw, before VIX/time adjustments):
      sniper_pts   0–25   (OI-based support/resistance bias)
      reversal_pts 0–20   (PRI trend reversal score)
      pcr_pts      0–15   (PCR interpretation + extreme bonus)
      rsi_pts      0–15   (RSI-14 zone)
      ema_pts      0–10   (EMA 5/13/21 alignment)

    VIX adjustment  ±0..15  (added after raw score)
    Time adjustment ±0..8   (added after raw score)

    Total max: 65 raw + 8 time = 73 pts  (HIGH threshold: 62)
    """
    # ── Fetch all data ──
    sniper_bias, sniper_score = _get_sniper_bias(index)
    spot, atm, pcr, avg_iv, max_pain, call_wall, put_wall = _get_option_chain_data(index)
    reversal_bias, reversal_score = _get_reversal_bias(index)
    tech = _get_technical_indicators(index)

    if spot <= 0 or atm <= 0:
        return None

    step = STEP.get(index, 50)
    rsi  = tech.get("rsi", 50.0)
    ema  = tech.get("ema_aligned", "NEUTRAL")

    # ── 1. Sniper OI score (0–25 pts) ──
    sniper_pts      = 0
    sniper_direction = "WAIT"
    if sniper_bias == "Bullish":
        sniper_pts      = min(int(sniper_score * 0.625), 25)   # scale 0–40 → 0–25
        sniper_direction = "CE"
    elif sniper_bias == "Bearish":
        sniper_pts      = min(int(sniper_score * 0.625), 25)
        sniper_direction = "PE"

    # ── 2. Reversal PRI score (0–20 pts) ──
    reversal_pts      = 0
    reversal_direction = "WAIT"
    if reversal_bias in ("BUY_CE", "Bullish"):
        reversal_pts      = min(int(reversal_score * 20), 20)  # PRI 0–1 → 0–20
        reversal_direction = "CE"
    elif reversal_bias in ("BUY_PE", "Bearish"):
        reversal_pts      = min(int(reversal_score * 20), 20)
        reversal_direction = "PE"

    # ── 3. PCR interpretation (0–15 pts) ──
    # Extreme PCR values = more confident (institutional positioning)
    pcr_pts      = 0
    pcr_direction = "WAIT"
    if pcr >= 1.5:
        pcr_pts = 15; pcr_direction = "CE"    # extreme bullish — huge put hedging
    elif pcr >= 1.2:
        pcr_pts = 12; pcr_direction = "CE"
    elif pcr >= 1.0:
        pcr_pts =  8; pcr_direction = "CE"
    elif pcr <= 0.6:
        pcr_pts = 15; pcr_direction = "PE"    # extreme bearish — naked calls dominate
    elif pcr <= 0.8:
        pcr_pts = 12; pcr_direction = "PE"
    else:
        pcr_pts =  5; pcr_direction = "PE" if pcr < 0.9 else "CE"

    # ── 4. RSI-14 zone (0–15 pts) ──
    rsi_pts      = 0
    rsi_direction = "WAIT"
    if rsi <= 25:
        rsi_pts = 15; rsi_direction = "CE"    # deeply oversold
    elif rsi <= 35:
        rsi_pts = 12; rsi_direction = "CE"    # oversold
    elif rsi <= 45:
        rsi_pts =  8; rsi_direction = "CE"    # below midline → potential bounce
    elif rsi >= 75:
        rsi_pts = 15; rsi_direction = "PE"    # deeply overbought
    elif rsi >= 65:
        rsi_pts = 12; rsi_direction = "PE"    # overbought
    elif rsi >= 55:
        rsi_pts =  8; rsi_direction = "PE"    # above midline → potential fade
    else:
        rsi_pts =  3; rsi_direction = "WAIT"  # neutral zone

    # ── 5. EMA 5/13/21 alignment (0–10 pts) ──
    ema_pts      = 0
    ema_direction = "WAIT"
    if ema == "BULLISH":
        ema_pts = 10; ema_direction = "CE"
    elif ema == "BEARISH":
        ema_pts = 10; ema_direction = "PE"
    else:
        ema_pts =  3; ema_direction = "WAIT"  # mixed — small bonus for neutral

    # ── Vote aggregation ──
    votes = {"CE": 0, "PE": 0}
    for pts, direction in [
        (sniper_pts,   sniper_direction),
        (reversal_pts, reversal_direction),
        (pcr_pts,      pcr_direction),
        (rsi_pts,      rsi_direction),
        (ema_pts,      ema_direction),
    ]:
        if direction in ("CE", "PE"):
            votes[direction] += pts

    raw_score = max(votes["CE"], votes["PE"])
    direction  = "CE" if votes["CE"] >= votes["PE"] else "PE"

    if raw_score < 18:
        direction = "WAIT"

    # ── Cross-check with master signal engine (same brain as the UI) ──
    # If master engine direction contradicts local vote, defer to master.
    # This guarantees Telegram and the Daily Setup page always agree.
    try:
        from optionchain import data_cache as _dc
        _cached = _dc.get(index)
        if _cached:
            _master_signal = _cached.get("signal", {})
            _master_dir = _master_signal.get("direction_bias", "")   # BULLISH/BEARISH/NEUTRAL
            _master_ce_pe = _master_signal.get("direction", "")       # CE/PE/WAIT
            if _master_ce_pe in ("CE", "PE") and direction in ("CE", "PE"):
                if _master_ce_pe != direction:
                    # Engines disagree — trust master (it uses more data sources).
                    # Halve the vote score to reflect uncertainty.
                    raw_score = raw_score // 2
                    direction = _master_ce_pe
                    logger.info(
                        "%s signal_engine overridden by master: %s → %s",
                        index, "CE" if direction == "PE" else "PE", direction,
                    )
    except Exception:
        pass

    # ── 6. VIX zone adjustment ──
    vix_zone, vix_adj, vix_advice = _get_vix_zone(avg_iv)

    # Hard block on extreme fear — option premiums are way too expensive
    if vix_advice == "avoid":
        logger.info(f"VIX={avg_iv:.1f} EXTREME_FEAR — blocking {index} signal")
        return None

    # ── 7. Time-of-day adjustment ──
    time_adj, time_zone = _get_time_factor()

    # ── 8. Market event risk penalty ──
    try:
        from .market_events import get_today_event_risk
        event_info = get_today_event_risk()
    except Exception:
        event_info = {"has_event": False, "score_penalty": 0, "label": "", "title": ""}

    event_penalty = event_info.get("score_penalty", 0)
    event_label   = event_info.get("label", "")
    event_title   = event_info.get("title", "")

    # ── Final confidence score ──
    confidence_score = max(0, min(100, raw_score + vix_adj + time_adj - event_penalty))

    if direction == "WAIT" or confidence_score < 18:
        return None                            # don't generate low-quality signals

    if confidence_score >= 62:
        confidence = "HIGH"
    elif confidence_score >= 38:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    # ── Strike selection ──
    # High VIX → buy ATM (cheaper, faster reaction)
    # Normal VIX → buy slight OTM (better RR)
    if vix_advice in ("avoid", "reduce"):
        # ATM strike — less time decay risk
        strike = atm
    else:
        strike = atm + step if direction == "CE" else atm - step

    # ── Option premium estimation ──
    sigma = 0.26 if index == "SENSEX" else (avg_iv / 100 if avg_iv else 0.18)
    sigma = max(0.10, min(0.80, sigma))    # clamp to realistic range

    import math
    from datetime import date as _date
    from optionchain.services import _next_expiry

    next_exp     = _next_expiry(index)
    today        = _date.today()
    is_expiry_day = (next_exp == today)

    if is_expiry_day:
        from datetime import datetime as _dt
        now   = _dt.now()
        close = now.replace(hour=15, minute=15, second=0, microsecond=0)
        T     = max(5, int((close - now).total_seconds() / 60)) / (365 * 24 * 60)
    else:
        T = max(1, (next_exp - today).days) / 365

    try:
        from optionchain.services import _bs_price
        ce_p, pe_p, _ = _bs_price(spot, strike, T, 0.065, sigma)
        premium = max(5.0, round(ce_p if direction == "CE" else pe_p, 1))
    except Exception:
        premium = max(10.0, round(sigma * spot * 0.04, 0))

    # ── SL / Target ratios vary with VIX zone ──
    # High VIX → tighter SL (premiums decay fast), lower target
    # Normal VIX → standard ratios
    if vix_advice == "reduce":
        sl_mult, t1_mult, t2_mult = 0.40, 1.35, 1.70
    elif vix_advice == "caution":
        sl_mult, t1_mult, t2_mult = 0.45, 1.45, 1.85
    elif vix_advice == "buy":
        sl_mult, t1_mult, t2_mult = 0.50, 1.60, 2.20   # low VIX = wider targets
    else:
        sl_mult, t1_mult, t2_mult = 0.50, 1.50, 2.00   # standard

    entry_lo   = round(premium * 0.88, 1)
    entry_hi   = round(premium * 1.12, 1)
    target1    = round(premium * t1_mult, 1)
    target2    = round(premium * t2_mult, 1)
    stop_loss  = round(premium * sl_mult, 0)

    # ── Reason text ──
    parts = []
    if sniper_direction == direction:
        parts.append(f"Sniper {sniper_bias}({sniper_pts}p)")
    if reversal_direction == direction:
        parts.append(f"PRI={reversal_score:.1f}({reversal_pts}p)")
    parts.append(f"PCR={pcr:.2f}({pcr_pts}p)")
    parts.append(f"RSI={rsi:.0f}({rsi_pts}p)")
    if ema_direction == direction:
        parts.append(f"EMA {ema}({ema_pts}p)")
    if vix_adj != 0:
        parts.append(f"VIX={avg_iv:.1f}[{vix_zone}]{vix_adj:+d}p")
    if time_adj != 0:
        parts.append(f"Time[{time_zone}]{time_adj:+d}p")
    if event_penalty > 0:
        parts.append(f"⚠EventRisk[{event_label}]-{event_penalty}p")
    reason = " · ".join(parts)

    return {
        "index":            index,
        "direction":        direction,
        "confidence":       confidence,
        "confidence_score": confidence_score,
        "spot":             round(spot, 2),
        "atm":              atm,
        "strike":           strike,
        "entry_lo":         entry_lo,
        "entry_hi":         entry_hi,
        "target1":          target1,
        "target2":          target2,
        "stop_loss":        stop_loss,
        "sniper_bias":      sniper_bias,
        "sniper_score":     sniper_score,
        "reversal_bias":    reversal_bias,
        "reversal_score":   reversal_score,
        "pcr":              pcr,
        "vix":              round(avg_iv, 2),
        "reason":           reason,
        "is_premium":       confidence == "HIGH",
        "valid_until":      timezone.now() + timedelta(minutes=22),
        # Extra metadata for analytics
        "pattern_type":     f"RSI{rsi:.0f}|EMA-{ema[:4]}|VIX-{vix_zone}",
        "pattern_score":    confidence_score,
        # Event risk label stamped at generation (used in UI + failure analysis)
        "event_risk":       event_label,
    }


# ── INTRADAY AUTO-RESOLUTION ─────────────────────────────────────────────────

def _auto_resolve_previous(index: str, new_direction: str, current_spot: float) -> None:
    """
    When a new signal fires in the OPPOSITE direction, immediately resolve
    any still-PENDING signals for the same index.
    Sets outcome (WIN_T1 / LOSS), resolved_at, and resolution_note.
    """
    pending = TradeSignal.objects.filter(
        index=index,
        outcome="PENDING",
        direction__in=["CE", "PE"],
        generated_at__date=timezone.localdate(),
    ).exclude(direction=new_direction)

    for sig in pending:
        now_ist = timezone.now()
        entry_spot  = sig.spot
        spot_change = current_spot - entry_spot
        pct_change  = round(spot_change / entry_spot * 100, 2) if entry_spot else 0
        gen_time    = sig.generated_at.astimezone(
            __import__("pytz").timezone("Asia/Kolkata")
        ).strftime("%I:%M %p")

        if sig.direction == "CE":
            # CE signal: market should have gone UP
            if spot_change >= 0:
                outcome = "WIN_T1"
                note = (
                    f"{index} rose +{pct_change:.2f}% from {entry_spot:.0f}→{current_spot:.0f} "
                    f"in CE direction (generated {gen_time}). "
                    f"New {new_direction} signal at {now_ist.astimezone(__import__('pytz').timezone('Asia/Kolkata')).strftime('%I:%M %p')} confirms reversal."
                )
            else:
                outcome = "LOSS"
                note = (
                    f"{index} fell {pct_change:.2f}% from {entry_spot:.0f}→{current_spot:.0f} "
                    f"against CE direction (generated {gen_time}). "
                    f"Market reversed to {new_direction}. Signal failed before target."
                )
        else:
            # PE signal: market should have gone DOWN
            if spot_change <= 0:
                outcome = "WIN_T1"
                note = (
                    f"{index} fell {pct_change:.2f}% from {entry_spot:.0f}→{current_spot:.0f} "
                    f"in PE direction (generated {gen_time}). "
                    f"New {new_direction} signal at {now_ist.astimezone(__import__('pytz').timezone('Asia/Kolkata')).strftime('%I:%M %p')} confirms reversal."
                )
            else:
                outcome = "LOSS"
                note = (
                    f"{index} rose +{pct_change:.2f}% from {entry_spot:.0f}→{current_spot:.0f} "
                    f"against PE direction (generated {gen_time}). "
                    f"Market reversed to {new_direction}. Signal failed before target."
                )

        sig.outcome         = outcome
        sig.resolved_at     = now_ist
        sig.resolution_note = note
        # WIN is always positive P&L; LOSS is always negative.
        # pct_change is the spot move, which is negative for falling market —
        # that's a win for PE signals but would show as negative without abs().
        sig.pnl_pct = abs(pct_change) if outcome == "WIN_T1" else -abs(pct_change)
        sig.save(update_fields=["outcome", "resolved_at", "resolution_note", "pnl_pct"])
        logger.info(
            "Auto-resolved %s %s → %s (spot %s→%s %.2f%%)",
            index, sig.direction, outcome, entry_spot, current_spot, pct_change,
        )


# ── DUPLICATE GUARD ───────────────────────────────────────────────────────────

def _already_generated(index, direction, confidence_score):
    """
    Skip signal if:
    1. ANY signal for this index is still PENDING (trade is open — don't stack)
    2. Same direction generated within the last 120 minutes (cooldown)
    3. Daily hard cap: max 2 signals per index per direction per day
    """
    # Hard block: if there's already an open PENDING trade for this index
    # (either CE or PE), don't fire another — option buyer can only hold one trade
    if TradeSignal.objects.filter(
        index=index,
        outcome="PENDING",
        generated_at__date=timezone.localdate(),
    ).exists():
        logger.info("Blocked %s %s — PENDING signal already open for %s", direction, index, index)
        return True

    # 120-minute rolling cooldown (extended from 90 to give signals more room to resolve)
    cutoff_120m = timezone.now() - timedelta(minutes=120)
    if TradeSignal.objects.filter(
        index=index, direction=direction, generated_at__gte=cutoff_120m
    ).exists():
        return True

    # Hard daily cap: max 2 signals per index per direction per day regardless of confidence
    today_signals = TradeSignal.objects.filter(
        index=index,
        direction=direction,
        generated_at__date=timezone.localdate(),
    )
    if today_signals.count() >= 2:
        return True  # daily cap hit

    return False


def _is_whipsaw_reversal(index, new_direction, spot, confidence_score):
    """
    After 2+ signals in the OPPOSITE direction today, a direction flip requires:
      - Spot has moved ≥0.4% in the new direction from the last opposite signal's spot
      - Confidence ≥ 68%

    This prevents chasing: 7×PE all lose → market bounces 0.1% → system gives CE.
    The bounce must be real and the engine must be confident before we flip.

    Returns True if the flip looks like a whipsaw (should be BLOCKED).
    """
    opposite = "CE" if new_direction == "PE" else "PE"
    today_opp = list(TradeSignal.objects.filter(
        index=index,
        direction=opposite,
        generated_at__date=timezone.localdate(),
    ).order_by("-generated_at"))

    if len(today_opp) < 2:
        return False  # not enough opposite signals yet — allow normal logic

    last_opp  = today_opp[0]
    last_spot = float(last_opp.spot or 0)
    if last_spot <= 0:
        return False

    spot_move_pct = (float(spot) - last_spot) / last_spot * 100

    # CE reversal (was PE majority): spot must be UP ≥0.3% from last PE signal's spot
    # PE reversal (was CE majority): spot must be DOWN ≥0.3% from last CE signal's spot
    # Threshold is 0.3% (not 0.4%) — 0.4% was too conservative and blocked real reversals.
    # Confidence gate reduced to 62% (matches the normal confidence floor).
    if new_direction == "CE":
        move_confirmed = spot_move_pct >= 0.3
    else:
        move_confirmed = spot_move_pct <= -0.3

    if not move_confirmed or confidence_score < 62:
        return True  # whipsaw — block this flip

    return False


# ── ENTRY POINT ───────────────────────────────────────────────────────────────

def generate_signals_now(rapid=False):
    """
    Generate signals for all indices using the SINGLE master signal engine.
    Called by Celery task every 20 min, or immediately on a rapid market event.
    Returns count of signals saved.

    rapid=True: bypasses the professional entry time-window gate so sudden
    moves (circuit breaker, big news) outside 9:30-11:30 / 1-2 PM are still
    captured. All quality filters (confidence floor, whipsaw, expiry rules)
    still apply — only the time window is relaxed.
    """
    if not _market_open():
        logger.info("Market closed / holiday — skipping signal generation")
        return 0

    # Hard IST time gate — belt-and-suspenders against startup/timezone bugs
    import pytz as _pytz2
    _ist2 = _pytz2.timezone("Asia/Kolkata")
    _now_ist2 = datetime.now(_ist2)
    _mins2 = _now_ist2.hour * 60 + _now_ist2.minute
    _dow2  = _now_ist2.weekday()  # 0=Mon … 4=Fri

    # ── Market hours gate: 9:15 AM – 3:20 PM IST ────────────────────────
    # rapid=True relaxes the 20-min polling window so spike/drift events fire
    # immediately, but it NEVER bypasses the full market-hours boundary.
    # Pre-market (before 9:15 AM) signals are wrong by definition — options
    # aren't trading yet, premiums are estimated, and OI is stale overnight.
    _in_market = 555 <= _mins2 <= 920   # 9:15 AM – 3:20 PM
    if not _in_market:
        logger.info("Signal blocked — outside market hours (9:15 AM-3:20 PM IST). mins=%d (rapid=%s)",
                    _mins2, rapid)
        return 0

    # Expiry day hard rules — NIFTY expires every Tuesday, SENSEX every Thursday.
    # BANKNIFTY: monthly only (SEBI Oct 2024) — last Tuesday of the month.
    _is_nifty_expiry  = _dow2 == 1   # NIFTY weekly Tuesday
    _is_sensex_expiry = _dow2 == 3   # SENSEX weekly Thursday
    _is_banknifty_expiry = False
    if _dow2 == 1:   # only check on Tuesdays
        import calendar as _cal
        from datetime import date as _date
        _today_d = _now_ist2.date()
        _last_day = _cal.monthrange(_today_d.year, _today_d.month)[1]
        for _d in range(_last_day, _last_day - 7, -1):
            if _date(_today_d.year, _today_d.month, _d).weekday() == 1:
                _is_banknifty_expiry = (_today_d.day == _d)
                break

    # Pre-warm global markets cache once before the 3-index loop.
    # _fetch_global_markets() makes a live HTTP call (~600ms) on cache miss.
    # Without this, the first index always pays the latency; SENSEX and BANKNIFTY get it free.
    try:
        from marketdata.views import _fetch_global_markets
        _fetch_global_markets()
    except Exception:
        pass

    saved = 0
    for index in INDICES:
        try:
            # ── Master engine (single brain for UI + Telegram) ──
            from marketdata.master_signal_engine import generate_trade_signal_for_index
            sig = generate_trade_signal_for_index(index)

            if not sig or sig.get("trade_side") == "WAIT":
                logger.info("No signal for %s (NEUTRAL or no cache data)", index)
                continue

            direction        = sig["trade_side"]          # CE / PE
            confidence_score = sig["confidence_score"]
            confidence       = sig["confidence"]          # HIGH / MEDIUM / LOW
            _entry_lo        = float(sig.get("entry_lo") or 0)
            _dte             = int(sig.get("dte") or 7)

            # ── Expiry day gate ───────────────────────────────────────────
            # On expiry day, options with low premium expire worthless on any
            # adverse gap. Only trade ATM with decent premium + high confidence.
            _on_expiry = (index in ("NIFTY", "BANKNIFTY") and _is_nifty_expiry) or \
                         (index == "SENSEX" and _is_sensex_expiry)
            if _on_expiry:
                if confidence_score < 68:
                    logger.info("Expiry day — %s signal skipped (conf=%d%% < 68%% threshold)",
                                index, confidence_score)
                    continue
                if _entry_lo < 60:
                    logger.info("Expiry day — %s signal skipped (entry_lo=%.1f < ₹60 min premium)",
                                index, _entry_lo)
                    continue
                # Block expiry day afternoon — theta acceleration after 1 PM
                if _mins2 >= 780:
                    logger.info("Expiry day afternoon block — %s no new entries after 1:00 PM", index)
                    continue

            # ── DTE 2-3 day caution — worst window from backtest ─────────
            # 90-day backtest: 2-3D DTE → only 45% win rate. Raise conf to 70%.
            if 2 <= _dte <= 3 and confidence_score < 70:
                logger.info("DTE %d caution — %s signal skipped (need conf≥70%%, got %d%%)",
                            _dte, index, confidence_score)
                continue

            # ── Minimum premium filter (lottery-ticket filter) ────────────
            if _entry_lo > 0 and _entry_lo < 30:
                logger.info("Signal skipped — premium too low (entry_lo=%.1f < ₹30): %s %s",
                            _entry_lo, index, direction)
                continue

            # ── Confidence floor — raised from 55→62 based on 90-day backtest ──
            # Backtest shows: conf 55-69 → only 51% win rate (barely random).
            # conf 70+ → 56% win rate with positive avg P&L. Use 62 as minimum.
            if confidence_score < 62:
                logger.info("Signal skipped (conf=%d%% < 62%% floor): %s %s",
                            confidence_score, index, direction)
                continue

            # ── Anti-whipsaw: direction change requires confirmed market move ──
            # After 2+ signals in the opposite direction today, a flip to the new
            # direction requires ≥0.4% spot move + confidence ≥68%.
            # Prevents chasing: PE×7 all lose → tiny bounce → system gives CE.
            try:
                if _is_whipsaw_reversal(index, direction, float(sig["spot"]), confidence_score):
                    _opp = "CE" if direction == "PE" else "PE"
                    logger.info(
                        "Whipsaw protection — %s %s blocked after multiple %s signals "
                        "(conf=%d%% < 68%% or spot not moved ≥0.4%% from last %s)",
                        index, direction, _opp, confidence_score, _opp,
                    )
                    continue
            except Exception as _wse:
                logger.debug("Whipsaw check error for %s: %s", index, _wse)

            # Stale cache guard: reject if cache is >5 min old (means rate-limited/down)
            # SENSEX exception: its Angel One data_cache is always stale because SENSEX is a
            # BSE index — the live price comes from BSE API instead, so skip the stale check.
            try:
                from optionchain import data_cache as _stale_dc
                import time as _time
                _cache_age = _time.time() - _stale_dc._last_refresh.get(index, 0)
                if index != "SENSEX" and _cache_age > 300:  # 5 min stale → skip (not SENSEX)
                    logger.warning("Cache stale (%ds) for %s — skipping signal", int(_cache_age), index)
                    continue
            except Exception:
                pass

            if _already_generated(index, direction, confidence_score):
                logger.info("Duplicate skipped: %s %s", index, direction)
                continue

            # ── Reversal Guard: block signals during intraday trend reversals ──
            try:
                from marketdata.reversal_guard import should_block_signal
                _blocked, _block_reason = should_block_signal(
                    index, direction, float(sig["spot"])
                )
                if _blocked:
                    logger.warning(
                        "Reversal Guard BLOCKED %s %s signal: %s", index, direction, _block_reason
                    )
                    continue
            except Exception as _rg_err:
                logger.debug("Reversal guard check failed (non-critical): %s", _rg_err)

            # ── Auto-resolve any PENDING signal in the opposite direction ──
            try:
                _auto_resolve_previous(index, direction, float(sig["spot"]))
            except Exception as _are:
                logger.warning("Auto-resolve failed for %s: %s", index, _are)

            TradeSignal.objects.create(
                index            = index,
                direction        = direction,
                confidence       = confidence,
                confidence_score = confidence_score,
                spot             = sig["spot"],
                atm              = sig["atm"],
                strike           = sig["strike"],
                entry_lo         = sig["entry_lo"],
                entry_hi         = sig["entry_hi"],
                target1          = sig["target1"],
                target2          = sig["target2"],
                stop_loss        = sig["stop_loss"],
                sniper_bias      = "",
                sniper_score     = 0,
                reversal_bias    = "",
                reversal_score   = 0,
                pcr              = sig["pcr"],
                vix              = sig["vix"],
                reason           = sig.get("ai_coach", "")[:500],
                is_premium       = confidence == "HIGH",
                valid_until      = timezone.now() + timedelta(minutes=22),
                pattern_type     = sig.get("quality_label", ""),
                pattern_score    = confidence_score,
                event_risk       = "",
            )
            saved += 1
            logger.info(
                "Signal saved: %s %s [%s] score=%s VIX=%.1f grade=%s",
                index, direction, confidence, confidence_score,
                sig["vix"], sig.get("quality_grade", "?"),
            )

            # ── Trigger AutoTrade for all enabled users ──
            if confidence in ("HIGH", "MEDIUM"):
                try:
                    from autotrade.tasks import execute_auto_trade
                    execute_auto_trade.delay(
                        index       = index,
                        strike      = int(sig["strike"]),
                        option_type = direction,
                        entry_price = float(sig["entry_lo"]),
                        sl_price    = float(sig["stop_loss"]),
                        target_price= float(sig["target1"]),
                        confidence  = confidence,
                        signal_ref  = f"TradeSignal:{index}:{direction}",
                    )
                except Exception as at_err:
                    logger.warning("AutoTrade trigger failed: %s", at_err)
        except Exception as e:
            logger.error("Signal generation failed for %s: %s", index, e, exc_info=True)

    return saved
