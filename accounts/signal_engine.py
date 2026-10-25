"""
DEPRECATED — accounts/signal_engine.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DO NOT ADD NEW FEATURES HERE. This module is frozen.

Migration path:
  - New signal logic → marketdata/signal_engine_v2.py (master engine)
  - New market data  → marketdata/services/ai_provider.py
  - New indicators   → marketdata/indicators.py

This file is kept because:
  1. accounts/views.py imports _compute_signal, _get_sniper_bias, _get_option_chain_data
  2. tests/test_signal_consensus.py + test_market_hours.py import INDICES, STEP, _market_open
  3. Removing it would break both test suite and one legacy view path

TODO (GA-12 follow-up): migrate accounts/views.py caller (~line 773) to use
  marketdata.signal_engine or accounts.signal_engine_v2 and remove this file.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Original docstring:
TradeAssist Signal Engine v2.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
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

from django.db import transaction
from django.utils import timezone

from .models import TradeSignal

warnings.warn(
    "accounts/signal_engine is deprecated. Use marketdata.signal_engine.compute_signal instead.",
    DeprecationWarning,
    stacklevel=2,
)

logger = logging.getLogger(__name__)

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]
STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}

# Allow the opening auction and first 15 minutes of continuous trading to
# settle before creating a directional option signal.
SIGNAL_START_MINUTE = 570  # 9:30 AM IST
SIGNAL_END_MINUTE = 920     # 3:20 PM IST

# ── MARKET HOURS ─────────────────────────────────────────────────────────────


def _india_holidays():
    """NSE trading holidays {date: name} — the canonical exchange calendar
    (marketdata.holidays, also used by the order gates).

    It used ``holidays.India(state="MH")`` — Maharashtra *public* holidays,
    not the NSE calendar: on 15 Oct 2026 it said "Dussehra" (NSE: 20 Oct), so
    the main engine logged "Market closed / holiday — skipping signal
    generation" all session and the Signal Log filed the day as non-trading.
    It also missed NSE holidays (20 Oct, 10 Nov, 24 Nov 2026).
    """
    try:
        from marketdata.holidays import get_holidays

        return get_holidays()
    except Exception:
        return {}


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

    if now_ist.weekday() >= 5:  # Saturday=5, Sunday=6
        return False

    india_hols = _india_holidays()
    if now_ist.date() in india_hols:
        return False

    mins = now_ist.hour * 60 + now_ist.minute
    return 540 <= mins <= 915  # 9:00 AM – 3:15 PM


def _signal_time_window_open(now_ist):
    """Return whether *now_ist* is inside the signal-generation window."""
    mins = now_ist.hour * 60 + now_ist.minute
    return SIGNAL_START_MINUTE <= mins <= SIGNAL_END_MINUTE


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
    weekday = now_ist.weekday()  # 0=Mon … 6=Sun
    mins = now_ist.hour * 60 + now_ist.minute

    india_hols = _india_holidays()

    # ── Weekend ──
    if weekday == 5:  # Saturday
        next_day = today + timedelta(days=2)
        return _status_dict(
            "WEEKEND",
            False,
            0,
            f"NSE opens Monday {_fmt_date(next_day)} at 9:30 AM IST",
            "Market closed — Saturday",
        )

    if weekday == 6:  # Sunday
        next_day = today + timedelta(days=1)
        return _status_dict(
            "WEEKEND",
            False,
            0,
            f"NSE opens Monday {_fmt_date(next_day)} at 9:30 AM IST",
            "Market closed — Sunday",
        )

    # ── Public holiday ──
    if today in india_hols:
        holiday_name = india_hols.get(today, "NSE Holiday")
        # Find next trading day
        nd = today + timedelta(days=1)
        while nd.weekday() >= 5 or nd in india_hols:
            nd += timedelta(days=1)
        return _status_dict(
            "HOLIDAY",
            False,
            0,
            f"NSE opens {_fmt_date(nd)} at 9:30 AM IST",
            f"Market closed — {holiday_name}",
        )

    # ── Pre-market (before 9:00 AM) ──
    if mins < 540:  # before 9:00 AM
        return _status_dict(
            "PRE_MARKET",
            False,
            0,
            f"Opens today at 9:00 AM IST",
            "Pre-market — signals start at 9:00 AM",
        )

    # ── Market open ──
    OPEN_MINS = 540  # 9:00 AM
    CLOSE_MINS = 915  # 3:15 PM
    SESSION_LEN = CLOSE_MINS - OPEN_MINS  # 345 min

    if OPEN_MINS <= mins <= CLOSE_MINS:
        elapsed = mins - OPEN_MINS
        pct = round(min(100, elapsed / SESSION_LEN * 100), 1)
        return _status_dict(
            "OPEN",
            True,
            pct,
            "3:15 PM IST",
            "Market open — signals refresh every 20 min",
            close_time="3:15 PM IST",
        )

    # ── Closing auction (3:15–3:30 — signals suppressed) ──
    if 915 < mins <= 930:
        return _status_dict(
            "CLOSING_AUCTION",
            False,
            100,
            "Tomorrow 9:30 AM IST",
            "Closing auction — avoid new entries, exit existing positions",
        )

    # ── Post-market (after 3:30 PM) ──
    nd = today + timedelta(days=1)
    while nd.weekday() >= 5 or nd in india_hols:
        nd += timedelta(days=1)
    return _status_dict(
        "POST_MARKET",
        False,
        100,
        f"Tomorrow {_fmt_date(nd)} at 9:30 AM IST",
        "Market closed for the day — review today's signal performance",
    )


def _status_dict(status, is_open, pct, next_open, reason, close_time=None):
    return {
        "status": status,
        "is_open": is_open,
        "session_pct": pct,
        "next_open": next_open,
        "close_time": close_time,
        "reason": reason,
        "vix_warning": False,  # set by caller if needed
    }


def _fmt_date(d):
    return d.strftime("%-d %b")  # e.g. "26 Jan"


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
            "NIFTY": "^NSEI",
            "SENSEX": "^BSESN",
        }
        ticker = ticker_map.get(index, "^NSEI")

        df = yf.download(
            ticker,
            period="5d",
            interval="15m",
            progress=False,
            auto_adjust=True,
            timeout=10,
        )

        if df is None or len(df) < 15:
            return _neutral_indicators()

        close = df["Close"].dropna()
        if len(close) < 15:
            return _neutral_indicators()

        # ── RSI-14 ──
        delta = close.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss.replace(0, float("nan"))
        rsi = (100 - (100 / (1 + rs))).iloc[-1]
        rsi = round(float(rsi), 1) if not (rsi != rsi) else 50.0  # NaN guard

        # ── EMAs ──
        ema5 = float(close.ewm(span=5, adjust=False).mean().iloc[-1])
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
            "rsi": rsi,
            "ema_aligned": ema_aligned,
            "trend": trend,
            "ema5": round(ema5, 2),
            "ema13": round(ema13, 2),
            "ema21": round(ema21, 2),
        }

    except Exception as e:
        logger.debug(f"Technical indicators skipped for {index}: {e}")
        return _neutral_indicators()


def _neutral_indicators():
    return {
        "rsi": 50.0,
        "ema_aligned": "NEUTRAL",
        "trend": "NEUTRAL",
        "ema5": 0,
        "ema13": 0,
        "ema21": 0,
    }


# ── VIX ZONE ANALYSIS ────────────────────────────────────────────────────────


def _get_vix_zone(vix):
    """
    Returns (zone_name, point_adjustment, option_style_advice).

    Option buyers want LOW IV (cheap premiums).
    High VIX = expensive premiums = lower reward probability for buyers.
    """
    if vix <= 0 or vix != vix:  # zero or NaN
        return "UNKNOWN", 0, "normal"
    if vix > 30:
        return "EXTREME_FEAR", -15, "avoid"  # premiums 2× too expensive
    if vix > 22:
        return "HIGH_FEAR", -10, "reduce"  # go ATM only, tighten SL
    if vix > 17:
        return "ELEVATED", -5, "caution"  # normal OTM risky
    if vix < 11:
        return "TOO_CALM", +3, "trend"  # very low vol, trend following
    if vix < 14:
        return "IDEAL", +5, "buy"  # sweet spot for option buyers
    return "NORMAL", 0, "normal"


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

    if 570 <= mins < 600:
        return 0, "OPENING"  # 9:30–10:00
    elif 600 <= mins < 690:
        return +8, "MORNING_TREND"  # 10:00–11:30 ← best
    elif 690 <= mins < 810:
        return 0, "MIDDAY"  # 11:30–1:30
    elif 810 <= mins < 885:
        return +5, "AFTERNOON_TREND"  # 1:30–2:45 ← good
    elif 885 <= mins < 930:
        return -8, "CLOSING"  # 2:45–3:30 ← avoid
    else:
        return 0, "OUTSIDE_HOURS"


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
        # Freshness gate: a stale chain snapshot carries the WRONG spot
        # (pre-open snapshots report spot = previous close). 2026-07-03 every
        # signal was priced off a frozen morning snapshot — never again.
        _age = data_cache.get_age(index)
        if dc and _age > 180:
            logger.warning(
                "%s option chain cache is %.0fs stale (spot %.1f) — "
                "skipping cache, using live fetch",
                index,
                _age,
                float(dc.get("spot") or 0),
            )
            dc = None
        if dc and dc.get("chain") and dc.get("spot"):
            spot = float(dc["spot"])
            pcr = float(dc.get("pcr", 1.0))
            max_pain = float(dc.get("max_pain", 0) or 0)
            step = STEP.get(index, 50)
            atm = round(spot / step) * step
            chain = dc["chain"]
            atm_row = chain.get(atm, chain.get(atm + step, chain.get(atm - step, {})))
            avg_iv = float(atm_row.get("ce_iv") or dc.get("atm_iv") or 18.0)
            call_wall = float(dc.get("ce_wall") or atm + step * 4)
            put_wall = float(dc.get("pe_wall") or atm - step * 4)
            return spot, atm, pcr, avg_iv, max_pain, call_wall, put_wall
    except Exception as e:
        logger.debug(f"data_cache read failed for {index}: {e}")

    # Fallback — direct fetch (may hit Angel One rate limit, use sparingly)
    try:
        from optionchain.services import _build_synthetic_chain, _expiry_list

        option_data, spot, _, pcr, max_pain, _, _ = _build_synthetic_chain(
            index, _expiry_list(index)[0]
        )
        step = STEP.get(index, 50)
        atm = round(spot / step) * step
        atm_rows = [r for r in option_data if abs(r["strikePrice"] - atm) <= step]
        avg_iv = 0.0
        if atm_rows:
            ivs = [r.get("call_iv", 0) + r.get("put_iv", 0) for r in atm_rows]
            avg_iv = round(sum(ivs) / (2 * len(atm_rows)), 2)
        if option_data:
            call_wall = max(option_data, key=lambda r: r.get("call_oi", 0))[
                "strikePrice"
            ]
            put_wall = max(option_data, key=lambda r: r.get("put_oi", 0))["strikePrice"]
        else:
            call_wall = put_wall = atm
        return spot, atm, pcr, avg_iv, float(max_pain), call_wall, put_wall
    except Exception as e:
        logger.debug(f"Option chain fetch failed for {index}: {e}")
        return 0.0, 0, 1.0, 18.0, 0.0, 0.0, 0.0


def _get_reversal_bias(index):
    return "NEUTRAL", 0.0


# ── MAIN SIGNAL COMPUTATION ───────────────────────────────────────────────────


# Pre-existing news adjustment inputs. These are NOT new thresholds: they are
# the same values the removed veto branches used, kept here so the disagreement
# can still be reported and so a reader can see exactly where the advisory
# boundary sits.
NEWS_OPPOSES_CE_MAX = 25   # CE + news score below this = "strong opposition"
NEWS_OPPOSES_PE_MIN = 75   # PE + news score above this = "strong opposition"
NEWS_ADJ_STEP = 7          # ±1 point per this many news-score points
NEWS_ADJ_MAX = 8           # hard bound on the adjustment, pre-existing


def _news_adjustment(direction, news_score):
    """Return ``(points, opposes)`` for the news-sentiment adjustment.

    `points` is the pre-existing bounded score adjustment: news aligned with the
    signal is a bonus, opposing news is a penalty, capped at ±NEWS_ADJ_MAX.

    `opposes` reports whether the news score is past the strong-disagreement
    boundary. It is ADVISORY INFORMATION ONLY. It used to be a hard veto that
    discarded the entire consensus signal, which gave a single aggregate,
    duplicate-sensitive 0-100 input veto authority over a 7-component
    consensus that had already cleared its own VIX, expiry, whipsaw, OI-wall
    and confidence gates. The disagreement is already expressed quantitatively
    by `points` and in the operator log, so it must never again suppress the
    signal. No threshold, weight or rule is changed by this function.
    """
    try:
        news_score = float(news_score)
    except (TypeError, ValueError):
        return 0, False

    if direction == "CE":
        points = int((news_score - 50) / NEWS_ADJ_STEP)
        opposes = news_score < NEWS_OPPOSES_CE_MAX
    elif direction == "PE":
        points = int((50 - news_score) / NEWS_ADJ_STEP)
        opposes = news_score > NEWS_OPPOSES_PE_MIN
    else:
        return 0, False

    return max(-NEWS_ADJ_MAX, min(NEWS_ADJ_MAX, points)), opposes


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
    spot, atm, pcr, avg_iv, max_pain, call_wall, put_wall = _get_option_chain_data(
        index
    )
    reversal_bias, reversal_score = _get_reversal_bias(index)
    tech = _get_technical_indicators(index)

    if spot <= 0 or atm <= 0:
        return None

    step = STEP.get(index, 50)
    rsi = tech.get("rsi", 50.0)
    ema = tech.get("ema_aligned", "NEUTRAL")

    # ── 1. Sniper OI score (0–25 pts) ──
    sniper_pts = 0
    sniper_direction = "WAIT"
    if sniper_bias == "Bullish":
        sniper_pts = min(int(sniper_score * 0.625), 25)  # scale 0–40 → 0–25
        sniper_direction = "CE"
    elif sniper_bias == "Bearish":
        sniper_pts = min(int(sniper_score * 0.625), 25)
        sniper_direction = "PE"

    # ── 2. Reversal PRI score (0–20 pts) ──
    reversal_pts = 0
    reversal_direction = "WAIT"
    if reversal_bias in ("BUY_CE", "Bullish"):
        reversal_pts = min(int(reversal_score * 20), 20)  # PRI 0–1 → 0–20
        reversal_direction = "CE"
    elif reversal_bias in ("BUY_PE", "Bearish"):
        reversal_pts = min(int(reversal_score * 20), 20)
        reversal_direction = "PE"

    # ── 3. PCR interpretation (0–15 pts) ──
    # Extreme PCR values = more confident (institutional positioning)
    pcr_pts = 0
    pcr_direction = "WAIT"
    if pcr >= 1.5:
        pcr_pts = 15
        pcr_direction = "CE"  # extreme bullish — huge put hedging
    elif pcr >= 1.2:
        pcr_pts = 12
        pcr_direction = "CE"
    elif pcr >= 1.0:
        pcr_pts = 8
        pcr_direction = "CE"
    elif pcr <= 0.6:
        pcr_pts = 15
        pcr_direction = "PE"  # extreme bearish — naked calls dominate
    elif pcr <= 0.8:
        pcr_pts = 12
        pcr_direction = "PE"
    else:
        pcr_pts = 5
        pcr_direction = "PE" if pcr < 0.9 else "CE"

    # ── 4. RSI-14 zone (0–15 pts) ──
    rsi_pts = 0
    rsi_direction = "WAIT"
    if rsi <= 25:
        rsi_pts = 15
        rsi_direction = "CE"  # deeply oversold
    elif rsi <= 35:
        rsi_pts = 12
        rsi_direction = "CE"  # oversold
    elif rsi <= 45:
        rsi_pts = 8
        rsi_direction = "CE"  # below midline → potential bounce
    elif rsi >= 75:
        rsi_pts = 15
        rsi_direction = "PE"  # deeply overbought
    elif rsi >= 65:
        rsi_pts = 12
        rsi_direction = "PE"  # overbought
    elif rsi >= 55:
        rsi_pts = 8
        rsi_direction = "PE"  # above midline → potential fade
    else:
        rsi_pts = 3
        rsi_direction = "WAIT"  # neutral zone

    # ── 5. EMA 5/13/21 alignment (0–10 pts) ──
    ema_pts = 0
    ema_direction = "WAIT"
    if ema == "BULLISH":
        ema_pts = 10
        ema_direction = "CE"
    elif ema == "BEARISH":
        ema_pts = 10
        ema_direction = "PE"
    else:
        ema_pts = 3
        ema_direction = "WAIT"  # mixed — small bonus for neutral

    # ── Vote aggregation ──
    votes = {"CE": 0, "PE": 0}
    for pts, direction in [
        (sniper_pts, sniper_direction),
        (reversal_pts, reversal_direction),
        (pcr_pts, pcr_direction),
        (rsi_pts, rsi_direction),
        (ema_pts, ema_direction),
    ]:
        if direction in ("CE", "PE"):
            votes[direction] += pts

    raw_score = max(votes["CE"], votes["PE"])
    direction = "CE" if votes["CE"] >= votes["PE"] else "PE"

    # ── Sideways detection: if CE/PE vote margin < 20 pts, market is ranging ──
    _vote_margin = abs(votes["CE"] - votes["PE"])
    if _vote_margin < 20 and raw_score > 0:
        logger.info(
            "%s SIDEWAYS detected: CE=%s PE=%s margin=%s — skipping signal",
            index,
            votes["CE"],
            votes["PE"],
            _vote_margin,
        )
        return None  # conflicting signals → no trade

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
            _master_dir = _master_signal.get(
                "direction_bias", ""
            )  # BULLISH/BEARISH/NEUTRAL
            _master_ce_pe = _master_signal.get("direction", "")  # CE/PE/WAIT
            if _master_ce_pe in ("CE", "PE") and direction in ("CE", "PE"):
                if _master_ce_pe != direction:
                    # Engines disagree — trust master (it uses more data sources).
                    # Halve the vote score to reflect uncertainty.
                    raw_score = raw_score // 2
                    direction = _master_ce_pe
                    logger.info(
                        "%s signal_engine overridden by master: %s → %s",
                        index,
                        "CE" if direction == "PE" else "PE",
                        direction,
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
    event_label = event_info.get("label", "")
    event_title = event_info.get("title", "")

    # ── 9. News Sentiment Score adjustment (±8 pts) ──
    news_adj = 0
    news_score = 50  # neutral default
    news_label = "NEUTRAL"
    try:
        from marketdata.news_engine import (
            get_news_sentiment_score,
            get_news_intelligence,
        )

        news_score = get_news_sentiment_score()
        _bundle = get_news_intelligence()
        news_label = _bundle.get("sentiment", {}).get("label", "NEUTRAL")
        news_adj, news_opposes = _news_adjustment(direction, news_score)
        if news_opposes:
            logger.info(
                "%s %s signal — strong opposing news sentiment (%d); "
                "advisory only, %+d pt penalty applied (no veto)",
                index,
                direction,
                news_score,
                news_adj,
            )
    except Exception:
        pass

    # ── OI Wall proximity penalty ──
    # Call writers at the nearest resistance = cap on upside (bad for CE buyers).
    # Put writers at the nearest support   = floor support (bad for PE buyers).
    # Penalty is applied BEFORE final score so it can demote or block the signal.
    oi_wall_penalty = 0
    oi_wall_note = ""
    if direction == "CE" and call_wall > 0 and step > 0:
        wall_dist_steps = (call_wall - spot) / step  # steps from spot to call wall
        if wall_dist_steps <= 1.0:
            oi_wall_penalty = (
                50  # wall at/below ATM — near-certain cap → usually blocks CE
            )
            oi_wall_note = "OI_WALL_CRITICAL"
        elif wall_dist_steps <= 2.0:
            oi_wall_penalty = (
                35  # wall 1-2 steps — strong resistance (demotes A+ → B/C)
            )
            oi_wall_note = "OI_WALL_NEAR"
        elif wall_dist_steps <= 3.5:
            oi_wall_penalty = 15  # wall 2-3.5 steps — moderate resistance
            oi_wall_note = "OI_WALL_MODERATE"
        if oi_wall_penalty:
            logger.info(
                "%s CE signal: call wall ₹%s is %.1f steps from spot ₹%.0f — oi_wall_penalty=-%d",
                index,
                call_wall,
                wall_dist_steps,
                spot,
                oi_wall_penalty,
            )
    elif direction == "PE" and put_wall > 0 and step > 0:
        wall_dist_steps = (spot - put_wall) / step  # steps from put wall to spot
        if wall_dist_steps <= 1.0:
            oi_wall_penalty = 50  # put wall right below spot — strong support floor
            oi_wall_note = "OI_WALL_CRITICAL"
        elif wall_dist_steps <= 2.0:
            oi_wall_penalty = 35
            oi_wall_note = "OI_WALL_NEAR"
        elif wall_dist_steps <= 3.5:
            oi_wall_penalty = 15
            oi_wall_note = "OI_WALL_MODERATE"
        if oi_wall_penalty:
            logger.info(
                "%s PE signal: put wall ₹%s is %.1f steps from spot ₹%.0f — oi_wall_penalty=-%d",
                index,
                put_wall,
                wall_dist_steps,
                spot,
                oi_wall_penalty,
            )

    # ── Final confidence score ──
    confidence_score = max(
        0,
        min(
            100,
            raw_score + vix_adj + time_adj - event_penalty + news_adj - oi_wall_penalty,
        ),
    )

    if direction == "WAIT" or confidence_score < 18:
        return None  # don't generate low-quality signals

    # A+/A/B/C/D grading (mapped to HIGH/MEDIUM/LOW for backwards compat)
    if confidence_score >= 80:
        confidence = "HIGH"
        quality_grade = "A+"
    elif confidence_score >= 68:
        confidence = "HIGH"
        quality_grade = "A"
    elif confidence_score >= 55:
        confidence = "MEDIUM"
        quality_grade = "B"
    elif confidence_score >= 38:
        confidence = "MEDIUM"
        quality_grade = "C"
    else:
        confidence = "LOW"
        quality_grade = "D"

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
    sigma = max(0.10, min(0.80, sigma))  # clamp to realistic range

    import math
    from datetime import date as _date
    from optionchain.services import _next_expiry

    next_exp = _next_expiry(index)
    today = _date.today()
    is_expiry_day = next_exp == today
    dte_days = (next_exp - today).days

    if is_expiry_day:
        from datetime import datetime as _dt

        now = _dt.now()
        close = now.replace(hour=15, minute=15, second=0, microsecond=0)
        T = max(5, int((close - now).total_seconds() / 60)) / (365 * 24 * 60)
    else:
        T = max(1, dte_days) / 365

    # IV skew correction: near-expiry OTM options trade above the flat VIX estimate.
    # Without this, BS consistently underprices by 20-40%.
    if dte_days <= 2:
        sigma = min(0.80, sigma * 1.30)  # 30% uplift — expiry week skew
    elif dte_days <= 5:
        sigma = min(0.80, sigma * 1.15)  # 15% uplift — near-expiry skew

    try:
        from optionchain.services import _bs_price

        ce_p, pe_p, _ = _bs_price(spot, strike, T, 0.065, sigma)
        premium = max(5.0, round(ce_p if direction == "CE" else pe_p, 1))
    except Exception:
        premium = max(10.0, round(sigma * spot * 0.04, 0))

    # ── SL / Target ratios — DTE-first sizing for intraday option buyers
    # T1 at 15-20% is achievable with a 30-50pt NIFTY move (0.15-0.25%)
    if vix_advice == "reduce":
        sl_mult, t1_mult, t2_mult = 0.85, 1.18, 1.32  # high VIX: 15% SL, 18% T1
    elif vix_advice == "caution":
        sl_mult, t1_mult, t2_mult = 0.85, 1.20, 1.36  # moderate VIX
    elif vix_advice == "buy":
        sl_mult, t1_mult, t2_mult = 0.88, 1.15, 1.28  # low VIX: tighter SL, quick T1
    else:
        sl_mult, t1_mult, t2_mult = 0.85, 1.18, 1.32  # standard

    entry_lo = round(premium * 0.96, 1)
    entry_hi = round(premium * 1.04, 1)
    target1 = round(premium * t1_mult, 1)
    target2 = round(premium * t2_mult, 1)
    stop_loss = round(premium * sl_mult, 0)

    # ── Reason text (full explanation for UI ── ────────────────────────────────
    reason_parts = []
    if sniper_direction == direction:
        reason_parts.append(f"Sniper {sniper_bias}({sniper_pts}p)")
    if reversal_direction == direction:
        reason_parts.append(f"PRI={reversal_score:.1f}({reversal_pts}p)")
    reason_parts.append(f"PCR={pcr:.2f}({pcr_pts}p)")
    reason_parts.append(f"RSI={rsi:.0f}({rsi_pts}p)")
    if ema_direction == direction:
        reason_parts.append(f"EMA {ema}({ema_pts}p)")
    if vix_adj != 0:
        reason_parts.append(f"VIX={avg_iv:.1f}[{vix_zone}]{vix_adj:+d}p")
    if time_adj != 0:
        reason_parts.append(f"Time[{time_zone}]{time_adj:+d}p")
    if event_penalty > 0:
        reason_parts.append(f"⚠EventRisk[{event_label}]-{event_penalty}p")
    if news_adj != 0:
        reason_parts.append(f"News[{news_label}]{news_adj:+d}p")
    if oi_wall_penalty > 0:
        reason_parts.append(f"⚠OIWall[{oi_wall_note}]-{oi_wall_penalty}p")
    reason = " · ".join(reason_parts)

    # Human-readable signal explanation (why this trade)
    signal_why_parts = []
    if sniper_direction == direction and sniper_pts >= 15:
        signal_why_parts.append(
            f"Sniper levels confirmed {'bullish' if direction=='CE' else 'bearish'} bias"
        )
    if pcr_pts >= 12:
        signal_why_parts.append(
            f"PCR={pcr:.2f} — {'put writing dominant (bullish)' if direction=='CE' else 'call writing dominant (bearish)'}"
        )
    if rsi_pts >= 12:
        signal_why_parts.append(
            f"RSI={rsi:.0f} — {'oversold bounce candidate' if direction=='CE' else 'overbought fade candidate'}"
        )
    if ema_direction == direction and ema_pts >= 8:
        signal_why_parts.append(f"EMA trend {ema.lower()} — momentum aligned")
    if news_adj > 3:
        signal_why_parts.append(f"News sentiment {news_label.lower()} supports trade")
    signal_why = ". ".join(signal_why_parts) or reason

    # Avoid reasons
    avoid_reasons = []
    if event_penalty >= 12:
        avoid_reasons.append(
            f"High-impact event today ({event_title}) — reduce size 50%"
        )
    if avg_iv > 22:
        avoid_reasons.append(
            f"VIX elevated at {avg_iv:.1f} — IV crush risk, premiums expensive"
        )
    if dte_days <= 1:
        avoid_reasons.append(f"Only {dte_days}d to expiry — extreme gamma risk")
    if oi_wall_penalty >= 35 and direction == "CE":
        avoid_reasons.append(
            f"⚠ Huge call writing at {call_wall} ({oi_wall_note.replace('_', ' ')}) — institutional resistance nearby. Size down or wait for breakout above {call_wall}."
        )
    elif oi_wall_penalty >= 35 and direction == "PE":
        avoid_reasons.append(
            f"⚠ Massive put writing at {put_wall} ({oi_wall_note.replace('_', ' ')}) — institutional support nearby. Size down or wait for break below {put_wall}."
        )

    return {
        "index": index,
        "direction": direction,
        "confidence": confidence,
        "confidence_score": confidence_score,
        "quality_grade": quality_grade,
        "spot": round(spot, 2),
        "atm": atm,
        "strike": strike,
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "target1": target1,
        "target2": target2,
        "stop_loss": stop_loss,
        "sniper_bias": sniper_bias,
        "sniper_score": sniper_score,
        "reversal_bias": reversal_bias,
        "reversal_score": reversal_score,
        "pcr": pcr,
        "vix": round(avg_iv, 2),
        "reason": reason,
        "signal_why": signal_why,
        "avoid_reasons": avoid_reasons,
        "news_score": news_score,
        "news_label": news_label,
        "is_premium": confidence == "HIGH",
        "trap_type": oi_wall_note or None,
        "valid_until": timezone.now() + timedelta(minutes=22),
        "pattern_type": f"RSI{rsi:.0f}|EMA-{ema[:4]}|VIX-{vix_zone}",
        "pattern_score": confidence_score,
        "event_risk": event_label,
    }


# ── INTRADAY AUTO-RESOLUTION ─────────────────────────────────────────────────


def _auto_resolve_previous(index: str, new_direction: str, current_spot: float) -> None:
    """
    When a new signal fires in the OPPOSITE direction, immediately resolve
    any still-PENDING signals for the same index.
    Uses Black-Scholes to compute option P&L (spot % is NOT a proxy — options
    are 5-10x leveraged vs spot, so we price the option at current spot).
    """
    pending = TradeSignal.objects.filter(
            strategy_source="TREND",
        index=index,
        outcome="PENDING",
        direction__in=["CE", "PE"],
        generated_at__date=timezone.localdate(),
    ).exclude(direction=new_direction)

    for sig in pending:
        import pytz as _pytz

        _ist = _pytz.timezone("Asia/Kolkata")
        now_ist = timezone.now()
        entry_spot = sig.spot or current_spot
        spot_change = current_spot - entry_spot
        pct_change = round(spot_change / entry_spot * 100, 2) if entry_spot else 0
        gen_time = sig.generated_at.astimezone(_ist).strftime("%I:%M %p")
        now_time = now_ist.astimezone(_ist).strftime("%I:%M %p")

        # ── Use B-S to estimate current option premium ───────────────
        try:
            from optionchain.services import _bs_price, _next_expiry
            import datetime as _dt_r

            _exp = _next_expiry(index)
            _today_r = timezone.localdate()
            _days_r = max(1, (_exp - _today_r).days)
            _T_r = _days_r / 365
            _sigma_r = max(0.10, float(sig.vix or 15) / 100) if sig.vix else 0.15
            _ce_r, _pe_r, _ = _bs_price(current_spot, sig.strike, _T_r, 0.065, _sigma_r)
            live_prem = _ce_r if sig.direction == "CE" else _pe_r
        except Exception:
            live_prem = None

        entry_mid = (
            (sig.entry_lo + sig.entry_hi) / 2 if (sig.entry_lo and sig.entry_hi) else 0
        )

        # ── Determine outcome based on live premium vs signal levels ─
        if live_prem is not None and entry_mid > 0:
            if live_prem >= sig.target1:
                outcome = "WIN_T1"
            elif live_prem <= sig.stop_loss or live_prem < sig.entry_lo:
                outcome = "LOSS"
            else:
                outcome = (
                    "EXPIRED"  # premium between entry and SL — not a clean win/loss
                )
            from accounts.signal_pnl import signal_pnl_pct

            opt_pnl = signal_pnl_pct(sig.entry_lo, sig.entry_hi, live_prem)
            prem_note = f"Option premium ₹{live_prem:.0f} vs entry ₹{entry_mid:.0f}."
        else:
            # Fallback: direction-based binary (old logic) — less accurate
            if sig.direction == "CE":
                outcome = "WIN_T1" if spot_change >= 0 else "LOSS"
            else:
                outcome = "WIN_T1" if spot_change <= 0 else "LOSS"
            opt_pnl = abs(pct_change) if outcome == "WIN_T1" else -abs(pct_change)
            prem_note = f"(B-S unavailable — spot proxy used)"

        if sig.direction == "CE":
            direction_note = f"{index} {'rose' if spot_change >= 0 else 'fell'} {pct_change:+.2f}% from {entry_spot:.0f}→{current_spot:.0f}"
        else:
            direction_note = f"{index} {'fell' if spot_change <= 0 else 'rose'} {pct_change:+.2f}% from {entry_spot:.0f}→{current_spot:.0f}"

        note = (
            f"{direction_note}. {prem_note} "
            f"Signal generated {gen_time}; reversed to {new_direction} at {now_time}."
        )

        sig.outcome = outcome
        sig.resolved_at = now_ist
        sig.resolution_note = note
        sig.pnl_pct = opt_pnl
        if live_prem is not None:
            sig.exit_price = round(live_prem, 1)
        sig.save(
            update_fields=[
                "outcome",
                "resolved_at",
                "resolution_note",
                "pnl_pct",
                "exit_price",
            ]
        )
        logger.info(
            "Auto-resolved %s %s → %s (spot %s→%s %.2f%% | opt_pnl %.1f%%)",
            index,
            sig.direction,
            outcome,
            entry_spot,
            current_spot,
            pct_change,
            opt_pnl,
        )


# ── DUPLICATE GUARD ───────────────────────────────────────────────────────────


def _is_strike_ladder(index: str, direction: str, current_atm: int) -> bool:
    """
    Detect the 'chasing ladder' pattern: 3+ same-direction signals each at a
    progressively higher strike (CE) or lower strike (PE) within the same day.

    Pattern example that DESTROYS accounts:
      10:00 CE@24000 → 10:30 CE@24050 → 10:45 CE@24100 → market tops → ALL SL hit

    Returns True when the current signal would be the 3rd step in such a ladder.
    """
    today_same = list(
        TradeSignal.objects.filter(
            strategy_source="TREND",
            index=index,
            direction=direction,
            generated_at__date=timezone.localdate(),
        ).order_by("generated_at")
    )
    if len(today_same) < 2:
        return False

    last_two_strikes = [s.strike for s in today_same[-2:]]
    if direction == "CE":
        # CE ladder: each strike higher than the last — buying into a parabolic top
        return last_two_strikes[1] > last_two_strikes[0] and current_atm >= last_two_strikes[1]
    else:
        # PE ladder: each strike lower than the last — buying into a parabolic bottom
        return last_two_strikes[1] < last_two_strikes[0] and current_atm <= last_two_strikes[1]


def _already_generated(index, direction, confidence_score, current_atm=None):
    """
    Skip signal if:
    1. PENDING signal today — same direction blocked within 4 steps (200pt NIFTY),
       opposite direction blocked within 2 steps (original behaviour).
    2. Same direction generated within the rolling cooldown window.
    3. Strike escalation ladder detected (3rd step up/down in same-direction chain).
    4. Daily hard cap: max 5 signals per index per direction per day.
    """
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    pending = (
        TradeSignal.objects.filter(
            strategy_source="TREND",
            index=index,
            outcome="PENDING",
            generated_at__date=timezone.localdate(),
        )
        .order_by("-generated_at")
        .first()
    )
    if pending:
        # If caller didn't provide current_atm, always block (safe fallback)
        if current_atm is None:
            logger.info(
                "Blocked %s %s — PENDING signal at %s (no ATM provided)",
                direction,
                index,
                pending.strike,
            )
            return True

        diff = abs(current_atm - pending.strike)
        pending_dir = getattr(pending, "direction", None)

        if pending_dir == direction:
            # Same direction: very strict — need 4 steps away before re-entry.
            # Prevents 24000→24050→24100 ladder (diff=100 < 4*50=200 → blocked).
            if diff < 4 * step:
                logger.info(
                    "Blocked %s %s — same-dir PENDING at %s, current ATM %s (%d pts < %d threshold)",
                    direction, index, pending.strike, current_atm, diff, 4 * step,
                )
                return True
        else:
            # Opposite direction: allow only if market has moved ≥2 steps (reversal confirmed)
            if diff < 2 * step:
                logger.info(
                    "Blocked %s %s — opposite PENDING at %s, current ATM %s (within 2 steps)",
                    direction, index, pending.strike, current_atm,
                )
                return True

        logger.info(
            "ATM shifted %d pts from PENDING %s — allowing new %s signal at %s",
            diff, pending.strike, direction, current_atm,
        )

    # Strike ladder guard — even when no PENDING exists, block if today's signals
    # form a staircase pattern (each entry chasing the previous one higher/lower).
    if current_atm is not None:
        try:
            if _is_strike_ladder(index, direction, current_atm):
                logger.warning(
                    "Strike ladder BLOCKED %s %s at %s — 3rd consecutive step in same direction today",
                    index, direction, current_atm,
                )
                return True
        except Exception as _sle:
            logger.debug("Strike ladder check failed (non-critical): %s", _sle)

    # Rolling cooldown — shorter after a LOSS so missed moves can be recaptured
    last_same_dir = (
        TradeSignal.objects.filter(strategy_source="TREND", index=index, direction=direction)
        .order_by("-generated_at")
        .first()
    )
    if last_same_dir:
        # On expiry day (DTE ≤ 1) or after a LOSS use a shorter cooldown
        import pytz as _pytz_cd
        import calendar as _cal_cd
        from datetime import date as _date_cd

        _ist = _pytz_cd.timezone("Asia/Kolkata")
        _now_ist = timezone.now().astimezone(_ist)
        _weekday = _now_ist.weekday()  # 0=Mon … 4=Fri
        _today_cd = _now_ist.date()
        # NIFTY: weekly Tuesday; SENSEX: weekly Thursday
        _is_nifty_exp_cd = _weekday == 1
        _is_sensex_exp_cd = _weekday == 3
        # BANKNIFTY: last Tuesday of the month only (SEBI Oct 2024)
        _is_banknifty_exp_cd = False
        if _weekday == 1:
            _last_day_cd = _cal_cd.monthrange(_today_cd.year, _today_cd.month)[1]
            for _d_cd in range(_last_day_cd, _last_day_cd - 7, -1):
                if _date_cd(_today_cd.year, _today_cd.month, _d_cd).weekday() == 1:
                    _is_banknifty_exp_cd = (_today_cd.day == _d_cd)
                    break
        if index == "BANKNIFTY":
            _is_expiry_day = _is_banknifty_exp_cd
        elif index == "SENSEX":
            _is_expiry_day = _is_sensex_exp_cd
        else:
            _is_expiry_day = _is_nifty_exp_cd
        if last_same_dir.outcome == "LOSS" or _is_expiry_day:
            cooldown_minutes = 30
        else:
            cooldown_minutes = 90
        cutoff = timezone.now() - timedelta(minutes=cooldown_minutes)
        if last_same_dir.generated_at >= cutoff:
            logger.info(
                "Cooldown %dmin active for %s %s (last at %s outcome=%s)",
                cooldown_minutes,
                index,
                direction,
                last_same_dir.generated_at.strftime("%H:%M"),
                last_same_dir.outcome,
            )
            return True

    # Cross-engine pause after any engine's loss on this index+side
    from marketdata.secondary_signal_tasks import loss_cooldown_blocks

    if loss_cooldown_blocks(index, direction, "TREND"):
        return True

    # Hard daily cap: max 5 signals per index+direction per day
    # Increased from 3 — captures strong trend continuations on high-WR days
    import pytz as _pytz_cap

    _ist_cap = _pytz_cap.timezone("Asia/Kolkata")
    _today_start_cap = (
        timezone.now()
        .astimezone(_ist_cap)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(_pytz_cap.utc)
    )
    today_signals = TradeSignal.objects.filter(
            strategy_source="TREND",
        index=index,
        direction=direction,
        generated_at__gte=_today_start_cap,
    )
    if today_signals.count() >= 5:
        logger.info("Daily cap (5) hit for %s %s — blocked", index, direction)
        return True  # daily cap hit

    return False


def _is_whipsaw_reversal(index, new_direction, spot, confidence_score):
    """
    After ANY signal in the opposite direction today (even just 1), a direction
    flip requires:
      - Spot has moved ≥0.5% from the last opposite signal's spot
      - Confidence ≥ 65%
      - If flip is within 60 min of the first signal today: stricter — 0.7% move needed

    Fixes two real patterns observed in backtest:
      1. 9:15 PE → 9:40 CE flip (market noise in opening 30 min)
      2. PE×2 losses → tiny bounce → CE (chasing a false reversal)

    Returns True if the flip looks like a whipsaw (should be BLOCKED).
    """
    import pytz as _pytz_ws

    opposite = "CE" if new_direction == "PE" else "PE"
    today_opp = list(
        TradeSignal.objects.filter(
            strategy_source="TREND",
            index=index,
            direction=opposite,
            generated_at__date=timezone.localdate(),
        ).order_by("-generated_at")
    )

    # Activated after just 1 opposite signal (was: required 2+)
    if len(today_opp) < 1:
        return False  # no opposite signals yet — allow normal logic

    last_opp = today_opp[0]
    last_spot = float(last_opp.spot or 0)
    if last_spot <= 0:
        return False

    spot_move_pct = (float(spot) - last_spot) / last_spot * 100

    # Check if this flip is happening early in the session (within 60 min of first signal)
    _ist_ws = _pytz_ws.timezone("Asia/Kolkata")
    _now_ws = timezone.now().astimezone(_ist_ws)
    _first_signal_today = (
        TradeSignal.objects.filter(strategy_source="TREND", index=index, generated_at__date=timezone.localdate())
        .order_by("generated_at")
        .first()
    )
    _early_flip = False
    if _first_signal_today:
        _mins_since_first = (
            timezone.now() - _first_signal_today.generated_at
        ).total_seconds() / 60
        _early_flip = _mins_since_first < 60

    # Opening noise gate: first 30 minutes (9:15–9:45) are dominated by algos
    # and book-clearing. A direction flip before 9:45 is almost always noise.
    _mins_ws = _now_ws.hour * 60 + _now_ws.minute
    if _mins_ws < 585:  # before 9:45 AM
        logger.info(
            "Opening noise gate — %s direction flip to %s blocked before 9:45 AM",
            index, new_direction,
        )
        return True

    # Move threshold: stricter for early-session flips (within first 60 min)
    required_move = 0.7 if _early_flip else 0.5

    if new_direction == "CE":
        move_confirmed = spot_move_pct >= required_move
    else:
        move_confirmed = spot_move_pct <= -required_move

    if not move_confirmed or confidence_score < 65:
        logger.info(
            "Whipsaw block — %s %s flip: move=%.2f%% (need %.1f%%) conf=%d%% (need 65%%)",
            index, new_direction, spot_move_pct, required_move, confidence_score,
        )
        return True

    return False


# ── ENTRY POINT ───────────────────────────────────────────────────────────────


def generate_signals_now(rapid=False, index=None, created_signal_ids=None):
    """
    Generate signals for all indices, or one selected index, using the SINGLE
    master signal engine.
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
    _dow2 = _now_ist2.weekday()  # 0=Mon … 4=Fri

    # ── Market hours gate: 9:30 AM – 3:20 PM IST ────────────────────────
    # Exchange opens 9:15. Before that every premium in the cache is
    # yesterday's close — signals built on them are stopped out on the open.
    # 9:15–9:29 is skipped: first prints after the auction are erratic and
    # the opening range has not settled.
    _in_market = _signal_time_window_open(_now_ist2)
    if not _in_market:
        logger.info(
            "Signal blocked — outside market hours (9:30 AM-3:20 PM IST). mins=%d (rapid=%s)",
            _mins2,
            rapid,
        )
        return 0

    # Expiry day hard rules — NIFTY expires every Tuesday, SENSEX every Thursday.
    # BANKNIFTY: monthly only (SEBI Oct 2024) — last Tuesday of the month.
    _is_nifty_expiry = _dow2 == 1  # NIFTY weekly Tuesday
    _is_sensex_expiry = _dow2 == 3  # SENSEX weekly Thursday
    _is_banknifty_expiry = False
    if _dow2 == 1:  # only check on Tuesdays
        import calendar as _cal
        from datetime import date as _date

        _today_d = _now_ist2.date()
        _last_day = _cal.monthrange(_today_d.year, _today_d.month)[1]
        for _d in range(_last_day, _last_day - 7, -1):
            if _date(_today_d.year, _today_d.month, _d).weekday() == 1:
                _is_banknifty_expiry = _today_d.day == _d
                break

    # Pre-warm global markets cache once before the 3-index loop.
    # _fetch_global_markets() makes a live HTTP call (~600ms) on cache miss.
    # Without this, the first index always pays the latency; SENSEX and BANKNIFTY get it free.
    try:
        from marketdata.views import _fetch_global_markets

        _fetch_global_markets()
    except Exception:
        pass

    requested_index = (index or "").upper()
    if requested_index and requested_index not in INDICES:
        logger.warning("Unknown signal index requested: %s", requested_index)
        return 0
    indices_to_scan = [requested_index] if requested_index else INDICES

    saved = 0
    for index in indices_to_scan:
        try:
            # ── Master engine (single brain for UI + Telegram) ──
            from marketdata.master_signal_engine import generate_trade_signal_for_index

            sig = generate_trade_signal_for_index(index)

            # ── Session-high tracker ───────────────────────────────────────
            # Update today's session high from whatever spot the master engine saw.
            # This feeds orchestrator:rolling_high so _build_intraday_velocity_signal
            # always has a reference even when the orchestrator's REST API call fails.
            _sig_spot = float(sig.get("spot") or 0) if sig else 0
            if _sig_spot > 0:
                from django.core.cache import cache as _dcache

                _rh_key = f"orchestrator:rolling_high:{index}"
                _cached_rh = _dcache.get(_rh_key) or 0
                if _sig_spot > float(_cached_rh):
                    _dcache.set(_rh_key, _sig_spot, timeout=3600)

            if (
                not sig
                or not sig.get("trade_side")
                or sig.get("trade_side") in ("WAIT", "")
            ):
                logger.info("No signal for %s (NEUTRAL or no cache data)", index)
                continue

            # ── Honor no_trade_reason from master engine ──────────────────────
            # Master engine sets this when VIX > 26, expiry-day low conf,
            # strong trend conflict, or IV skew conflict. Even if a direction
            # was computed, we must not trade when the engine itself says stop.
            _no_trade = sig.get("no_trade_reason")
            if _no_trade:
                logger.info(
                    "Master engine no-trade gate: %s — %s",
                    index,
                    _no_trade[:120],
                )
                continue

            direction = sig["trade_side"]  # CE / PE
            confidence_score = int(
                sig.get("confidence_score") or sig.get("conf_pct") or 0
            )
            confidence = sig.get("confidence") or (
                "HIGH"
                if confidence_score >= 62
                else "MEDIUM" if confidence_score >= 38 else "LOW"
            )
            _entry_lo = float(sig.get("entry_lo") or 0)
            # DTE=0 is a TRUTHFUL value from the master engine (contract expires
            # today). A falsey fallback (`or 7`) would silently convert a real
            # expiry-day DTE=0 into DTE=7 and bypass the expiry gate below.
            # Only a genuinely missing/None DTE falls back to the existing 7.
            _dte_raw = sig.get("dte")
            _dte = 7 if _dte_raw is None else int(_dte_raw)

            # ── Expiry day gate ───────────────────────────────────────────
            # On expiry day, options with low premium expire worthless on any
            # adverse gap. Only trade ATM with decent premium + high confidence.
            # IMPORTANT: master engine returns the ACTUAL contract DTE (0 on
            # expiry day); dte=0 must stay 0 so the strict gate applies.
            # Only apply the strict expiry gate when _dte <= 1 (trading today's contract).
            if index == "BANKNIFTY":
                _on_expiry = _is_banknifty_expiry
            else:
                _on_expiry = (index == "NIFTY" and _is_nifty_expiry) or (
                    index == "SENSEX" and _is_sensex_expiry
                )
            _near_expiry = _dte <= 1  # expiry day OR day before expiry
            if _on_expiry and _near_expiry:
                if confidence_score < 68:
                    logger.info(
                        "Expiry day (DTE=%d) — %s signal skipped (conf=%d%% < 68%% threshold)",
                        _dte,
                        index,
                        confidence_score,
                    )
                    continue
                if _entry_lo < 60:
                    logger.info(
                        "Expiry day (DTE=%d) — %s signal skipped (entry_lo=%.1f < ₹60 min premium)",
                        _dte,
                        index,
                        _entry_lo,
                    )
                    continue
                # Block expiry day afternoon — theta acceleration after 1 PM
                if _mins2 >= 780:
                    logger.info(
                        "Expiry day afternoon block — %s no new entries after 1:00 PM",
                        index,
                    )
                    continue

            # ── DTE 1 afternoon block — theta kills premiums after 14:30 ────
            # Day-before-expiry (1 DTE) options after 2:30 PM have violent decay.
            # Even if direction is correct, premium erodes before EOD; skip entry.
            if (
                _dte == 1 and _mins2 >= 840
            ):  # 840 = 14:00 IST (hour*60+min from midnight)
                logger.info(
                    "DTE=1 afternoon block — %s no new entries after 2:00 PM (theta risk)",
                    index,
                )
                continue

            # ── DTE 2-3 day caution — worst window from backtest ─────────
            # 90-day backtest: 2-3D DTE → only 45% win rate. Raise conf to 70%.
            if 2 <= _dte <= 3 and confidence_score < 70:
                logger.info(
                    "DTE %d caution — %s signal skipped (need conf≥70%%, got %d%%)",
                    _dte,
                    index,
                    confidence_score,
                )
                continue

            # ── Minimum premium filter (lottery-ticket filter) ────────────
            if _entry_lo > 0 and _entry_lo < 30:
                logger.info(
                    "Signal skipped — premium too low (entry_lo=%.1f < ₹30): %s %s",
                    _entry_lo,
                    index,
                    direction,
                )
                continue

            # ── Confidence floor — raised from 55→62 based on 90-day backtest ──
            # Backtest shows: conf 55-69 → only 51% win rate (barely random).
            # conf 70+ → 56% win rate with positive avg P&L. Use 62 as minimum.
            if confidence_score < 62:
                logger.info(
                    "Signal skipped (conf=%d%% < 62%% floor): %s %s",
                    confidence_score,
                    index,
                    direction,
                )
                continue

            # ── Anti-whipsaw: direction change requires confirmed market move ──
            # After 2+ signals in the opposite direction today, a flip to the new
            # direction requires ≥0.4% spot move + confidence ≥68%.
            # Prevents chasing: PE×7 all lose → tiny bounce → system gives CE.
            try:
                if _is_whipsaw_reversal(
                    index, direction, float(sig["spot"]), confidence_score
                ):
                    _opp = "CE" if direction == "PE" else "PE"
                    logger.info(
                        "Whipsaw protection — %s %s blocked after multiple %s signals "
                        "(conf=%d%% < 68%% or spot not moved ≥0.4%% from last %s)",
                        index,
                        direction,
                        _opp,
                        confidence_score,
                        _opp,
                    )
                    continue
            except Exception as _wse:
                logger.debug("Whipsaw check error for %s: %s", index, _wse)

            # Provider guard — the signal's PCR, OI walls and premiums all come
            # from the data cache; a model-estimate ("synthetic") or untagged
            # chain must never become a saved signal (alerts, track record).
            try:
                from optionchain import data_cache as _src_dc
                from autotrade.services.quote_gate import TRUSTED_SOURCES as _trusted

                _feed_src = str((_src_dc.get(index) or {}).get("source") or "").strip().lower()
            except Exception:
                _feed_src, _trusted = "", frozenset()
            if _feed_src not in _trusted:
                logger.warning(
                    "No genuine market feed for %s (source=%s) — signal NOT saved.",
                    index, _feed_src or "none",
                )
                continue

            # Live data guard — signals require real option premiums.
            # Try: (1) data_cache  (2) Upstox direct API  (3) skip signal
            _ltp_ce = None
            _ltp_pe = None
            try:
                from optionchain import data_cache as _live_dc
                import time as _time

                _live = _live_dc.get(index) or {}
                # Cache stores keys as "atm_ce"/"atm_pe" (not atm_ce_ltp)
                _ltp_ce = _live.get("atm_ce_ltp") or _live.get("atm_ce") or None
                _ltp_pe = _live.get("atm_pe_ltp") or _live.get("atm_pe") or None
                _last_ts = _live_dc._last_refresh.get(index, 0)
                _cache_age = _time.time() - _last_ts if _last_ts > 0 else 99999
                if _cache_age > 300:
                    _ltp_ce = None  # force Upstox direct refresh below
                    _ltp_pe = None
            except Exception:
                _cache_age = 99999

            # Fallback: Upstox direct API for real-time ATM premiums
            if not _ltp_ce or not _ltp_pe:
                try:
                    from optionchain.upstox import (
                        fetch_option_chain as _upstox_chain,
                        is_authenticated as _upstox_auth,
                    )
                    from optionchain.services import _expiry_list as _exp_list

                    if _upstox_auth():
                        _expiries = _exp_list(index, count=1)
                        _exp = _expiries[0] if _expiries else None
                        if _exp:
                            _res = _upstox_chain(index, _exp)
                            if _res:
                                _rows, _spot2, _pcr2, _mp2 = _res
                                _step2 = {
                                    "NIFTY": 50,
                                    "BANKNIFTY": 100,
                                    "SENSEX": 100,
                                }.get(index, 50)
                                _atm2 = round(_spot2 / _step2 + 1e-9) * _step2
                                _atm_row2 = next(
                                    (r for r in _rows if r["strikePrice"] == _atm2),
                                    None,
                                )
                                if _atm_row2:
                                    _ltp_ce = (
                                        float(_atm_row2.get("call_ltp") or 0) or None
                                    )
                                    _ltp_pe = (
                                        float(_atm_row2.get("put_ltp") or 0) or None
                                    )
                                    logger.info(
                                        "Signal LTP from Upstox direct: %s CE=%.1f PE=%.1f",
                                        index,
                                        _ltp_ce or 0,
                                        _ltp_pe or 0,
                                    )
                except Exception as _ue:
                    logger.debug("Upstox direct LTP fallback failed: %s", _ue)

            if not _ltp_ce and not _ltp_pe:
                logger.warning(
                    "No live option LTP for %s — signal NOT saved. Auth Upstox at /marketdata/upstox/auth/",
                    index,
                )
                continue

            _cur_atm = (
                int(
                    round(
                        float(sig.get("spot", 0))
                        / {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
                    )
                    * {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
                )
                if sig.get("spot")
                else None
            )
            if _already_generated(
                index, direction, confidence_score, current_atm=_cur_atm
            ):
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
                        "Reversal Guard BLOCKED %s %s signal: %s",
                        index,
                        direction,
                        _block_reason,
                    )
                    continue
            except Exception as _rg_err:
                logger.debug("Reversal guard check failed (non-critical): %s", _rg_err)

            # ── Day-direction guard: no CE on a red day / PE on a green day ──
            # The daily-context votes (FII, global, backtest, history) stay
            # bullish all session, so TREND bought CE into 19 Oct's fall.
            from marketdata.secondary_signal_tasks import day_direction_blocks

            if day_direction_blocks(index, direction, "TREND"):
                continue

            # ── Auto-resolve any PENDING signal in the opposite direction ──
            try:
                _auto_resolve_previous(index, direction, float(sig["spot"]))
            except Exception as _are:
                logger.warning("Auto-resolve failed for %s: %s", index, _are)

            # Hard gate: re-verify confidence floor just before DB write (catches any drift)
            if confidence_score < 62:
                logger.warning(
                    "Pre-save confidence gate: %s %s conf=%d%% < 62%% — blocked",
                    index,
                    direction,
                    confidence_score,
                )
                continue

            # ── Atomic dedup + save: prevents two Celery workers double-firing ──
            # select_for_update() inside atomic() locks the row query until commit,
            # so a concurrent worker that passes _already_generated() simultaneously
            # blocks here and sees the new row on retry — preventing duplicate orders.
            _signal_saved = False
            with transaction.atomic():
                _cutoff_dedup = timezone.now() - timedelta(minutes=90)
                _dup = (
                    TradeSignal.objects.select_for_update()
                    .filter(
                        strategy_source="TREND",
                        index=index,
                        direction=direction,
                        generated_at__gte=_cutoff_dedup,
                    )
                    .first()
                )
                if _dup:
                    logger.info(
                        "Atomic dedup: %s %s already saved at %s — skipping",
                        index,
                        direction,
                        _dup.generated_at.strftime("%H:%M"),
                    )
                else:
                    # ── Live-premium anchor ─────────────────────────────
                    # If the engine's premium is >25% away from the strike's
                    # REAL LTP (stale chain after a gap open / estimation
                    # fallback), rescale every level to the live premium.
                    # 2026-07-10 09:20: SENSEX signal carried entry 561-608
                    # while the real 77400 CE traded at 275 — resolution
                    # would have booked a false LOSS against those levels.
                    _lvl = {
                        "entry_lo": float(sig["entry_lo"] or 0),
                        "entry_hi": float(sig["entry_hi"] or 0),
                        "target1": float(sig["target1"] or 0),
                        "target2": float(sig["target2"] or 0),
                        "stop_loss": float(sig["stop_loss"] or 0),
                    }
                    # ── Capture the full accepted-quote cache once ───────
                    # The same payload is used for (a) LTP rescaling and
                    # (b) extracting the immutable contract identity that
                    # will flow downstream to buyer_setup → paper → exit.
                    _dc = {}
                    _row = {}
                    try:
                        from optionchain.data_cache import get as _dcg

                        _dc = _dcg(index) or {}
                        _row = (_dc.get("chain") or {}).get(
                            int(sig["strike"])
                        ) or {}
                        _lltp = float(
                            _row.get("ce" if direction == "CE" else "pe") or 0
                        )
                        _mid = (_lvl["entry_lo"] + _lvl["entry_hi"]) / 2
                        if _lltp > 0 and _mid > 0 and abs(_mid - _lltp) / _lltp > 0.25:
                            _k = _lltp / _mid
                            for _f in _lvl:
                                _lvl[_f] = round(_lvl[_f] * _k, 1)
                            logger.warning(
                                "Signal premium anchored to live LTP: %s %s %s "
                                "engine ₹%.0f vs live ₹%.0f — levels ×%.3f",
                                index, direction, sig["strike"], _mid, _lltp, _k,
                            )
                    except Exception:
                        pass

                    # Reachability cap: a fixed-% target on a high-premium
                    # option (BANKNIFTY monthly ~Rs800) can need half a day's
                    # range; keep T1/T2 within what the VIX-implied range can
                    # deliver. Lowers targets only. See marketdata/target_reach.
                    try:
                        from marketdata.target_reach import (
                            CONFLUENCE_MIN, cap_targets_to_range, confluence_engines,
                        )

                        _n_eng = confluence_engines(index, direction, "TREND", confidence)
                        _lvl["target1"], _lvl["target2"] = cap_targets_to_range(
                            _lvl["entry_lo"], _lvl["entry_hi"],
                            _lvl["target1"], _lvl["target2"],
                            sig.get("spot"), sig.get("vix"),
                            confluence=_n_eng >= CONFLUENCE_MIN,
                        )
                    except Exception:
                        pass

                    # ── Immutable contract identity from the accepted quote ────
                    # One authoritative identity captured here flows to:
                    # buyer_setup → paper execution → entry provenance → exit.
                    # These fields MUST NOT be re-resolved from a later cache
                    # snapshot, nearest-expiry lookup, or browser selection.
                    _sig_expiry = None
                    _sig_ikey = ""
                    _sig_esegment = ""
                    _sig_lot = None
                    _sig_q_observed = None
                    _sig_q_age = None
                    _sig_q_source = ""
                    try:
                        _exp_str = _dc.get("expiry") or ""
                        if _exp_str:
                            from datetime import datetime as _dt
                            for _fmt in ("%d-%b-%Y", "%Y-%m-%d"):
                                try:
                                    _sig_expiry = _dt.strptime(_exp_str, _fmt).date()
                                    break
                                except ValueError:
                                    continue
                        _crow = (_dc.get("chain") or {}).get(int(sig["strike"])) or {}
                        _sig_ikey = (
                            _crow.get("call_instrument_key") if direction == "CE"
                            else _crow.get("put_instrument_key")
                        ) or ""
                        if _sig_ikey and "|" in _sig_ikey:
                            _sig_esegment = _sig_ikey.split("|")[0]
                        from marketdata.models import get_index_config as _gic2
                        _sig_lot = _gic2(index.upper()).get("lot_size")
                        from optionchain.data_cache import get_age as _dga
                        _sig_q_age = float(_dga(index) or 0)
                        _sig_q_source = str(
                            _dc.get("source") or _dc.get("data_source") or ""
                        )
                        _sig_q_observed = timezone.now()
                    except Exception:
                        pass

                    # Durable identity fallback — a stale/absent live cache
                    # otherwise saves this signal with no expiry or instrument
                    # key, after which it can never be executed (AutoTrade
                    # fail-closes on unknown contracts) nor resolved to a
                    # win/loss. The daily-refreshed instrument master survives
                    # the feed outages that cost the live cache its identity.
                    # Synthetic chains stay excluded: their premiums were
                    # fabricated by Black-Scholes and are not tradable quotes.
                    if not _sig_expiry or not _sig_ikey:
                        try:
                            from autotrade.services.instrument_lookup import (
                                resolve_contract_identity as _rci,
                            )

                            _fx = _rci(
                                index,
                                sig["strike"],
                                direction,
                                expiry=_sig_expiry,
                                source=_sig_q_source,
                            )
                            if _fx[1]:
                                _sig_expiry = _sig_expiry or _fx[0]
                                _sig_ikey = _fx[1]
                                _sig_esegment = _sig_esegment or _fx[2]
                                _sig_lot = _sig_lot or _fx[3]
                        except Exception:
                            pass

                    _saved_signal = TradeSignal.objects.create(
                        index=index,
                        direction=direction,
                        confidence=confidence,
                        confidence_score=confidence_score,
                        spot=sig["spot"],
                        atm=sig["atm"],
                        strike=sig["strike"],
                        entry_lo=_lvl["entry_lo"],
                        entry_hi=_lvl["entry_hi"],
                        target1=_lvl["target1"],
                        target2=_lvl["target2"],
                        stop_loss=_lvl["stop_loss"],
                        sniper_bias="",
                        sniper_score=0,
                        reversal_bias="",
                        reversal_score=0,
                        pcr=sig["pcr"],
                        # Stored VIX is a provider reading or 0 (unknown) — never
                        # the engine's default; the reason says when VIX was missing.
                        vix=sig["vix"] if sig.get("vix_status", "available") == "available" else 0.0,
                        reason=(
                            (f"[VIX {sig.get('vix_status')}: VIX-based checks used the engine default] "
                             if sig.get("vix_status", "available") != "available" else "")
                            + sig.get("ai_coach", "")
                        )[:500],
                        is_premium=confidence == "HIGH",
                        valid_until=timezone.now() + timedelta(minutes=22),
                        pattern_type=sig.get("quality_label", ""),
                        pattern_score=confidence_score,
                        event_risk="",
                        # ── Immutable contract identity from accepted quote ──
                        expiry=_sig_expiry,
                        instrument_key=_sig_ikey,
                        exchange_segment=_sig_esegment,
                        lot_size=_sig_lot,
                        quote_observed_at=_sig_q_observed,
                        quote_age_s=_sig_q_age,
                        quote_source=_sig_q_source,
                    )
                    _signal_saved = True
                    saved += 1
                    if created_signal_ids is not None:
                        created_signal_ids.append(_saved_signal.pk)
                    logger.info(
                        "Signal saved: %s %s [%s] score=%s VIX=%.1f grade=%s",
                        index,
                        direction,
                        confidence,
                        confidence_score,
                        sig["vix"],
                        sig.get("quality_grade", "?"),
                    )
            if not _signal_saved:
                continue

            # ── SHADOW-ONLY signal-context intelligence (advisory; never gates) ──
            # Inspects the candidate's decision-time context AFTER the signal is
            # canonical.  It runs asynchronously, records observations only, and
            # can neither block nor alter this signal, AutoTrade, or execution.
            if direction in ("CE", "PE"):
                try:
                    from django.conf import settings as _sc_settings

                    if getattr(_sc_settings, "SIGNAL_CONTEXT_SHADOW_ENABLED", False):
                        from marketdata.signal_context import evaluate_signal_context_task

                        evaluate_signal_context_task.delay(signal_id=_saved_signal.pk)
                except Exception as sc_err:
                    logger.warning("Signal-context shadow dispatch failed: %s", sc_err)

            # ── Auto paper trade for ALL users (every signal, regardless of confidence) ──
            if direction in ("CE", "PE"):
                try:
                    from autotrade.tasks import paper_trade_signal

                    paper_trade_signal.delay(
                        index=index,
                        strike=int(sig["strike"]),
                        option_type=direction,
                        entry_price=float(_saved_signal.entry_lo),
                        sl_price=float(_saved_signal.stop_loss),
                        target_price=float(_saved_signal.target2),
                        target1_price=float(_saved_signal.target1),
                        signal_ref=f"TradeSignal:{_saved_signal.pk}",
                        expiry=_sig_expiry.isoformat() if _sig_expiry else None,
                        instrument_key=_sig_ikey,
                        lot_size=_sig_lot,
                    )
                except Exception as at_err:
                    logger.warning("Auto paper trade trigger failed: %s", at_err)

            # ── Trigger live AutoTrade for enabled users (HIGH/MEDIUM only) ──
            if confidence in ("HIGH", "MEDIUM"):
                try:
                    from autotrade.tasks import execute_auto_trade

                    execute_auto_trade.delay(
                        index=index,
                        strike=int(sig["strike"]),
                        option_type=direction,
                        entry_price=float(_saved_signal.entry_lo),
                        sl_price=float(_saved_signal.stop_loss),
                        target_price=float(_saved_signal.target2),
                        target1_price=float(_saved_signal.target1),
                        confidence=confidence,
                        signal_ref=f"TradeSignal:{_saved_signal.pk}",
                        entry_lo=float(_saved_signal.entry_lo),
                        entry_hi=float(_saved_signal.entry_hi),
                        expiry=_sig_expiry.isoformat() if _sig_expiry else None,
                        instrument_key=_sig_ikey,
                        lot_size=_sig_lot,
                    )
                except Exception as at_err:
                    logger.warning("AutoTrade trigger failed: %s", at_err)
        except Exception as e:
            logger.error("Signal generation failed for %s: %s", index, e, exc_info=True)

    return saved
