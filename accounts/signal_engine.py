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
from datetime import datetime, timedelta

from django.utils import timezone

from .models import TradeSignal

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
    Returns True only when NSE market is actively tradeable:
    Mon–Fri, non-holiday, 9:30 AM – 3:15 PM IST.

    9:15–9:30 is deliberately excluded — the opening auction and algo robots
    cause erratic OI prints that make PCR unreliable.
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
    return 570 <= mins <= 915                       # 9:30 AM – 3:15 PM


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
                            "Market open — signals refresh every 20 min")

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


def _status_dict(status, is_open, pct, next_open, reason):
    return {
        "status": status,
        "is_open": is_open,
        "session_pct": pct,
        "next_open": next_open,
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
            "NIFTY":     "^NSEI",
            "BANKNIFTY": "^NSEBANK",
            "SENSEX":    "^BSESN",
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
    """Returns (spot, atm, pcr, avg_iv, max_pain, call_oi_wall, put_oi_wall)."""
    try:
        from optionchain.services import fetch_option_chain
        option_data, spot, _, pcr, max_pain, _, _ = fetch_option_chain(index=index)

        step = STEP.get(index, 50)
        atm  = round(spot / step) * step

        # Average IV at ATM ± 1 strike
        atm_rows = [r for r in option_data if abs(r["strikePrice"] - atm) <= step]
        avg_iv   = 0.0
        if atm_rows:
            ivs    = [r.get("call_iv", 0) + r.get("put_iv", 0) for r in atm_rows]
            avg_iv = round(sum(ivs) / (2 * len(atm_rows)), 2)

        # OI walls (max OI strike for calls and puts)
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


# ── DUPLICATE GUARD ───────────────────────────────────────────────────────────

def _already_generated(index, direction, confidence_score):
    """Skip if same direction+score appeared in the last 22 min (one cycle)."""
    cutoff = timezone.now() - timedelta(minutes=22)
    return TradeSignal.objects.filter(
        index=index,
        direction=direction,
        confidence_score=confidence_score,
        generated_at__gte=cutoff,
    ).exists()


# ── ENTRY POINT ───────────────────────────────────────────────────────────────

def generate_signals_now():
    """
    Generate signals for all three indices and persist to DB.
    Called by Celery task every 20 min.
    Returns count of signals saved.
    """
    if not _market_open():
        logger.info("Market closed / holiday — skipping signal generation")
        return 0

    saved = 0
    for index in INDICES:
        try:
            data = _compute_signal(index)
            if not data:
                logger.info(f"No signal for {index} (WAIT or VIX block)")
                continue

            if _already_generated(index, data["direction"], data["confidence_score"]):
                logger.info(f"Duplicate skipped: {index} {data['direction']}")
                continue

            TradeSignal.objects.create(**data)
            saved += 1
            logger.info(
                f"Signal saved: {index} {data['direction']} [{data['confidence']}] "
                f"score={data['confidence_score']} VIX={data['vix']:.1f}"
            )
        except Exception as e:
            logger.error(f"Signal generation failed for {index}: {e}")

    return saved
