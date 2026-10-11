"""
TradeAssist Market Events + Trap Detection
==========================================
Two responsibilities:

1. Event Calendar
   - Scheduled high-impact events (RBI, Fed, CPI, expiry dates)
   - get_today_event_risk()   → used by signal engine to warn / reduce confidence
   - seed_2026_events()       → populates MarketEvent table on first run

2. Trap Detection  (called AFTER a signal resolves as LOSS)
   - detect_trap_type(sig)    → (trap_code, explanation_text)
   - Detects: STOP_HUNT, BULL_TRAP, BEAR_TRAP, NEWS_IMPACT, OI_WALL, IV_CRUSH, MAX_PAIN
"""

import logging
from datetime import date, timedelta

logger = logging.getLogger(__name__)

# ── Ticker map ────────────────────────────────────────────────────────────────
TICKER = {"NIFTY": "^NSEI", "SENSEX": "^BSESN"}

# ─────────────────────────────────────────────────────────────────────────────
#  1. EVENT CALENDAR
# ─────────────────────────────────────────────────────────────────────────────


def get_today_event_risk(check_date=None):
    """
    Returns a dict describing any high-impact event on check_date (default today).

    {
      "has_event"   : bool,
      "severity"    : "HIGH" | "MEDIUM" | "LOW" | "",
      "label"       : "RBI_MPC",
      "title"       : "RBI Monetary Policy Decision",
      "score_penalty": 0..20   (pts to deduct from confidence score)
      "advice"      : human-readable warning string
    }
    """
    from .models import MarketEvent
    from django.utils import timezone

    target = check_date or timezone.localdate()
    events = MarketEvent.objects.filter(date=target).order_by("severity")

    if not events.exists():
        return {
            "has_event": False,
            "severity": "",
            "label": "",
            "title": "",
            "score_penalty": 0,
            "advice": "",
        }

    # Worst-severity event drives the penalty; POST_FOMC is a special subtype
    top = (
        events.filter(severity="HIGH").first()
        or events.filter(severity="MEDIUM").first()
        or events.first()
    )

    is_post_fomc = top.event_type == "POST_FOMC"
    penalty = {"HIGH": 20, "MEDIUM": 12, "LOW": 5}.get(top.severity, 0)
    if is_post_fomc:
        penalty = 8
        advice = (
            f"⚠ Post-FOMC period — US rate expectations are in play. "
            f"Watch USD/INR and global cues closely. "
            f"NIFTY may follow overnight US move. Reduce position size by 25%."
        )
    else:
        advice = (
            f"⚠ {top.title} today — expect high volatility. "
            f"Big players and FIIs will front-run the news. "
            f"Trade with reduced size or stay on sidelines."
        )
    titles_all = " + ".join(e.title for e in events[:3])

    return {
        "has_event": True,
        "severity": top.severity,
        "label": top.event_type,
        "title": titles_all,
        "score_penalty": penalty,
        "advice": advice,
    }


def get_upcoming_events(days=7):
    """Return MarketEvent objects for the next `days` days (inclusive today)."""
    from .models import MarketEvent
    from django.utils import timezone

    today = timezone.localdate()
    end = today + timedelta(days=days)
    return MarketEvent.objects.filter(date__range=[today, end]).order_by("date")


# ─────────────────────────────────────────────────────────────────────────────
#  2. TRAP DETECTION
# ─────────────────────────────────────────────────────────────────────────────


def detect_trap_type(sig):
    """
    Post-mortem analysis for a LOSS signal.
    Returns (trap_code, explanation_text).

    Checks in priority order:
      1. NEWS_IMPACT  — scheduled high-impact event on signal day
      2. STOP_HUNT    — large wick + quick reversal in 5-min spot data
      3. BULL_TRAP    — CE signal with PCR < 0.65 (everyone already bullish = trap)
      4. BEAR_TRAP    — PE signal with PCR > 1.45 (everyone already bearish = trap)
      5. OI_WALL      — strike was at/inside a major OI wall
      6. IV_CRUSH     — expiry day, IV decayed premium faster than spot moved
      7. MAX_PAIN     — price dragged toward max pain, away from signal direction
      8. TECHNICAL    — default
    """
    reasons = []
    trap = "TECHNICAL"

    # 1. News / event impact
    news = _check_news_impact(sig)
    if news:
        reasons.append(news)
        trap = "NEWS_IMPACT"

    # 2. Stop hunt via intraday wicks
    sh_detected, sh_reason = _check_stop_hunt(sig)
    if sh_detected:
        reasons.append(sh_reason)
        if trap == "TECHNICAL":
            trap = "STOP_HUNT"

    # 3 & 4. PCR extreme (retail crowd trapped on wrong side)
    trap, reason = _check_pcr_trap(sig, trap)
    if reason:
        reasons.append(reason)

    # 5. OI wall at signal strike
    oi_trap, oi_reason = _check_oi_wall(sig)
    if oi_trap and trap == "TECHNICAL":
        trap = "OI_WALL"
        reasons.append(oi_reason)

    # 6. IV crush on expiry day
    iv_trap, iv_reason = _check_iv_crush(sig)
    if iv_trap and trap == "TECHNICAL":
        trap = "IV_CRUSH"
        reasons.append(iv_reason)

    # 7. Max pain pull
    mp_trap, mp_reason = _check_max_pain_pull(sig)
    if mp_trap and trap == "TECHNICAL":
        trap = "MAX_PAIN"
        reasons.append(mp_reason)

    # 8. Generic fallback
    if not reasons:
        reasons.append(
            "Momentum did not sustain after entry. Possible causes: "
            "sector rotation, global cues, or thin liquidity."
        )

    return trap, " | ".join(reasons)


# ── Private helpers ───────────────────────────────────────────────────────────


def _check_news_impact(sig):
    """Return description string if a HIGH/MEDIUM event occurred on signal date."""
    try:
        from .models import MarketEvent

        sig_date = sig.generated_at.date()
        events = MarketEvent.objects.filter(
            date=sig_date, severity__in=["HIGH", "MEDIUM"]
        )
        if events.exists():
            names = " + ".join(e.title for e in events[:2])
            return (
                f"Market-moving event on signal day: {names}. "
                f"Big players and FIIs repositioned aggressively ahead of the announcement, "
                f"overwhelming retail-driven technical signals."
            )
    except Exception as e:
        logger.debug(f"News impact check failed: {e}")
    return ""


def _check_stop_hunt(sig):
    """
    Stop hunt = price briefly spiked against signal direction (touching SL zone in
    option-premium space) then immediately reversed.

    We approximate this by looking for 5-minute spot candles with:
      • Lower wick > 2.5× body AND > 0.25% of spot  (for CE — bearish spike)
      • Upper wick > 2.5× body AND > 0.25% of spot  (for PE — bullish spike)
    followed by a recovery in the next 2–4 candles.

    Big players accumulate at these levels by triggering retail stop-losses first,
    then reversing — a textbook institutional stop hunt.
    """
    try:
        import yfinance as yf
        import warnings

        warnings.filterwarnings("ignore")

        ticker = TICKER.get(sig.index, "^NSEI")
        sig_date = sig.generated_at.date()

        df = yf.download(
            ticker,
            period="5d",
            interval="5m",
            progress=False,
            auto_adjust=True,
            timeout=12,
        )
        if df is None or df.empty:
            return False, ""

        import pandas as pd

        df.index = pd.to_datetime(df.index).tz_localize(None)
        day_df = df[df.index.date == sig_date]

        if len(day_df) < 6:
            return False, ""

        spot_ref = float(day_df["Close"].mean())
        min_wick = spot_ref * 0.0025  # 0.25% of spot = meaningful wick

        for i in range(len(day_df) - 4):
            row = day_df.iloc[i]
            o, h, l, c = (
                float(row["Open"]),
                float(row["High"]),
                float(row["Low"]),
                float(row["Close"]),
            )
            body = abs(c - o)

            if sig.direction == "CE":
                # Looking for a bearish spike downward (large lower wick)
                lower_wick = min(o, c) - l
                if lower_wick > max(body * 2.5, min_wick):
                    # Confirm recovery: close 3 candles later is higher than the wick low
                    future_close = float(day_df.iloc[i + 3]["Close"])
                    if future_close > l * 1.0015:
                        t = row.name.strftime("%H:%M")
                        pts = round(lower_wick, 0)
                        return True, (
                            f"Stop hunt at {t} IST — {pts:.0f}-pt downward spike (lower wick "
                            f"{lower_wick:.0f} > body {body:.0f}) then spot recovered. "
                            f"Big players flushed retail longs to accumulate below support."
                        )

            elif sig.direction == "PE":
                # Looking for a bullish spike upward (large upper wick)
                upper_wick = h - max(o, c)
                if upper_wick > max(body * 2.5, min_wick):
                    future_close = float(day_df.iloc[i + 3]["Close"])
                    if future_close < h * 0.9985:
                        t = row.name.strftime("%H:%M")
                        return True, (
                            f"Stop hunt at {t} IST — {upper_wick:.0f}-pt upward spike (upper wick "
                            f"{upper_wick:.0f} > body {body:.0f}) then spot reversed. "
                            f"Big players squeezed retail shorts to build short positions at highs."
                        )

    except Exception as e:
        logger.debug(f"Stop hunt check failed for {sig.index}: {e}")

    return False, ""


def _check_pcr_trap(sig, current_trap):
    """
    Retail crowd trapped on wrong side = contrarian signal.
    CE signal + PCR < 0.65 → 'Bull Trap': everyone is buying calls already,
    which means professional writers (big players) are on the other side.
    """
    trap, reason = current_trap, ""

    if sig.direction == "CE" and sig.pcr < 0.65:
        reason = (
            f"Bull Trap — PCR={sig.pcr:.2f} at signal time. "
            f"PCR below 0.65 means retail traders were already overloaded with call options. "
            f"Large option writers (institutional desks) exploited this imbalance to drive "
            f"spot down and collect premium from trapped call buyers."
        )
        if trap == "TECHNICAL":
            trap = "BULL_TRAP"

    elif sig.direction == "PE" and sig.pcr > 1.45:
        reason = (
            f"Bear Trap — PCR={sig.pcr:.2f} at signal time. "
            f"PCR above 1.45 means retail was excessively hedged with puts. "
            f"Market makers and FIIs squeezed put buyers by pushing spot higher, "
            f"causing rapid put premium decay."
        )
        if trap == "TECHNICAL":
            trap = "BEAR_TRAP"

    return trap, reason


def _check_oi_wall(sig):
    """
    Detect if the signal strike was sitting against a massive OI concentration
    acting as a ceiling (for CE) or floor (for PE).
    Spot price rarely crosses max OI strikes intraday — big players defend them.
    """
    try:
        from optionchain.services import fetch_option_chain

        option_data, spot, _, pcr, max_pain, _, _ = fetch_option_chain(index=sig.index)
        if not option_data:
            return False, ""

        # Find the strike with highest call OI (resistance wall for CE buyers)
        call_wall_strike = max(option_data, key=lambda r: r.get("call_oi", 0))[
            "strikePrice"
        ]
        put_wall_strike = max(option_data, key=lambda r: r.get("put_oi", 0))[
            "strikePrice"
        ]

        step = {"NIFTY": 50, "SENSEX": 100}.get(sig.index, 50)

        if sig.direction == "CE" and abs(sig.strike - call_wall_strike) <= step:
            call_oi = max(
                r["call_oi"]
                for r in option_data
                if r["strikePrice"] == call_wall_strike
            )
            return True, (
                f"OI Wall — strike {sig.strike} is at/near the maximum call OI level "
                f"({call_wall_strike}, OI={call_oi:,}). "
                f"Institutional call writers heavily defended this level, capping upside. "
                f"Spot could not break through the resistance wall."
            )

        if sig.direction == "PE" and abs(sig.strike - put_wall_strike) <= step:
            put_oi = max(
                r["put_oi"] for r in option_data if r["strikePrice"] == put_wall_strike
            )
            return True, (
                f"OI Wall — strike {sig.strike} is at/near the maximum put OI level "
                f"({put_wall_strike}, OI={put_oi:,}). "
                f"Institutional put writers defended this support level aggressively, "
                f"preventing downside breakout."
            )

    except Exception as e:
        logger.debug(f"OI wall check failed: {e}")

    return False, ""


def _check_iv_crush(sig):
    """Expiry day signals are vulnerable to IV crush even when direction is correct."""
    try:
        from optionchain.services import _next_expiry

        sig_date = sig.generated_at.date()
        exp = _next_expiry(sig.index)
        if exp == sig_date:
            return True, (
                f"IV Crush on expiry day — even though spot may have moved in the right direction, "
                f"implied volatility collapsed as expiry approached, eroding option premium faster "
                f"than the spot gain could compensate. "
                f"On expiry days, option premiums decay non-linearly (gamma risk)."
            )
    except Exception as e:
        logger.debug(f"IV crush check failed: {e}")
    return False, ""


def _check_max_pain_pull(sig):
    """
    Max pain = the strike at which option writers lose the least.
    Near expiry, spot tends to drift toward max pain as MMs delta-hedge.
    If signal direction was away from max pain, this force worked against the signal.
    """
    try:
        from optionchain.services import fetch_option_chain, _next_expiry

        _, spot, _, _, max_pain, _, _ = fetch_option_chain(index=sig.index)
        sig_date = sig.generated_at.date()
        exp = _next_expiry(sig.index)
        days_left = (exp - sig_date).days

        if max_pain <= 0 or days_left > 3:
            return False, ""

        step = {"NIFTY": 50, "SENSEX": 100}.get(sig.index, 50)

        # Max pain is above spot → market drifts up → PE signal at risk
        if sig.direction == "PE" and max_pain > spot + step:
            return True, (
                f"Max Pain pull — max pain strike is {max_pain:.0f} (current spot {spot:.0f}), "
                f"meaning option writers benefit from spot moving UP. "
                f"With only {days_left} day(s) to expiry, this gravitational pull worked against "
                f"your PUT position."
            )
        # Max pain is below spot → market drifts down → CE signal at risk
        if sig.direction == "CE" and max_pain < spot - step:
            return True, (
                f"Max Pain pull — max pain strike is {max_pain:.0f} (current spot {spot:.0f}), "
                f"meaning option writers benefit from spot moving DOWN. "
                f"With only {days_left} day(s) to expiry, this gravitational pull worked against "
                f"your CALL position."
            )

    except Exception as e:
        logger.debug(f"Max pain check failed: {e}")

    return False, ""


# ─────────────────────────────────────────────────────────────────────────────
#  3. EVENT SEEDER  (run once via management command or post-migrate signal)
# ─────────────────────────────────────────────────────────────────────────────

def event_dates(event_type):
    """Sorted dates of one event type from _EVENTS_2026 — the single source for
    RBI MPC dates (night_engine / api_views used to keep their own copies and
    had Oct 2026 as the 8th; the hike was announced on 7 Oct)."""
    return sorted(d for d, et, *_ in _EVENTS_2026 if et == event_type)


_EVENTS_2026 = [
    # ── RBI MPC dates (announced dates for 2026) ──
    (
        date(2026, 2, 7),
        "RBI_MPC",
        "RBI MPC Rate Decision — Feb 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 4, 9),
        "RBI_MPC",
        "RBI MPC Rate Decision — Apr 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 6, 6),
        "RBI_MPC",
        "RBI MPC Rate Decision — Jun 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 8, 7),
        "RBI_MPC",
        "RBI MPC Rate Decision — Aug 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 10, 7),
        "RBI_MPC",
        "RBI MPC Rate Decision — Oct 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 12, 5),
        "RBI_MPC",
        "RBI MPC Rate Decision — Dec 2026",
        "HIGH",
        "VOLATILE",
    ),
    # ── US Federal Reserve FOMC + Post-FOMC drift (3 business days after) ──
    # Markets often continue the initial FOMC reaction for 2-3 days after.
    # Post-FOMC days flag: watch USD/INR, global cues, reduce position size 25%.
    (
        date(2026, 1, 29),
        "US_FED",
        "US Fed FOMC Decision — Jan 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 1, 30),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 2, 2),
        "POST_FOMC",
        "Post-FOMC drift day 2 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 3, 19),
        "US_FED",
        "US Fed FOMC Decision — Mar 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 3, 20),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 3, 23),
        "POST_FOMC",
        "Post-FOMC drift day 2 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (date(2026, 5, 7), "US_FED", "US Fed FOMC Decision — May 2026", "HIGH", "VOLATILE"),
    (
        date(2026, 5, 8),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 5, 11),
        "POST_FOMC",
        "Post-FOMC drift day 2 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 18),
        "US_FED",
        "US Fed FOMC Decision — Jun 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 6, 19),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 20),
        "POST_FOMC",
        "Post-FOMC drift day 2 — NIFTY reacts to Fed",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 23),
        "POST_FOMC",
        "Post-FOMC drift day 3 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 7, 30),
        "US_FED",
        "US Fed FOMC Decision — Jul 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 7, 31),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 8, 3),
        "POST_FOMC",
        "Post-FOMC drift day 2 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 17),
        "US_FED",
        "US Fed FOMC Decision — Sep 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 9, 18),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 19),
        "POST_FOMC",
        "Post-FOMC drift day 2 — NIFTY reacts to Fed",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 22),
        "POST_FOMC",
        "Post-FOMC drift day 3 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 5),
        "US_FED",
        "US Fed FOMC Decision — Nov 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 11, 6),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 9),
        "POST_FOMC",
        "Post-FOMC drift day 2 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 17),
        "US_FED",
        "US Fed FOMC Decision — Dec 2026",
        "HIGH",
        "VOLATILE",
    ),
    (
        date(2026, 12, 18),
        "POST_FOMC",
        "Post-FOMC drift day 1 — watch USD/global cues",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 19),
        "POST_FOMC",
        "Post-FOMC drift day 2 — NIFTY reacts to Fed",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 22),
        "POST_FOMC",
        "Post-FOMC drift day 3 — rate expectations",
        "MEDIUM",
        "VOLATILE",
    ),
    # ── US CPI (monthly, ~12th–15th) — affects FII risk appetite ──
    (
        date(2026, 1, 15),
        "US_CPI",
        "US CPI Inflation Data — Jan 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 2, 12),
        "US_CPI",
        "US CPI Inflation Data — Feb 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 3, 12),
        "US_CPI",
        "US CPI Inflation Data — Mar 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 4, 14),
        "US_CPI",
        "US CPI Inflation Data — Apr 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 5, 13),
        "US_CPI",
        "US CPI Inflation Data — May 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 11),
        "US_CPI",
        "US CPI Inflation Data — Jun 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 7, 14),
        "US_CPI",
        "US CPI Inflation Data — Jul 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 8, 13),
        "US_CPI",
        "US CPI Inflation Data — Aug 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 11),
        "US_CPI",
        "US CPI Inflation Data — Sep 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 10, 14),
        "US_CPI",
        "US CPI Inflation Data — Oct 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 12),
        "US_CPI",
        "US CPI Inflation Data — Nov 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 10),
        "US_CPI",
        "US CPI Inflation Data — Dec 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    # ── US Non-Farm Payrolls (first Friday of each month) ──
    (date(2026, 1, 2), "US_NFP", "US NFP Jobs Report — Jan 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 2, 6), "US_NFP", "US NFP Jobs Report — Feb 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 3, 6), "US_NFP", "US NFP Jobs Report — Mar 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 4, 3), "US_NFP", "US NFP Jobs Report — Apr 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 5, 1), "US_NFP", "US NFP Jobs Report — May 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 6, 5), "US_NFP", "US NFP Jobs Report — Jun 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 7, 2), "US_NFP", "US NFP Jobs Report — Jul 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 8, 7), "US_NFP", "US NFP Jobs Report — Aug 2026", "MEDIUM", "VOLATILE"),
    (date(2026, 9, 4), "US_NFP", "US NFP Jobs Report — Sep 2026", "MEDIUM", "VOLATILE"),
    (
        date(2026, 10, 2),
        "US_NFP",
        "US NFP Jobs Report — Oct 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 6),
        "US_NFP",
        "US NFP Jobs Report — Nov 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 4),
        "US_NFP",
        "US NFP Jobs Report — Dec 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    # ── India CPI (~12th–14th of each month) ──
    (
        date(2026, 1, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Dec 2025",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 2, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Jan 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 3, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Feb 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 4, 14),
        "INDIA_CPI",
        "India CPI Inflation Data — Mar 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 5, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Apr 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 12),
        "INDIA_CPI",
        "India CPI Inflation Data — May 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 7, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Jun 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 8, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Jul 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 11),
        "INDIA_CPI",
        "India CPI Inflation Data — Aug 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 10, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Sep 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 13),
        "INDIA_CPI",
        "India CPI Inflation Data — Oct 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 14),
        "INDIA_CPI",
        "India CPI Inflation Data — Nov 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    # ── India Union Budget ──
    (
        date(2026, 2, 1),
        "INDIA_BUDGET",
        "India Union Budget 2026-27",
        "HIGH",
        "VOLATILE",
    ),
    # ── India GDP (quarterly) ──
    (date(2026, 5, 29), "INDIA_GDP", "India GDP Q4 FY26 Data", "MEDIUM", "VOLATILE"),
    (date(2026, 8, 28), "INDIA_GDP", "India GDP Q1 FY27 Data", "MEDIUM", "VOLATILE"),
    (date(2026, 11, 27), "INDIA_GDP", "India GDP Q2 FY27 Data", "MEDIUM", "VOLATILE"),
    # ── Monthly F&O Expiry (last Thursday of each month) ──
    (
        date(2026, 1, 29),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Jan 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 2, 26),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Feb 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 3, 26),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Mar 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 4, 30),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Apr 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 5, 28),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — May 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 6, 25),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Jun 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 7, 30),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Jul 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 8, 27),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Aug 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 9, 24),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Sep 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 10, 29),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Oct 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 11, 26),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Nov 2026",
        "MEDIUM",
        "VOLATILE",
    ),
    (
        date(2026, 12, 24),
        "EXPIRY_MONTHLY",
        "NIFTY Monthly Expiry — Dec 2026",
        "MEDIUM",
        "VOLATILE",
    ),
]


def seed_2026_events():
    """
    Idempotent — inserts events that don't exist yet.
    Call from a management command or Django's post_migrate signal.
    """
    from .models import MarketEvent

    created = 0
    for event_date, etype, title, severity, bias in _EVENTS_2026:
        _, new = MarketEvent.objects.get_or_create(
            date=event_date,
            event_type=etype,
            title=title,
            defaults={"severity": severity, "expected_bias": bias},
        )
        if new:
            created += 1

    logger.info(f"Market events seeded: {created} new events added.")
    return created
