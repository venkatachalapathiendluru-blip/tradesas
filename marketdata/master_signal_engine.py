"""
Master Signal Engine — single brain for TradeAssist.

Aggregates PCR · VIX · OI Walls · FII/DII · Momentum · Max Pain · Pivot
into one scored, quality-graded trade recommendation.

Call  compute_master_signal()  from views instead of _compute_trade_decision().
_compute_trade_decision() now wraps this for backward compatibility.
"""
from __future__ import annotations
import logging
import math
import datetime as dt
from typing import Optional

logger = logging.getLogger(__name__)

# ── Signal weight table ───────────────────────────────────────────
# Weights represent maximum contribution to net_score.
# IV Rank and OI Change share the vix/oi_wall buckets (half-weight only).
_W = {
    "pcr":        18,
    "vix":        15,   # India VIX + IV Rank both use this bucket
    "oi_wall":    15,   # OI Walls + OI Change both use this bucket
    "fii_flow":   12,
    "day_trend":  12,   # Day momentum + Global Cue share this
    "max_pain":   10,
    "pivot":       8,
    "backtest":    5,
    "pattern":     5,
}


# ─────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────

def _quality_grade(conf_pct: int, vix: float, dte: int) -> tuple[str, str, str]:
    """(grade, label, color)"""
    adj = conf_pct
    # Graduated VIX penalty — dangerously high VIX is a hard downgrade
    if vix > 26:      adj -= 30
    elif vix > 24:    adj -= 20
    elif vix > 22:    adj -= 10
    if dte == 0:      adj -= 8
    elif dte <= 2:    adj -= 4
    adj = max(0, min(100, adj))

    if adj >= 82: return "A+", "Institutional Setup", "var(--green)"
    if adj >= 68: return "A",  "Strong Signal",       "var(--green)"
    if adj >= 52: return "B",  "Tradable Setup",      "var(--blue)"
    if adj >= 38: return "C",  "Risky Setup",         "var(--gold)"
    return             "D",  "Avoid Today",          "var(--red)"


def _dynamic_targets(
    direction: str, spot: float, atm: int, step: int,
    vix: float, dte: int, live_pct: float, index: str,
    atm_ce_ltp: float, atm_pe_ltp: float,
) -> tuple[Optional[dict], Optional[dict]]:
    """
    Dynamic SL/T1/T2 multipliers that adapt to VIX + DTE + momentum.
    Replaces hardcoded static multipliers.
    """
    # SL — tighter on expiry / high-vol (IV crush kills buyers fast)
    if dte == 0:      sl_mult = 0.72
    elif dte <= 2:    sl_mult = 0.75
    elif vix > 22:    sl_mult = 0.70
    else:             sl_mult = 0.65

    # T1 — wider on high-vol / trending days (bigger swings available)
    if vix > 22:          t1_mult = 1.70
    elif vix > 18:        t1_mult = 1.55
    elif abs(live_pct) > 1.2: t1_mult = 1.50
    else:                 t1_mult = 1.35

    # T2 adds the same increment again
    t2_mult = t1_mult + (t1_mult - 1.0) * 0.8

    def _build(side: str, ltp: float, strike: int) -> dict:
        ltp = max(ltp, 5.0)
        return {
            "side":     side,
            "strike":   strike,
            "entry_lo": round(ltp * 0.94, 1),
            "entry_hi": round(ltp * 1.06, 1),
            "sl":       round(ltp * sl_mult, 1),
            "t1":       round(ltp * t1_mult, 1),
            "t2":       round(ltp * t2_mult, 1),
        }

    if direction == "BULLISH":
        st = _build("CE", atm_ce_ltp, atm)
        lt_ltp = max(atm_ce_ltp * 0.60, 10)
        lt = _build("CE", lt_ltp, atm + step)
        lt["t1"] = round(lt["t1"] * 1.2, 1)
        lt["t2"] = round(lt["t2"] * 1.2, 1)
        return st, lt

    if direction == "BEARISH":
        st = _build("PE", atm_pe_ltp, atm)
        lt_ltp = max(atm_pe_ltp * 0.60, 10)
        lt = _build("PE", lt_ltp, atm - step)
        lt["t1"] = round(lt["t1"] * 1.2, 1)
        lt["t2"] = round(lt["t2"] * 1.2, 1)
        return st, lt

    return None, None


def _ai_coach(
    direction: str, signals: list[dict],
    vix: float, pcr: float, dte: int, live_pct: float,
    no_trade_reason: Optional[str],
) -> str:
    """Natural-language trading narrative from aggregated signals."""
    if no_trade_reason:
        return (f"Capital protection mode is active today. {no_trade_reason} "
                "Sitting out a bad day is a trade in itself — protect your capital "
                "and wait for a cleaner setup tomorrow.")

    if direction == "NEUTRAL":
        return ("Market signals are mixed today with no clear directional edge. "
                "PCR and OI show balanced positioning between bulls and bears. "
                "Avoid forcing a trade — let the market show its hand first, "
                "ideally after 10:00 AM when the opening noise settles.")

    bull_sigs = [s for s in signals if s["bias"] == "BULLISH"]
    bear_sigs = [s for s in signals if s["bias"] == "BEARISH"]
    lines = []

    if direction == "BULLISH":
        lines.append("The setup favors CE buyers today.")
        if pcr >= 1.2:
            lines.append(
                f"PCR {pcr:.2f} shows excess put writing — "
                "institutional sellers are protecting the downside, "
                "implying the market expects an upside move."
            )
        if live_pct > 0.5:
            lines.append(
                f"Spot is trending +{live_pct:.1f}% today, "
                "confirming the bullish bias with price action."
            )
        if vix < 16:
            lines.append(
                f"VIX {vix:.1f} is low — premiums are cheap "
                "and IV crush risk is minimal for buyers."
            )
        elif vix > 20:
            lines.append(
                f"VIX {vix:.1f} is elevated — use reduced quantity "
                "and keep stop loss tight."
            )
        if dte <= 2:
            lines.append(
                f"Only {dte} day(s) to expiry — time decay is fast. "
                "Enter only on confirmation and book T1 without hesitation."
            )
        lines.append(
            f"{len(bull_sigs)} bullish signal(s) align. "
            "Enter on a dip to the entry zone, not by chasing the current price."
        )
    else:  # BEARISH
        lines.append("The setup favors PE buyers today.")
        if pcr <= 0.85 and pcr > 0:
            lines.append(
                f"PCR {pcr:.2f} shows excess call writing — "
                "bearish positioning from institutional writers."
            )
        if live_pct < -0.5:
            lines.append(
                f"Spot is falling {live_pct:.1f}% today — "
                "momentum supports downside continuation."
            )
        if vix > 20:
            lines.append(
                f"Elevated VIX {vix:.1f} amplifies downside moves — "
                "good for PE buyers if the trend continues."
            )
        if dte <= 2:
            lines.append(
                f"Near expiry ({dte}d) — premiums decay fast. "
                "Book at T1, do not hold for T2."
            )
        lines.append(
            f"{len(bear_sigs)} bearish signal(s) align. "
            "Wait for a small bounce to enter — not at the lows."
        )

    return " ".join(lines)


def _execution_state_from_entry(entry_status: Optional[dict]) -> dict:
    """
    Compute signal lifecycle state from entry_status dict.
    Returns {state, label, color, icon, desc}
    """
    if not entry_status:
        return {"state": "PREPARING", "label": "PREPARING",
                "color": "var(--blue)", "icon": "bi-hourglass-split",
                "desc": "Signal forming — wait for market to open"}

    s = entry_status.get("status", "UNKNOWN")
    m = {
        "EARLY":   ("PREPARING", "var(--blue)",  "bi-hourglass-split",
                    "Premium below entry zone — wait for setup to mature"),
        "VALID":   ("READY",     "var(--green)", "bi-play-circle-fill",
                    "Best entry window is NOW — premium in valid zone"),
        "LATE":    ("ACTIVE",    "var(--gold)",  "bi-lightning-charge-fill",
                    "Slightly late — reduce qty 50%, set tighter SL"),
        "CHASE":   ("INVALIDATED","var(--red)",  "bi-x-octagon-fill",
                    "Premium moved too far — do not chase, wait for re-entry"),
        "EXPIRED": ("EXITED",    "var(--red)",   "bi-flag-fill",
                    "Signal expired — target zone reached, do not enter"),
    }
    state, color, icon, desc = m.get(s, ("UNKNOWN", "var(--t3)", "bi-question-circle", "Check premium manually"))
    return {"state": state, "label": state.replace("_", " "), "color": color, "icon": icon, "desc": desc}


# ─────────────────────────────────────────────────────────────────
# Sub-signal builders
# ─────────────────────────────────────────────────────────────────

def _sig(name: str, key: str, bias: str, value: str, reason: str,
         weight_override: Optional[int] = None) -> dict:
    w = weight_override if weight_override is not None else _W.get(key, 0)
    base_w = _W.get(key, 0)  # full potential weight for denominator
    score = w if bias == "BULLISH" else (-w if bias == "BEARISH" else 0)
    return {"name": name, "bias": bias, "weight": w, "base_weight": base_w,
            "value": value, "reason": reason, "score": score}


def _build_pcr_signal(pcr: float) -> dict:
    if pcr >= 1.35:
        return _sig("PCR", "pcr", "BULLISH", f"{pcr:.2f}",
            f"PCR {pcr:.2f} — strong put writing. Institutional sellers confident in upside. Bullish.")
    if pcr >= 1.15:
        return _sig("PCR", "pcr", "BULLISH", f"{pcr:.2f}",
            f"PCR {pcr:.2f} — moderate put writing. Mild bullish signal.", _W["pcr"] // 2)
    if pcr > 0 and pcr <= 0.70:
        return _sig("PCR", "pcr", "BEARISH", f"{pcr:.2f}",
            f"PCR {pcr:.2f} — heavy call writing. Market expects downside. Bearish.")
    if pcr > 0 and pcr <= 0.85:
        return _sig("PCR", "pcr", "BEARISH", f"{pcr:.2f}",
            f"PCR {pcr:.2f} — slightly bearish call-heavy positioning.", _W["pcr"] // 2)
    return _sig("PCR", "pcr", "NEUTRAL", f"{pcr:.2f}",
        f"PCR {pcr:.2f} — balanced. No clear directional signal.", 0)


def _build_vix_signal(vix: float) -> dict:
    if vix > 22:
        return _sig("India VIX", "vix", "BEARISH", f"{vix:.1f}",
            f"VIX {vix:.1f} > 22 — high fear. Premiums expensive. Risk of IV crush for buyers.")
    if vix > 18:
        return _sig("India VIX", "vix", "NEUTRAL", f"{vix:.1f}",
            f"VIX {vix:.1f} — elevated. Higher IV means wider spreads, use debit spreads.", _W["vix"] // 2)
    if vix < 13:
        return _sig("India VIX", "vix", "BULLISH", f"{vix:.1f}",
            f"VIX {vix:.1f} — very low fear. Options cheap. Ideal conditions for buyers.")
    if vix < 16:
        return _sig("India VIX", "vix", "BULLISH", f"{vix:.1f}",
            f"VIX {vix:.1f} — calm market. Good for option buyers.", _W["vix"] // 2)
    return _sig("India VIX", "vix", "NEUTRAL", f"{vix:.1f}",
        f"VIX {vix:.1f} — normal range. Balanced for buyers and sellers.", 0)


def _build_oi_signal(top_call_oi: list, top_put_oi: list, spot: float) -> Optional[dict]:
    if not (top_call_oi and top_put_oi and spot):
        return None
    ce_wall  = top_call_oi[0]["strike"]; ce_oi = top_call_oi[0]["oi"]
    pe_wall  = top_put_oi[0]["strike"];  pe_oi = top_put_oi[0]["oi"]
    val = f"CE:{ce_wall} PE:{pe_wall}"
    if ce_wall > spot and pe_wall < spot:
        if pe_oi > ce_oi * 1.25:
            return _sig("OI Walls", "oi_wall", "BULLISH", val,
                f"Strong put support at {pe_wall}. Call wall at {ce_wall}. "
                f"Put OI dominates — range {pe_wall}–{ce_wall} with upside bias.")
        if ce_oi > pe_oi * 1.25:
            return _sig("OI Walls", "oi_wall", "BEARISH", val,
                f"Heavy call wall at {ce_wall} — strong ceiling. "
                f"Spot may struggle above {ce_wall}. Bearish OI structure.")
    return _sig("OI Walls", "oi_wall", "NEUTRAL", val,
        f"Balanced OI. Range {pe_wall}–{ce_wall}. No strong directional OI conviction.", 0)


def _build_maxpain_signal(max_pain: float, spot: float) -> Optional[dict]:
    if not (max_pain and spot):
        return None
    diff_pct = (spot - max_pain) / max_pain * 100
    if diff_pct > 1.5:
        return _sig("Max Pain", "max_pain", "BEARISH", f"{max_pain:,.0f}",
            f"Spot {diff_pct:.1f}% above max pain {max_pain:,.0f}. "
            "Gravitational pull back expected as expiry nears.")
    if diff_pct < -1.5:
        return _sig("Max Pain", "max_pain", "BULLISH", f"{max_pain:,.0f}",
            f"Spot {abs(diff_pct):.1f}% below max pain {max_pain:,.0f}. "
            "Upside magnet active — spot tends to drift toward max pain.")
    return _sig("Max Pain", "max_pain", "NEUTRAL", f"{max_pain:,.0f}",
        f"Spot near max pain {max_pain:,.0f}. Options in equilibrium.", 0)


def _build_pivot_signal(pivot: Optional[dict], spot: float) -> Optional[dict]:
    if not (pivot and spot):
        return None
    P = pivot["P"]; R1 = pivot["R1"]; S1 = pivot["S1"]
    if spot > R1:
        return _sig("Pivot", "pivot", "BULLISH", f"R1:{R1}",
            f"Spot {spot:,.0f} above R1 {R1}. Bullish breakout confirmed above resistance.")
    if spot > P:
        return _sig("Pivot", "pivot", "BULLISH", f"PP:{P}",
            f"Spot above pivot {P}. Bullish bias. Next target R1 {R1}.", _W["pivot"] // 2)
    if spot < S1:
        return _sig("Pivot", "pivot", "BEARISH", f"S1:{S1}",
            f"Spot {spot:,.0f} below S1 {S1}. Bearish breakdown confirmed.")
    if spot < P:
        return _sig("Pivot", "pivot", "BEARISH", f"PP:{P}",
            f"Spot below pivot {P}. Bearish pressure. Watch S1 {S1}.", _W["pivot"] // 2)
    return _sig("Pivot", "pivot", "NEUTRAL", f"PP:{P}",
        f"Spot at pivot {P}. Neutral — wait for clear breakout direction.", 0)


def _build_fii_signal(net_flow: float) -> Optional[dict]:
    if not net_flow:
        return None
    if net_flow > 2000:
        return _sig("FII+DII Flow", "fii_flow", "BULLISH", f"+{net_flow:,.0f}Cr",
            f"Institutional buying ₹{net_flow:,.0f}Cr today. Strong smart money inflow — follow the big players.")
    if net_flow > 500:
        return _sig("FII+DII Flow", "fii_flow", "BULLISH", f"+{net_flow:,.0f}Cr",
            f"Moderate institutional buying ₹{net_flow:,.0f}Cr. Supportive for bulls.", _W["fii_flow"] // 2)
    if net_flow < -2000:
        return _sig("FII+DII Flow", "fii_flow", "BEARISH", f"{net_flow:,.0f}Cr",
            f"Heavy institutional selling ₹{abs(net_flow):,.0f}Cr. Strong bearish signal — smart money exiting.")
    if net_flow < -500:
        return _sig("FII+DII Flow", "fii_flow", "BEARISH", f"{net_flow:,.0f}Cr",
            f"Moderate institutional selling ₹{abs(net_flow):,.0f}Cr. Mildly bearish.", _W["fii_flow"] // 2)
    return _sig("FII+DII Flow", "fii_flow", "NEUTRAL", f"{net_flow:+,.0f}Cr",
        f"FII+DII near neutral ₹{net_flow:+,.0f}Cr. Not directional today.", 0)


def _build_momentum_signal(live_pct: float) -> Optional[dict]:
    if abs(live_pct) < 0.1:
        return None
    # Extreme moves: direction is confirmed but chase risk is high — half weight
    if live_pct > 3.0:
        return _sig("Day Momentum", "day_trend", "BULLISH", f"+{live_pct:.1f}%",
            f"Extreme surge +{live_pct:.1f}% — trend confirmed but CHASE RISK is high. "
            "CE premiums are expensive. Wait for a pullback before entering.", _W["day_trend"] // 2)
    if live_pct < -3.0:
        return _sig("Day Momentum", "day_trend", "BEARISH", f"{live_pct:.1f}%",
            f"Extreme fall {live_pct:.1f}% — breakdown confirmed but CHASE RISK is high. "
            "PE premiums are inflated. Wait for a dead-cat bounce before entering.", _W["day_trend"] // 2)
    if live_pct > 1.5:
        return _sig("Day Momentum", "day_trend", "BULLISH", f"+{live_pct:.1f}%",
            f"Spot trending +{live_pct:.1f}% today. Strong momentum — CE buyers have edge. Enter on first pullback.")
    if live_pct > 0.4:
        return _sig("Day Momentum", "day_trend", "BULLISH", f"+{live_pct:.1f}%",
            f"Positive momentum +{live_pct:.1f}%. Moderate bullish bias.", _W["day_trend"] // 2)
    if live_pct < -1.5:
        return _sig("Day Momentum", "day_trend", "BEARISH", f"{live_pct:.1f}%",
            f"Spot falling {live_pct:.1f}% today. Strong downside — PE buyers have edge. Enter on first bounce.")
    if live_pct < -0.4:
        return _sig("Day Momentum", "day_trend", "BEARISH", f"{live_pct:.1f}%",
            f"Negative momentum {live_pct:.1f}%. Moderate bearish bias.", _W["day_trend"] // 2)
    return _sig("Day Momentum", "day_trend", "NEUTRAL", f"{live_pct:+.1f}%",
        f"Minimal movement {live_pct:+.1f}%. No momentum signal yet.", 0)


# ── Signal #16: Intraday Velocity (HOD/LOD distance) ────────────────────────
# Catches sudden falls/rallies that day-change (live_pct) undersells.
# A -1% fall in 20 minutes is far more significant than -1% over 5 hours.
# Reads the rolling_high / rolling_low stored by the signal_orchestrator.
_W["intraday_vel"] = 14   # same weight as MTF — intraday velocity is a strong signal

def _build_intraday_velocity_signal(
    index: str, spot: float,
    day_high: Optional[float] = None, day_low: Optional[float] = None,
) -> Optional[dict]:
    try:
        from django.core.cache import cache
        high = day_high or float(cache.get(f"orchestrator:rolling_high:{index}") or 0)
        low  = day_low  or float(cache.get(f"orchestrator:rolling_low:{index}") or 0)
        if not high or not low or not spot:
            return None
        fall_pct  = (high - spot) / high * 100   # how far below day high
        rally_pct = (spot - low)  / low  * 100   # how far above day low
        if fall_pct >= 1.5:
            return _sig("Intraday Velocity", "intraday_vel", "BEARISH",
                f"-{fall_pct:.1f}% from HOD",
                f"Spot fell {fall_pct:.1f}% from intraday high {high:.0f}. "
                f"Momentum breakdown confirmed — PE buyers have edge.")
        if fall_pct >= 0.4:
            return _sig("Intraday Velocity", "intraday_vel", "BEARISH",
                f"-{fall_pct:.1f}% from HOD",
                f"Spot {fall_pct:.1f}% below intraday high — bearish reversal in play.", _W["intraday_vel"] // 2)
        if rally_pct >= 1.5:
            return _sig("Intraday Velocity", "intraday_vel", "BULLISH",
                f"+{rally_pct:.1f}% from LOD",
                f"Spot rallied {rally_pct:.1f}% from intraday low {low:.0f}. "
                f"Recovery confirmed — CE buyers have edge.")
        if rally_pct >= 0.4:
            return _sig("Intraday Velocity", "intraday_vel", "BULLISH",
                f"+{rally_pct:.1f}% from LOD",
                f"Spot {rally_pct:.1f}% above intraday low — bullish drift.", _W["intraday_vel"] // 2)
    except Exception:
        pass
    return None


# ── Signal #3b: Multi-Timeframe Confluence ───────────────────────────────────
# Module-level cache to avoid calling yfinance on every 3s refresh
_MTF_CACHE: dict = {}    # index → (epoch, signal_dict)
_MTF_TTL = 22 * 60       # 22 min — matches the 20-min Celery signal tick so the
                         # next tick reuses the cached yfinance result instead of
                         # paying ~1s per index on every run (was 5 min: always cold)

_MTF_TICKER = {
    "NIFTY":     "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX":    "^BSESN",
}
_W["mtf"] = 14   # significant weight — trend confluence is a strong filter


def _mtf_ema_bias(close, fast=9, slow=21) -> str:
    """Return BULLISH/BEARISH/NEUTRAL from EMA fast/slow crossover."""
    if len(close) < slow + 2:
        return "NEUTRAL"
    ema_f = float(close.ewm(span=fast, adjust=False).mean().iloc[-1])
    ema_s = float(close.ewm(span=slow, adjust=False).mean().iloc[-1])
    if ema_f > ema_s * 1.0005:
        return "BULLISH"
    if ema_f < ema_s * 0.9995:
        return "BEARISH"
    return "NEUTRAL"


def _build_mtf_signal(index: str) -> Optional[dict]:
    """
    Multi-timeframe EMA confluence: 5-min + 15-min + daily.
    All 3 agree → HIGH weight signal.
    2/3 agree → MEDIUM weight.
    Conflict → NEUTRAL (no edge, don't trade).

    Result cached 5 min to avoid spamming yfinance.
    """
    import time as _t
    now = _t.time()
    cached = _MTF_CACHE.get(index)
    if cached and (now - cached[0]) < _MTF_TTL:
        return cached[1]

    try:
        import yfinance as _yf
        import warnings as _w
        _w.filterwarnings("ignore")

        ticker = _MTF_TICKER.get(index, "^NSEI")

        # 5-min: last 1 day
        d5  = _yf.download(ticker, period="1d",  interval="5m",
                           progress=False, auto_adjust=True, timeout=8)
        # 15-min: last 5 days
        d15 = _yf.download(ticker, period="5d",  interval="15m",
                           progress=False, auto_adjust=True, timeout=8)
        # Daily: last 60 days
        d1d = _yf.download(ticker, period="60d", interval="1d",
                           progress=False, auto_adjust=True, timeout=8)

        if d5 is None or len(d5) < 10:
            return None
        if d15 is None or len(d15) < 10:
            return None
        if d1d is None or len(d1d) < 15:
            return None

        # Flatten MultiIndex columns if present (yfinance sometimes does this)
        for df in (d5, d15, d1d):
            if hasattr(df.columns, "droplevel"):
                try:
                    df.columns = df.columns.droplevel(1)
                except Exception:
                    pass

        b5  = _mtf_ema_bias(d5["Close"].dropna())
        b15 = _mtf_ema_bias(d15["Close"].dropna())
        b1d = _mtf_ema_bias(d1d["Close"].dropna())

        biases = [b5, b15, b1d]
        bulls  = biases.count("BULLISH")
        bears  = biases.count("BEARISH")
        labels = {"BULLISH": "↑", "BEARISH": "↓", "NEUTRAL": "—"}
        val    = f"5m{labels[b5]} 15m{labels[b15]} D{labels[b1d]}"

        if bulls == 3:
            result = _sig("Multi-TF", "mtf", "BULLISH", val,
                f"ALL 3 timeframes BULLISH (5min+15min+daily EMAs aligned). "
                "Strongest entry condition for CE buyers.", _W["mtf"])
        elif bears == 3:
            result = _sig("Multi-TF", "mtf", "BEARISH", val,
                f"ALL 3 timeframes BEARISH (5min+15min+daily EMAs aligned). "
                "Strongest entry condition for PE buyers.", _W["mtf"])
        elif bulls == 2:
            # Which timeframe disagrees?
            conflict = next(tf for tf, b in zip(["5min","15min","daily"], biases) if b != "BULLISH")
            result = _sig("Multi-TF", "mtf", "BULLISH", val,
                f"2/3 timeframes BULLISH. {conflict} not yet aligned — wait for confirmation "
                "or enter with reduced size.", _W["mtf"] // 2)
        elif bears == 2:
            conflict = next(tf for tf, b in zip(["5min","15min","daily"], biases) if b != "BEARISH")
            result = _sig("Multi-TF", "mtf", "BEARISH", val,
                f"2/3 timeframes BEARISH. {conflict} not yet aligned — wait for confirmation "
                "or enter with reduced size.", _W["mtf"] // 2)
        else:
            result = _sig("Multi-TF", "mtf", "NEUTRAL", val,
                f"Timeframes CONFLICTING (5min:{b5} 15min:{b15} Daily:{b1d}). "
                "No edge when timeframes disagree — wait for alignment before buying options.", 0)

        _MTF_CACHE[index] = (now, result)
        logger.info("MTF %s: 5m=%s 15m=%s D=%s → %s", index, b5, b15, b1d, result["bias"])
        return result

    except Exception as _e:
        logger.debug("MTF signal skipped for %s: %s", index, _e)
        return None


def _build_backtest_signal(winrate: Optional[float]) -> Optional[dict]:
    if winrate is None:
        return None
    if winrate >= 65:
        return _sig("Backtest", "backtest", "BULLISH", f"{winrate:.0f}%",
            f"Historical win rate {winrate:.0f}% for similar setups. Data-backed edge confirmed.")
    if winrate >= 50:
        return _sig("Backtest", "backtest", "NEUTRAL", f"{winrate:.0f}%",
            f"Backtest shows {winrate:.0f}% win rate. Marginal edge — proceed carefully.", 0)
    return _sig("Backtest", "backtest", "BEARISH", f"{winrate:.0f}%",
        f"Only {winrate:.0f}% win rate historically. Weak edge for this type of setup.")


# ── Signal #15: Sensibull (unusual flow + IV percentile) ─────────────────────

def _build_sensibull_signal(index: str) -> Optional[dict]:
    """
    Proxy to external_feeds.get_sensibull_signal().
    Returns None silently when SENSIBULL_API_KEY not set.
    """
    try:
        from marketdata.external_feeds import get_sensibull_signal
        return get_sensibull_signal(index)
    except Exception as _e:
        logger.debug("Sensibull proxy error for %s: %s", index, _e)
        return None


# ── Signal #13: Orderflow (CVD + Footprint + VWAP + OI Flow) ─────────────────

def _build_orderflow_signal(index: str) -> Optional[dict]:
    """
    Reads the Option Buyer Cockpit score from traps/signal_composer.py.
    5 conditions: VWAP, CVD, Footprint, OI change, POC.
    Score ≥4 → strong directional signal. Score ≤2 → NEUTRAL.
    """
    try:
        from traps.signal_composer import get_trading_signal
        sig = get_trading_signal(index)
        if not sig or not sig.get("has_data"):
            return None

        direction = sig.get("signal", "WAIT")   # CE_BUY / PE_BUY / WAIT
        score = int(sig.get("score", 0))
        total = int(sig.get("max_score", 5))
        conds_text = f"{score}/{total} conditions"

        if direction == "CE_BUY" and score >= 4:
            return _sig("Orderflow", "oi_wall", "BULLISH", conds_text,
                f"Orderflow BULLISH: CVD rising, CE buy-imbalances, spot above VWAP. "
                f"{conds_text} aligned — buyers hitting the ask on calls.",
                _W["oi_wall"] if score == 5 else _W["oi_wall"] // 2)
        if direction == "CE_BUY" and score == 3:
            return _sig("Orderflow", "oi_wall", "BULLISH", conds_text,
                f"Mild bullish orderflow ({conds_text}). CVD trending up but not all gates open.",
                _W["oi_wall"] // 3)
        if direction == "PE_BUY" and score >= 4:
            return _sig("Orderflow", "oi_wall", "BEARISH", conds_text,
                f"Orderflow BEARISH: CVD falling, PE buy-imbalances, spot below VWAP. "
                f"{conds_text} aligned — sellers hitting the bid, buyers loading PEs.",
                _W["oi_wall"] if score == 5 else _W["oi_wall"] // 2)
        if direction == "PE_BUY" and score == 3:
            return _sig("Orderflow", "oi_wall", "BEARISH", conds_text,
                f"Mild bearish orderflow ({conds_text}). CVD falling but not all gates open.",
                _W["oi_wall"] // 3)
        return _sig("Orderflow", "oi_wall", "NEUTRAL", conds_text,
            f"Orderflow mixed ({conds_text}). CVD undecided — no edge from volume analysis.", 0)
    except Exception as _e:
        logger.debug("Orderflow signal skipped for %s: %s", index, _e)
        return None


# ── AI Signals: Claude Opus + Google Gemini 2.5 consensus ────────────────────
# Two independent AI models vote on the trade. If they agree → high weight.
# If they disagree → neutral (conflicting opinions = no edge = wait).
# Cache: 20 min per index to avoid API costs on every page refresh.
# MARKET HOURS ONLY: API calls blocked outside 9:00 AM – 3:30 PM IST on weekdays.
_AI_CACHE: dict = {}        # index → (epoch, claude_signal_dict)
_GEMINI_CACHE: dict = {}    # index → (epoch, gemini_signal_dict)
_AI_CACHE_TTL = 20 * 60     # 20 minutes


def _is_market_hours() -> bool:
    """True only during NSE live trading hours: Mon–Fri 9:00 AM – 3:30 PM IST."""
    import datetime, pytz
    now = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:      # Sat/Sun
        return False
    mins = now.hour * 60 + now.minute
    return 540 <= mins <= 930   # 9:00 AM (540) to 3:30 PM (930)

_AI_SYSTEM_PROMPT = (
    "You are an expert Indian F&O option buyer with 15 years of NSE trading experience. "
    "You specialise in intraday NIFTY/SENSEX/BANKNIFTY option buying. "
    "Always reply with ONLY valid JSON. No markdown, no explanation outside JSON."
)

def _build_ai_prompt(index, direction, conf_pct, signals, spot, vix, pcr, live_pct):
    bull = [s["name"] for s in signals if s["bias"] == "BULLISH"]
    bear = [s["name"] for s in signals if s["bias"] == "BEARISH"]
    return (
        f"Analyse {index} for an intraday F&O option buy trade.\n\n"
        f"Market data: Spot={spot:.0f} India_VIX={vix:.1f} PCR={pcr:.2f} DayChange={live_pct:+.1f}%\n"
        f"Signal engine verdict: {direction} at {conf_pct}% confidence\n"
        f"Bullish signals firing: {', '.join(bull) or 'none'}\n"
        f"Bearish signals firing: {', '.join(bear) or 'none'}\n\n"
        f"Give your INDEPENDENT verdict as a 15-year Indian option buyer.\n"
        f'Return ONLY this JSON (no other text): '
        f'{{"direction":"BULLISH"|"BEARISH"|"NEUTRAL","confidence":0-100,"reason":"max 12 words"}}'
    )


def _parse_ai_json(text: str) -> dict:
    """Extract and parse JSON from an AI response string."""
    import json as _json
    text = text.strip()
    if "{" in text:
        text = text[text.index("{"):text.rindex("}")+1]
    return _json.loads(text)


def _build_ai_signal(
    index: str,
    direction: str,
    conf_pct: int,
    signals: list,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,
) -> Optional[dict]:
    """
    Claude Opus: primary AI verdict on the trade.
    Opus used for highest quality financial reasoning.
    Only called during market hours (9:00–3:30 IST) to avoid wasting API credits.
    Cost: ~₹200-300/month with prompt caching enabled.
    Cache: 20 min per index.
    """
    import time as _time
    now = _time.time()
    cached = _AI_CACHE.get(index)
    if cached and (now - cached[0]) < _AI_CACHE_TTL:
        return cached[1]

    # Only call API during live market hours — saves credits, no value outside hours
    if not _is_market_hours():
        logger.debug("Claude skipped (outside market hours): %s", index)
        return None

    try:
        import os
        import anthropic

        try:
            from django.conf import settings as _s
            key = getattr(_s, "ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")
        except Exception:
            key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            return None

        prompt = _build_ai_prompt(index, direction, conf_pct, signals, spot, vix, pcr, live_pct)
        client = anthropic.Anthropic(api_key=key)
        resp = client.messages.create(
            model="claude-opus-4-8",
            max_tokens=100,
            timeout=8,
            system=[{
                "type": "text",
                "text": _AI_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": prompt}],
        )
        data = _parse_ai_json(resp.content[0].text)

        ai_dir  = str(data.get("direction", "NEUTRAL")).upper()
        ai_conf = int(data.get("confidence", 50))
        ai_rsn  = str(data.get("reason", "Claude analysis"))[:80]

        bias, weight = "NEUTRAL", 0
        if ai_dir == "BULLISH" and ai_conf >= 60:
            bias, weight = "BULLISH", (10 if ai_conf >= 75 else 6)
        elif ai_dir == "BEARISH" and ai_conf >= 60:
            bias, weight = "BEARISH", (10 if ai_conf >= 75 else 6)

        result = _sig("AI·Claude", "pattern", bias,
                      f"{ai_dir[:4]} {ai_conf}%", f"Claude: {ai_rsn}", weight)
        _AI_CACHE[index] = (now, result)
        logger.info("Claude signal %s: %s conf=%d — %s", index, ai_dir, ai_conf, ai_rsn)
        return result

    except Exception as _e:
        logger.debug("Claude AI signal skipped for %s: %s", index, _e)
        return None


def _build_gemini_signal(
    index: str,
    direction: str,
    conf_pct: int,
    signals: list,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,
) -> Optional[dict]:
    """
    Google Gemini 2.5 Flash: free second-opinion AI signal.
    Free tier: 1,500 calls/day (enough for 3 indices × 20 calls/day).
    Only called during market hours (9:00–3:30 IST) to conserve quota.
    Cache: 20 min per index (same TTL as Claude).
    """
    import time as _time
    now = _time.time()
    cached = _GEMINI_CACHE.get(index)
    if cached and (now - cached[0]) < _AI_CACHE_TTL:
        return cached[1]

    # Only call API during live market hours
    if not _is_market_hours():
        logger.debug("Gemini skipped (outside market hours): %s", index)
        return None

    try:
        import os
        try:
            from django.conf import settings as _s
            key = getattr(_s, "GEMINI_API_KEY", "") or os.environ.get("GEMINI_API_KEY", "")
        except Exception:
            key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            return None

        from google import genai
        from google.genai import types as gtypes
        client = genai.Client(api_key=key)

        prompt = _build_ai_prompt(index, direction, conf_pct, signals, spot, vix, pcr, live_pct)
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                system_instruction=_AI_SYSTEM_PROMPT,
                max_output_tokens=200,
                temperature=0.2,
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        data = _parse_ai_json(resp.text)

        ai_dir  = str(data.get("direction", "NEUTRAL")).upper()
        ai_conf = int(data.get("confidence", 50))
        ai_rsn  = str(data.get("reason", "Gemini analysis"))[:80]

        bias, weight = "NEUTRAL", 0
        if ai_dir == "BULLISH" and ai_conf >= 60:
            bias, weight = "BULLISH", (10 if ai_conf >= 75 else 6)
        elif ai_dir == "BEARISH" and ai_conf >= 60:
            bias, weight = "BEARISH", (10 if ai_conf >= 75 else 6)

        result = _sig("AI·Gemini", "pattern", bias,
                      f"{ai_dir[:4]} {ai_conf}%", f"Gemini: {ai_rsn}", weight)
        _GEMINI_CACHE[index] = (now, result)
        logger.info("Gemini signal %s: %s conf=%d — %s", index, ai_dir, ai_conf, ai_rsn)
        return result

    except ImportError:
        logger.debug("google-genai not installed. Run: pip install google-genai")
        return None
    except Exception as _e:
        logger.debug("Gemini signal skipped for %s: %s", index, _e)
        return None


def _build_iv_rank_signal(vix: float) -> Optional[dict]:
    """
    IV Rank based on INDIA VIX historical range (approx 9–28).
    Low IV = cheap options = ideal for buyers.
    High IV = expensive options = IV crush risk, avoid buying.
    """
    iv_rank = round(max(0, min(100, (vix - 9.1) / (27.9 - 9.1) * 100)))
    if iv_rank <= 20:
        return _sig("IV Rank", "vix", "BULLISH", f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options are CHEAP. Ideal for buyers: low IV crush risk, good risk/reward.",
            _W["vix"] // 2)
    if iv_rank <= 40:
        return _sig("IV Rank", "vix", "BULLISH", f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options reasonably priced. Buyers have acceptable edge.",
            _W["vix"] // 3)
    if iv_rank >= 75:
        return _sig("IV Rank", "vix", "BEARISH", f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options EXPENSIVE. High IV crush risk for buyers. Reduce quantity.",
            _W["vix"] // 2)
    if iv_rank >= 60:
        return _sig("IV Rank", "vix", "BEARISH", f"{iv_rank}%",
            f"IV Rank {iv_rank}% — elevated IV. Buyers pay inflated premium; use smaller size.",
            _W["vix"] // 3)
    return _sig("IV Rank", "vix", "NEUTRAL", f"{iv_rank}%",
        f"IV Rank {iv_rank}% — normal. Neither cheap nor expensive for buyers.", 0)


def _build_oi_change_signal(top_call_oi: list, top_put_oi: list, option_data: list) -> Optional[dict]:
    """
    OI Change direction — are new positions being ADDED (trend strengthening)
    or squared off (trend reversing)?
    Uses call_oi_change vs put_oi_change from option chain data.
    """
    if not option_data:
        return None
    try:
        total_ce_chg = sum(float(r.get("call_oi_change", 0) or 0) for r in option_data)
        total_pe_chg = sum(float(r.get("put_oi_change", 0) or 0) for r in option_data)
        net = total_pe_chg - total_ce_chg  # +ve = puts building (bullish) -ve = calls building (bearish)
        if abs(net) < 50000:  # below noise floor
            return _sig("OI Change", "oi_wall", "NEUTRAL", "Flat",
                "OI changes are minimal — no strong directional conviction from new positions.", 0)
        if net > 500000:
            return _sig("OI Change", "oi_wall", "BULLISH", f"+{net/100000:.1f}L PE",
                f"Put OI building strongly (+{net/100000:.1f}L net). Writers selling puts = bullish conviction.",
                _W["oi_wall"] // 2)
        if net > 100000:
            return _sig("OI Change", "oi_wall", "BULLISH", f"+{net/100000:.1f}L PE",
                f"More put OI added than calls (+{net/100000:.1f}L). Mild bullish OI flow.",
                _W["oi_wall"] // 3)
        if net < -500000:
            return _sig("OI Change", "oi_wall", "BEARISH", f"+{abs(net)/100000:.1f}L CE",
                f"Call OI building strongly (+{abs(net)/100000:.1f}L net). Writers selling calls = bearish.",
                _W["oi_wall"] // 2)
        if net < -100000:
            return _sig("OI Change", "oi_wall", "BEARISH", f"+{abs(net)/100000:.1f}L CE",
                f"More call OI added than puts. Mild bearish OI flow.",
                _W["oi_wall"] // 3)
        return _sig("OI Change", "oi_wall", "NEUTRAL", "Balanced",
            "OI changes balanced between calls and puts — no directional conviction.", 0)
    except Exception:
        return None


def _build_banknifty_signal(banknifty_pct: Optional[float] = None) -> Optional[dict]:
    """
    BankNifty leads NIFTY 70-80% of the time.
    A strong BankNifty trend gives directional confirmation.
    """
    if banknifty_pct is None or abs(banknifty_pct) < 0.2:
        return None
    if banknifty_pct >= 1.0:
        return _sig("Bank Nifty", "day_trend", "BULLISH", f"+{banknifty_pct:.1f}%",
            f"BankNifty surging +{banknifty_pct:.1f}% — financials leading; strong confirmation for NIFTY bulls.",
            _W["day_trend"] // 2)
    if banknifty_pct >= 0.5:
        return _sig("Bank Nifty", "day_trend", "BULLISH", f"+{banknifty_pct:.1f}%",
            f"BankNifty positive +{banknifty_pct:.1f}% — mild confirmation for bullish bias.",
            _W["day_trend"] // 3)
    if banknifty_pct <= -1.0:
        return _sig("Bank Nifty", "day_trend", "BEARISH", f"{banknifty_pct:.1f}%",
            f"BankNifty falling {banknifty_pct:.1f}% — financials weak; bearish pressure on NIFTY.",
            _W["day_trend"] // 2)
    if banknifty_pct <= -0.5:
        return _sig("Bank Nifty", "day_trend", "BEARISH", f"{banknifty_pct:.1f}%",
            f"BankNifty negative {banknifty_pct:.1f}% — mild bearish confirmation.",
            _W["day_trend"] // 3)
    return None


def _build_global_cue_signal(gift_nifty_change_pct: Optional[float] = None) -> Optional[dict]:
    """
    SGX/Gift Nifty pre-market gap signal.
    A positive gap suggests bullish open; negative gap = bearish open.
    Only relevant before market open (used as a leading indicator).
    """
    if gift_nifty_change_pct is None:
        return None
    pct = float(gift_nifty_change_pct)
    if pct > 0.5:
        return _sig("Global Cue", "day_trend", "BULLISH", f"+{pct:.1f}%",
            f"Gift Nifty / SGX up {pct:.1f}% — bullish global cue. Expect gap-up open.",
            _W["day_trend"] // 2)
    if pct < -0.5:
        return _sig("Global Cue", "day_trend", "BEARISH", f"{pct:.1f}%",
            f"Gift Nifty / SGX down {pct:.1f}% — bearish global cue. Expect gap-down open.",
            _W["day_trend"] // 2)
    return _sig("Global Cue", "day_trend", "NEUTRAL", f"{pct:+.1f}%",
        f"Gift Nifty near flat ({pct:+.1f}%). Neutral global cue — domestic factors dominate.", 0)


# ─────────────────────────────────────────────────────────────────
# Standalone helpers (can be called from views independently)
# ─────────────────────────────────────────────────────────────────

def capital_sizing(quality_grade: str) -> dict:
    """How much capital to deploy based on signal quality."""
    table = {
        "A+": {"pct": 100, "label": "Full Size",   "desc": "Institutional-grade setup — use your full planned capital."},
        "A":  {"pct": 70,  "label": "70% Size",    "desc": "Strong signal — slightly reduced for safety."},
        "B":  {"pct": 50,  "label": "Half Size",   "desc": "Moderate setup — halve your normal quantity."},
        "C":  {"pct": 25,  "label": "Quarter Size","desc": "Risky setup — 1 lot only, very tight SL, exit at T1."},
        "D":  {"pct": 10,  "label": "Min Lot",     "desc": "Weak signal — 1 lot minimum, cut loss quickly. Grade D = high risk."},
    }
    s = table.get(quality_grade, table["B"])
    s["grade"] = quality_grade
    return s


def market_stability_index(vix: float, pcr: float, live_pct: float, dte: int) -> dict:
    """Score market stability 0–100 and label it."""
    score = 75  # baseline
    if vix > 22:      score -= 25
    elif vix > 18:    score -= 15
    elif vix < 13:    score += 10

    if abs(live_pct) > 2.5:  score -= 12  # too volatile
    elif abs(live_pct) < 0.2 and dte > 3: score -= 5  # dead market

    if dte == 0:   score -= 22
    elif dte <= 2: score -= 12

    pcr_dist = abs((pcr or 1.0) - 1.0)
    score -= min(12, int(pcr_dist * 15))

    score = max(0, min(100, score))

    if score >= 75:  label, color, icon = "STABLE",   "var(--green)", "bi-shield-check"
    elif score >= 55: label, color, icon = "MODERATE", "var(--blue)",  "bi-shield-half"
    elif score >= 35: label, color, icon = "UNSTABLE", "var(--gold)",  "bi-exclamation-triangle"
    else:             label, color, icon = "DANGEROUS","var(--red)",   "bi-shield-x"

    bullets = []
    if vix < 16:   bullets.append({"ok": True,  "text": f"VIX {vix:.1f} — calm market"})
    elif vix > 20: bullets.append({"ok": False, "text": f"VIX {vix:.1f} — elevated fear"})
    if dte == 0:   bullets.append({"ok": False, "text": "Expiry day — extreme decay risk"})
    elif dte <= 2: bullets.append({"ok": False, "text": f"Only {dte}d to expiry — high theta"})
    else:          bullets.append({"ok": True,  "text": f"{dte} days to expiry — time buffer"})
    if pcr and pcr >= 1.1: bullets.append({"ok": True,  "text": f"PCR {pcr:.2f} — balanced OI"})
    elif pcr and pcr < 0.85: bullets.append({"ok": False, "text": f"PCR {pcr:.2f} — bearish OI"})
    if abs(live_pct) < 0.8: bullets.append({"ok": True, "text": "Spot movement controlled"})
    elif abs(live_pct) > 2: bullets.append({"ok": False, "text": "High intraday volatility"})

    return {"score": score, "label": label, "color": color, "icon": icon, "bullets": bullets}


def premium_heat(velocity_5m_pct: float) -> dict:
    """Classify premium movement into a heat level."""
    v = abs(velocity_5m_pct)
    if v > 18:
        return {"heat": "OVERHEATED", "label": "OVERHEATED",
                "color": "var(--red)", "css": "heat-overheated",
                "desc": "Premium spiking — high chase risk. Wait for cooldown."}
    if v > 8:
        return {"heat": "HOT", "label": "HOT",
                "color": "var(--gold)", "css": "heat-hot",
                "desc": "Strong momentum. Enter carefully at lower end of zone."}
    if v > 2:
        return {"heat": "WARM", "label": "WARM",
                "color": "var(--green)", "css": "heat-warm",
                "desc": "Healthy premium movement. Good entry conditions."}
    return {"heat": "COOL", "label": "COOL",
            "color": "var(--blue)", "css": "heat-cool",
            "desc": "Premium slow or stable. Wait for momentum before entry."}


def signal_maturity(entry_status_key: str) -> dict:
    """Signal lifecycle stage from entry_status."""
    m = {
        "EARLY":   ("EARLY",     "Fresh Breakout",    "var(--blue)", "Signal just forming — optimal entry ahead."),
        "VALID":   ("CONFIRMED", "Confirmed Setup",   "var(--green)","Best entry moment — signal validated by price."),
        "LATE":    ("EXTENDED",  "Extended Move",     "var(--gold)", "Risk increasing — reduce size 50%, tighter SL."),
        "CHASE":   ("EXHAUSTED", "Signal Exhausted",  "var(--red)",  "Move over — wait for pullback or next signal."),
        "EXPIRED": ("EXHAUSTED", "Signal Expired",    "var(--red)",  "Target already reached — do not enter now."),
        "UNKNOWN": ("EARLY",     "Forming",           "var(--t3)",   "Check live premium before acting."),
    }
    k = entry_status_key or "UNKNOWN"
    s, label, color, desc = m.get(k, m["UNKNOWN"])
    return {"stage": s, "label": label, "color": color, "desc": desc}


def session_phase(ist_hour: int, ist_minute: int) -> dict:
    """Classify current market session into a trading phase."""
    t = ist_hour * 60 + ist_minute
    phases = [
        (9*60+15,  "PRE_OPEN",         "Pre-Market",       "var(--t3)",   "bi-moon-stars",
         "Market not open yet. Review signals and prepare your plan."),
        (9*60+30,  "VOLATILE_OPEN",    "Volatile Open",    "var(--red)",  "bi-lightning-charge-fill",
         "9:15–9:30 is the most dangerous window. Do NOT trade the open."),
        (11*60,    "TREND_FORMATION",  "Trend Formation",  "var(--green)","bi-graph-up-arrow",
         "Best entry window. Trend establishing — buy on first pullback."),
        (13*60,    "STABLE_TREND",     "Stable Trend",     "var(--blue)", "bi-activity",
         "Second entry window if original setup still holds. Manage open positions."),
        (14*60+30, "SLOW_DECAY",       "Slow Decay",       "var(--gold)", "bi-hourglass-split",
         "Theta increasing. Book profits on open trades. No fresh entries."),
        (15*60+30, "EXIT_ZONE",        "Exit Zone",        "var(--red)",  "bi-flag-fill",
         "Exit ALL positions. Do NOT enter new trades this late."),
        (999*60,   "CLOSED",           "Market Closed",    "var(--t3)",   "bi-moon",
         "Market closed. Review today's trades and plan for tomorrow."),
    ]
    for cutoff, phase, label, color, icon, desc in phases:
        if t < cutoff:
            return {"phase": phase, "label": label, "color": color, "icon": icon, "desc": desc}
    return {"phase": "CLOSED", "label": "Market Closed", "color": "var(--t3)",
            "icon": "bi-moon", "desc": "Market closed."}


def missed_entry_recovery(
    current_premium: float, entry_hi: float, t1: float, direction: str, spot: float
) -> Optional[dict]:
    """
    When the premium has moved past the entry zone, suggest a re-entry
    level on pullback instead of just showing CHASE RISK.
    """
    if not current_premium or not entry_hi or current_premium <= entry_hi * 1.15:
        return None
    # Ideal re-entry: pull back into the upper half of the original entry zone
    re_lo = round(entry_hi * 0.98, 1)
    re_hi = round(entry_hi * 1.08, 1)
    return {
        "has_recovery": True,
        "re_entry_lo": re_lo,
        "re_entry_hi": re_hi,
        "message": f"Wait for premium to pull back to ₹{re_lo}–{re_hi} before entering. Do NOT chase.",
    }


# ─────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────

def compute_master_signal(
    index: str,
    spot: float,
    vix: float,
    pcr: Optional[float],
    max_pain: Optional[float],
    top_call_oi: list,
    top_put_oi: list,
    pivot: Optional[dict],
    dte: int,
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    step: int,
    net_flow: Optional[float],
    live_pct: float,
    option_data: list,
    backtest_winrate: Optional[float] = None,
    gift_nifty_change_pct: Optional[float] = None,
    banknifty_change_pct: Optional[float] = None,
    ema20: Optional[float] = None,
    day_high: Optional[float] = None,
    day_low: Optional[float] = None,
) -> dict:
    """
    Aggregate all signals into a single master recommendation dict.
    Template-compatible: same keys as the old _compute_trade_decision() dict
    PLUS new keys: quality_grade, quality_label, quality_color,
                   ai_coach, no_trade_reason, why_bullets, net_score.
    """
    vix_f = float(vix or 15.0)
    pcr_f = float(pcr or 0)
    nf    = float(net_flow or 0)
    atm   = round(spot / step) * step if spot else 0

    # ── Collect sub-signals ──────────────────────────────────────
    # PCR with momentum-aware override: during strong intraday moves, PCR lags
    # OI prints by 15-30 min. Neutralize when either net change OR HOD pullback is large.
    _fall_from_hod = (day_high - spot) / day_high * 100 if day_high and spot and day_high > spot else 0.0
    _rally_from_lod = (spot - day_low) / day_low * 100 if day_low and spot and spot > day_low else 0.0
    _pcr_sig = _build_pcr_signal(pcr_f)
    if (live_pct <= -1.0 or _fall_from_hod >= 0.4) and _pcr_sig and _pcr_sig["bias"] == "BULLISH":
        _pcr_sig = _sig("PCR", "pcr", "NEUTRAL", _pcr_sig["value"],
            f"PCR {pcr_f:.2f} bullish but overridden — spot {'-'+str(round(live_pct,1))+'%' if live_pct <= -1 else str(round(_fall_from_hod,1))+'% off HOD'} "
            f"(OI lags price by 15-30 min during sudden moves). Neutral.", 0)
    elif (live_pct >= 1.0 or _rally_from_lod >= 0.4) and _pcr_sig and _pcr_sig["bias"] == "BEARISH":
        _pcr_sig = _sig("PCR", "pcr", "NEUTRAL", _pcr_sig["value"],
            f"PCR {pcr_f:.2f} bearish but overridden — spot +{live_pct:.1f}% "
            f"(OI lags price by 15-30 min during sudden moves). Neutral.", 0)

    raw: list[Optional[dict]] = [
        _pcr_sig,
        _build_vix_signal(vix_f),
        _build_iv_rank_signal(vix_f),
        _build_oi_signal(top_call_oi, top_put_oi, spot),
        _build_oi_change_signal(top_call_oi, top_put_oi, option_data),
        _build_maxpain_signal(float(max_pain) if max_pain else 0, spot),
        _build_pivot_signal(pivot, spot),
        _build_fii_signal(nf),
        _build_momentum_signal(live_pct),
        _build_banknifty_signal(banknifty_change_pct),
        _build_global_cue_signal(gift_nifty_change_pct),
        _build_backtest_signal(backtest_winrate),
        _build_orderflow_signal(index),    # #13: CVD+Footprint+VWAP (live)
        _build_mtf_signal(index),          # #14: 5min+15min+daily EMA confluence
        _build_sensibull_signal(index),    # #15: unusual flow + IV percentile (paid)
        _build_intraday_velocity_signal(index, spot, day_high=day_high, day_low=day_low),  # #16: HOD/LOD distance (fast fall/rally)
    ]
    signals = [s for s in raw if s is not None]

    # ── Score aggregation (signals 1-13) ─────────────────────────
    bull_score = sum(1 for s in signals if s["bias"] == "BULLISH")
    bear_score = sum(1 for s in signals if s["bias"] == "BEARISH")
    net_score  = sum(s["score"] for s in signals)

    # Confidence = how decisive are the DIRECTIONAL signals (neutral signals carry no edge).
    # Using only directional scores in denominator avoids penalizing valid signals
    # just because PCR/max-pain happen to be neutral.
    _dir_abs = [abs(s["score"]) for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0]
    _directional_max = sum(_dir_abs) or 1
    _raw_conf = abs(net_score) / _directional_max * 100 if _dir_abs else 0
    # Confidence caps based on signal count — prevents synthetic/weekend data inflation
    active_signals = len([s for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0])
    if active_signals < 2:
        _raw_conf = min(_raw_conf, 45)   # single signal: max MEDIUM
    elif active_signals < 3:
        _raw_conf = min(_raw_conf, 65)   # two signals: max HIGH floor
    conf_pct = min(100, round(_raw_conf))

    # Direction: lower threshold catches valid-but-contested setups (score ±5 is a real lean)
    if net_score > 5:    direction  = "BULLISH"
    elif net_score < -5: direction  = "BEARISH"
    else:                direction  = "NEUTRAL"

    # ── Signals #15 + #16: AI Dual-Model Consensus ───────────────────────────
    # Claude Sonnet (paid, best reasoning) + Google Gemini Flash (free).
    # Both models get same data independently. Agreement = strong confirmation.
    # Disagreement = conflicting opinions = signals cancel each other → wait.
    _claude_sig = _build_ai_signal(index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct)
    _gemini_sig = _build_gemini_signal(index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct)

    # Consensus: if both models present, check if they agree
    if _claude_sig and _gemini_sig:
        c_bias = _claude_sig["bias"]
        g_bias = _gemini_sig["bias"]
        if c_bias != "NEUTRAL" and g_bias != "NEUTRAL" and c_bias != g_bias:
            # Models disagree — downgrade both to neutral (mixed AI opinion = wait)
            _claude_sig = _sig("AI·Claude", "pattern", "NEUTRAL",
                               _claude_sig["value"] + "⚡",
                               f"Claude says {c_bias} but Gemini says {g_bias}. AI split — no edge.", 0)
            _gemini_sig = _sig("AI·Gemini", "pattern", "NEUTRAL",
                               _gemini_sig["value"] + "⚡",
                               f"Gemini says {g_bias} but Claude says {c_bias}. AI split — wait.", 0)
            logger.info("AI SPLIT for %s: Claude=%s Gemini=%s — both neutralised", index, c_bias, g_bias)
        elif c_bias != "NEUTRAL" and g_bias != "NEUTRAL" and c_bias == g_bias:
            # Both agree — boost weights (consensus is stronger signal)
            logger.info("AI CONSENSUS for %s: both say %s", index, c_bias)

    for _ai_sig in (_claude_sig, _gemini_sig):
        if _ai_sig:
            signals.append(_ai_sig)

    if _claude_sig or _gemini_sig:
        # Recompute net_score + direction with AI signals included
        bull_score = sum(1 for s in signals if s["bias"] == "BULLISH")
        bear_score = sum(1 for s in signals if s["bias"] == "BEARISH")
        net_score  = sum(s["score"] for s in signals)
        _dir_abs2  = [abs(s["score"]) for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0]
        _dmax2     = sum(_dir_abs2) or 1
        _raw_conf2 = abs(net_score) / _dmax2 * 100 if _dir_abs2 else 0
        # Re-apply signal-count caps so AI signals can't inflate confidence artificially
        active_signals2 = len([s for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0])
        if active_signals2 < 2:
            _raw_conf2 = min(_raw_conf2, 45)
        elif active_signals2 < 3:
            _raw_conf2 = min(_raw_conf2, 65)
        conf_pct   = min(100, round(_raw_conf2))
        if net_score > 5:    direction = "BULLISH"
        elif net_score < -5: direction = "BEARISH"
        else:                direction = "NEUTRAL"

    confidence = "HIGH" if conf_pct >= 65 else ("MEDIUM" if conf_pct >= 40 else "LOW")

    # ── Trend alignment filter (EMA + MACD from daily technicals) ───
    # A 15-year trader never fights the daily trend. CE entry requires
    # spot > EMA20; PE entry requires spot < EMA20.
    # Exception: bypass the EMA20 filter when intraday momentum is strong
    # (≥1.2% move). A sudden fall/rally IS the trend — EMA20 is too slow
    # to reflect it, so blocking here misses the best PE/CE entries.
    _trend_conflict = False
    _trend_conflict_reason = ""
    _strong_momentum = abs(live_pct) >= 1.2
    if ema20 and spot and not _strong_momentum:
        if direction == "BULLISH" and spot < ema20 * 0.998:
            _trend_conflict = True
            _trend_conflict_reason = (
                f"CE blocked — spot {spot:,.0f} is below EMA20 {ema20:,.0f}. "
                f"Buying calls against a downtrend is a low-probability trade."
            )
        elif direction == "BEARISH" and spot > ema20 * 1.002:
            _trend_conflict = True
            _trend_conflict_reason = (
                f"PE blocked — spot {spot:,.0f} is above EMA20 {ema20:,.0f}. "
                f"Buying puts against an uptrend is a low-probability trade."
            )

    # ── Premium skew filter ───────────────────────────────────────
    # Don't buy PE when CE premium is > 1.6× PE (market makers pricing upside).
    # Don't buy CE when PE premium is > 1.6× CE (market makers pricing downside).
    _skew_conflict = False
    _skew_reason = ""
    if atm_ce_ltp > 0 and atm_pe_ltp > 0:
        _ce_pe_ratio = atm_ce_ltp / atm_pe_ltp
        if direction == "BEARISH" and _ce_pe_ratio > 1.6:
            _skew_conflict = True
            _skew_reason = (
                f"PE entry risky — CE ₹{atm_ce_ltp:.0f} vs PE ₹{atm_pe_ltp:.0f} "
                f"({_ce_pe_ratio:.1f}×). Market makers pricing significant upside."
            )
        elif direction == "BULLISH" and _ce_pe_ratio > 0 and (1 / _ce_pe_ratio) > 1.6:
            _skew_conflict = True
            _skew_reason = (
                f"CE entry risky — PE ₹{atm_pe_ltp:.0f} vs CE ₹{atm_ce_ltp:.0f} "
                f"({1/_ce_pe_ratio:.1f}×). Market makers pricing significant downside."
            )

    # ── No-trade check ────────────────────────────────────────────
    no_trade_reason: Optional[str] = None
    if vix_f > 26:
        no_trade_reason = (f"VIX {vix_f:.1f} is dangerously high — premiums are extremely "
                           "expensive and IV crush risk is severe for option buyers.")
    elif direction == "NEUTRAL":
        no_trade_reason = ("No clear directional signal today. Signals are too mixed "
                           "to risk capital with acceptable risk/reward.")
    elif dte == 0 and conf_pct < 68:
        no_trade_reason = (f"Expiry day with only {conf_pct}% signal confidence — "
                           "time decay destroys low-probability options by afternoon.")
    elif _trend_conflict and conf_pct < 72:
        # Trend conflict only blocks when confidence is not overwhelming
        no_trade_reason = _trend_conflict_reason
    elif _skew_conflict and conf_pct < 65:
        no_trade_reason = _skew_reason
    # NOTE: directional + LOW confidence is NOT a no-trade.
    # Grade C/D handles this via capital sizing (smaller quantity).

    # ── Quality grade ─────────────────────────────────────────────
    quality_grade, quality_label, quality_color = _quality_grade(conf_pct, vix_f, dte)
    # Grade D with a clear direction → warn heavily but still trade (1-lot only)
    # Grade D with NEUTRAL direction is already blocked above via no_trade_reason
    capital = capital_sizing(quality_grade)
    stability = market_stability_index(vix_f, pcr_f, live_pct, dte)

    # ── Dynamic targets ───────────────────────────────────────────
    short_term_trade, long_term_trade = _dynamic_targets(
        direction, spot, atm, step, vix_f, dte, live_pct, index, atm_ce_ltp, atm_pe_ltp
    )

    # ── Trigger / Avoid ───────────────────────────────────────────
    if direction == "BULLISH":
        trigger = (f"Enter {atm} CE after a 5-min green candle closing above "
                   f"{round(spot * 1.002):,}. Confirm with rising volume.")
        avoid   = (f"Avoid if spot falls below {round(spot * 0.995):,} or "
                   f"VIX spikes above {vix_f + 3:.0f}.")
    elif direction == "BEARISH":
        trigger = (f"Enter {atm} PE after a 5-min red candle closing below "
                   f"{round(spot * 0.998):,}. Confirm with rising volume.")
        avoid   = (f"Avoid if spot recovers above {round(spot * 1.005):,} or "
                   f"PCR rises back above 1.2.")
    else:
        trigger = ("Wait for a clear breakout above resistance or breakdown below "
                   "support — confirmed with volume. Do not trade the range.")
        avoid   = ("Avoid buying in sideways conditions — premium sellers have the "
                   "advantage when direction is unclear.")

    # ── Timeframe / hold note ─────────────────────────────────────
    if dte == 0:
        timeframe = "Intraday only"; hold_note = "Exit ALL by 2:45 PM. No overnight on expiry."
    elif dte <= 2:
        timeframe = "Intraday preferred"; hold_note = "Book T1 before 2:30 PM. Near-expiry overnight is dangerous."
    elif dte <= 7:
        timeframe = "1–2 day hold"; hold_note = "Can hold overnight if T1 not hit. Trail SL to entry after T1."
    else:
        timeframe = "2–5 day swing"; hold_note = "Swing trade setup. Trail SL to entry after T1 hit."

    # ── Lot size (one lot notation for display) ───────────────────
    try:
        from marketdata.views import get_lot_size as _gls
        lot = _gls(index)
    except Exception:
        lot = {"NIFTY": 65, "SENSEX": 20}.get(index, 65)

    # ── Watch levels ──────────────────────────────────────────────
    watch_levels = []
    if pivot:
        watch_levels = [
            {"label": "Pivot", "value": pivot["P"]},
            {"label": "R1",    "value": pivot["R1"]},
            {"label": "S1",    "value": pivot["S1"]},
        ]
    if max_pain:
        watch_levels.append({"label": "Max Pain", "value": int(max_pain)})

    # ── Lean direction (for NEUTRAL days — directional hint without trade) ──
    if net_score > 3:
        net_lean = "SLIGHT_BULLISH"
    elif net_score < -3:
        net_lean = "SLIGHT_BEARISH"
    else:
        net_lean = "NEUTRAL"

    # ── OI wall strikes for display ────────────────────────────────
    ce_wall_strike = top_call_oi[0]["strike"] if top_call_oi else None
    pe_wall_strike = top_put_oi[0]["strike"] if top_put_oi else None

    # ── Trigger levels: price that would likely flip the signal ────
    bear_trigger_price = pivot["S1"] if pivot else round(spot * 0.99 / step) * step
    bull_trigger_price = pivot["R1"] if pivot else round(spot * 1.01 / step) * step
    bear_trigger_hint = (
        f"Break below {bear_trigger_price:,} (S1) with volume → BUY PE signal"
    )
    bull_trigger_hint = (
        f"Break above {bull_trigger_price:,} (R1) with volume + PCR > 1.15 → BUY CE signal"
    )

    # ── AI narrative ──────────────────────────────────────────────
    ai_coach_text = _ai_coach(direction, signals, vix_f, pcr_f, dte, live_pct, no_trade_reason)

    # ── Why bullets ───────────────────────────────────────────────
    why_bullets = []
    for s in signals:
        why_bullets.append({
            "label":    s["name"],
            "text":     s["reason"],
            "positive": s["bias"] == "BULLISH",
            "negative": s["bias"] == "BEARISH",
            "neutral":  s["bias"] == "NEUTRAL",
            "icon": ("bi-check-circle-fill" if s["bias"] == "BULLISH"
                     else ("bi-x-circle-fill" if s["bias"] == "BEARISH"
                           else "bi-dash-circle-fill")),
            "value": s["value"],
        })

    return {
        # Core (backward-compatible keys)
        "direction":       direction,
        "confidence":      confidence,
        "conf_pct":        conf_pct,
        "timeframe":       timeframe,
        "hold_note":       hold_note,
        "bull_score":      bull_score,
        "bear_score":      bear_score,
        "signals":         signals,
        "short_term_trade": short_term_trade,
        "long_term_trade":  long_term_trade,
        "watch_levels":    watch_levels,
        "trigger":         trigger,
        "avoid":           avoid,
        "atm":             atm,
        "lot":             lot,
        "dte":             dte,
        "vix":             vix_f,
        # New keys
        "net_score":       net_score,
        "quality_grade":   quality_grade,
        "quality_label":   quality_label,
        "quality_color":   quality_color,
        "no_trade_reason": no_trade_reason,
        "ai_coach":        ai_coach_text,
        "why_bullets":     why_bullets,
        "capital_sizing":  capital,
        "stability":       stability,
        # Lean + trigger levels (used by SKIP card on NEUTRAL days)
        "net_lean":           net_lean,
        "ce_wall_strike":     ce_wall_strike,
        "pe_wall_strike":     pe_wall_strike,
        "bear_trigger_price": bear_trigger_price,
        "bull_trigger_price": bull_trigger_price,
        "bear_trigger_hint":  bear_trigger_hint,
        "bull_trigger_hint":  bull_trigger_hint,
    }


# ─────────────────────────────────────────────────────────────────
# Single public API — reads data_cache and computes full signal
# Used by: views.py, accounts/tasks.py (Telegram), alert_engine.py
# ─────────────────────────────────────────────────────────────────

def generate_trade_signal_for_index(index: str) -> Optional[dict]:
    """
    One-call entry point. Reads the live data cache (populated every 3s by
    the Angel One background thread), runs compute_master_signal, and returns
    a fully-enriched signal dict — or None when market is closed / no data.

    Returned dict includes all compute_master_signal keys PLUS:
      index, spot, atm, step, atm_ce_ltp, atm_pe_ltp, vix, pcr, dte, expiry,
      strike  (chosen strike for the recommended direction),
      entry_lo, entry_hi, stop_loss, target1, target2,
      scenarios  (list of 3 trade scenario dicts for the UI),
      confidence_score  (0-100 int, same as conf_pct),
    """
    import datetime as _dt
    import pytz as _pytz

    # ── Data from live cache ──────────────────────────────────────
    try:
        from optionchain import data_cache as _dc
        from optionchain.services import STEP_MAP, _expiry_list, _next_expiry
    except Exception:
        return None

    dc = _dc.get(index)
    if not dc or not dc.get("spot"):
        return None

    spot     = float(dc["spot"])
    vix      = float(dc.get("vix") or 15.0)
    pcr      = float(dc.get("pcr") or 1.0)
    max_pain = float(dc.get("max_pain") or 0)
    step     = STEP_MAP.get(index, 50)
    _today = _dt.date.today()
    expiry_list = _expiry_list(index)
    expiry   = dc.get("expiry") or expiry_list[0]
    chain    = dc.get("chain", {})

    # DTE — on expiry day use next week's expiry so signal stays actionable
    try:
        exp_date = _dt.datetime.strptime(expiry, "%d-%b-%Y").date()
        dte = max((exp_date - _today).days, 0)
        if dte == 0 and len(expiry_list) > 1:
            expiry = expiry_list[1]
            exp_date = _dt.datetime.strptime(expiry, "%d-%b-%Y").date()
            dte = (exp_date - _today).days
    except Exception:
        dte = 7

    atm = round(spot / step) * step
    atm_row = chain.get(atm, chain.get(atm + step, chain.get(atm - step, {})))
    atm_ce_ltp = float(atm_row.get("ce", 0) or 0)
    atm_pe_ltp = float(atm_row.get("pe", 0) or 0)
    atm_iv     = float(atm_row.get("ce_iv") or dc.get("atm_iv") or vix)

    # OI walls — format as dicts compatible with _build_oi_signal
    ce_wall = int(dc.get("ce_wall") or 0)
    pe_wall = int(dc.get("pe_wall") or 0)
    top_call_oi = [{"strike": ce_wall, "oi": dc.get("total_call_oi", 0)}] if ce_wall else []
    top_put_oi  = [{"strike": pe_wall, "oi": dc.get("total_put_oi", 0)}]  if pe_wall else []

    # Live % change (day trend)
    live_pct = float(dc.get("change_pct") or 0)

    # Day high/low — try DC cache first, then yfinance (cached 5 min) as fallback
    _day_high: Optional[float] = None
    _day_low:  Optional[float] = None
    try:
        _dh = dc.get("day_high")
        _dl = dc.get("day_low")
        if _dh and float(_dh) > 0:
            _day_high = float(_dh)
        if _dl and float(_dl) > 0:
            _day_low = float(_dl)
    except Exception:
        pass
    if not _day_high or not _day_low:
        try:
            from django.core.cache import cache as _hlcache
            _TICKER = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
            _hl_key = f"intraday_hl:{index}"
            _hl = _hlcache.get(_hl_key)
            if not _hl:
                import yfinance as _yf
                _df = _yf.download(_TICKER.get(index, "^NSEI"), period="1d", interval="5m",
                                   progress=False, auto_adjust=True)
                if not _df.empty:
                    _hl = {"high": float(_df["High"].max()), "low": float(_df["Low"].min())}
                    _hlcache.set(_hl_key, _hl, timeout=300)
            if _hl:
                _day_high = _day_high or _hl.get("high")
                _day_low  = _day_low  or _hl.get("low")
        except Exception:
            pass

    # FII net flow (best-effort from cached market data)
    net_flow = 0.0
    try:
        from django.core.cache import cache as _djcache
        net_flow = float(_djcache.get("fii_net_flow", 0) or 0)
    except Exception:
        pass

    # Backtest winrate from cache
    backtest_wr = None
    try:
        from django.core.cache import cache as _djcache2
        backtest_wr = _djcache2.get(f"backtest_wr_{index}")
        if backtest_wr is not None:
            backtest_wr = float(backtest_wr)
    except Exception:
        pass

    # ── EMA20 from daily technicals (trend alignment filter) ─────
    _ema20 = None
    try:
        from django.core.cache import cache as _teccache
        _tech = _teccache.get(f"nightplan:candles:{index}")
        if _tech:
            from marketdata.night_engine import _compute_technicals
            _ema20 = _compute_technicals(_tech).get("ema20")
        if not _ema20:
            # Fallback: read from dc signal field
            _sig_dc = dc.get("signal") or {}
            _raw_ema = _sig_dc.get("ema20")
            _ema20 = float(_raw_ema) if _raw_ema and float(_raw_ema) > 0 else None
    except Exception:
        pass

    # ── Gift Nifty / global cue estimate ─────────────────────────
    gift_pct: Optional[float] = None
    try:
        from marketdata.views import _fetch_global_markets, _gift_nifty_live
        _gm = _fetch_global_markets()
        gift_pct, _ = _gift_nifty_live(live_pct, _gm)
    except Exception:
        pass
    if gift_pct is None and abs(live_pct) >= 0.3:
        gift_pct = live_pct   # fallback: use actual day change

    # ── Run master signal ─────────────────────────────────────────
    signal = compute_master_signal(
        index=index, spot=spot, vix=vix, pcr=pcr,
        max_pain=max_pain, top_call_oi=top_call_oi, top_put_oi=top_put_oi,
        pivot=None, dte=dte,
        atm_ce_ltp=atm_ce_ltp, atm_pe_ltp=atm_pe_ltp,
        step=step, net_flow=net_flow, live_pct=live_pct,
        gift_nifty_change_pct=gift_pct, ema20=_ema20,
        option_data=[], backtest_winrate=backtest_wr,
        day_high=_day_high, day_low=_day_low,
    )

    direction = signal["direction"]   # BULLISH / BEARISH / NEUTRAL

    # NEUTRAL = no edge → return a WAIT signal (not None) so the daily setup
    # page shows WAIT instead of falling back to a stale cached BUY CE/PE.
    if direction == "NEUTRAL":
        _signals = signal.get("signals", [])
        _bsc = sum(1 for s in _signals if s.get("bias") == "BULLISH")
        _brc = sum(1 for s in _signals if s.get("bias") == "BEARISH")
        return {
            "index": index, "spot": spot, "direction": "NEUTRAL",
            "trade_side": "", "trade_action": "WAIT",
            "conf_pct": int(signal.get("conf_pct", 0) or 0),
            "quality_grade": "D", "quality_label": "Conflicting — Wait",
            "no_trade_reason": "Conflicting signals — no clear direction",
            "ai_coach": signal.get("ai_coach") or "Conflicting signals — stay out.",
            "bull_score": _bsc, "bear_score": _brc,
            "net_lean": "NEUTRAL", "net_score": signal.get("net_score", 0),
            "signals": _signals, "why_bullets": signal.get("why_bullets", []),
        }

    # ── Strike + premium selection ────────────────────────────────
    if direction == "BULLISH":
        premium = atm_ce_ltp or 0
        strike  = atm
        opp_premium = atm_pe_ltp or 0
        opp_strike  = atm
        trade_side  = "CE"
        opp_side    = "PE"
        reversal_trigger = f"Spot breaks below {atm - step:,}"
    else:   # BEARISH
        premium = atm_pe_ltp or 0
        strike  = atm
        opp_premium = atm_ce_ltp or 0
        opp_strike  = atm
        trade_side  = "PE"
        opp_side    = "CE"
        reversal_trigger = f"Spot breaks above {atm + step:,}"

    if premium < 1:
        logger.warning(
            "compute_master_signal(%s): premium=%.2f < 1 for %s %s — no ATM LTP, skipping signal",
            index, premium, direction, trade_side,
        )
        return None

    # ── SL / Targets (from master signal dynamic_targets) ─────────
    st = signal.get("short_term_trade") or {}
    entry_lo  = float(st.get("entry_lo")  or round(premium * 0.90, 1))
    entry_hi  = float(st.get("entry_hi")  or round(premium * 1.10, 1))
    stop_loss = float(st.get("stop_loss") or round(premium * 0.65, 1))
    target1   = float(st.get("t1")        or round(premium * 1.50, 1))
    target2   = float(st.get("t2")        or round(premium * 2.00, 1))

    # ── 3 Scenarios ───────────────────────────────────────────────
    conf_pct = signal.get("conf_pct", 50)
    grade    = signal.get("quality_grade", "C")

    # Approximate wait times for each scenario
    ist_tz = _pytz.timezone("Asia/Kolkata")
    now_ist = _dt.datetime.now(ist_tz)
    # Next 15-min bar
    mins_into_bar = now_ist.minute % 15
    wait_pullback_min = max(5, 15 - mins_into_bar)
    # Next 30-min assessment
    wait_next_min = max(10, 30 - now_ist.minute % 30)

    pullback_entry_lo = round(entry_lo * 0.82, 1)
    pullback_entry_hi = round(entry_hi * 0.88, 1)

    scenarios = [
        {
            "num":         1,
            "label":       "NOW",
            "sublabel":    "Best entry if premium is in zone",
            "action":      f"BUY {trade_side}",
            "strike":      strike,
            "side":        trade_side,
            "entry_lo":    entry_lo,
            "entry_hi":    entry_hi,
            "stop_loss":   stop_loss,
            "target1":     target1,
            "target2":     target2,
            "wait":        "Enter immediately",
            "wait_min":    0,
            "condition":   f"Premium in ₹{entry_lo}–₹{entry_hi} range",
            "color":       "green",
            "grade":       grade,
            "active":      True,
        },
        {
            "num":         2,
            "label":       "PULLBACK",
            "sublabel":    "Wait for cheaper entry",
            "action":      f"BUY {trade_side}",
            "strike":      strike,
            "side":        trade_side,
            "entry_lo":    pullback_entry_lo,
            "entry_hi":    pullback_entry_hi,
            "stop_loss":   round(pullback_entry_hi * 0.65, 1),
            "target1":     round(pullback_entry_hi * 1.55, 1),
            "target2":     round(pullback_entry_hi * 2.10, 1),
            "wait":        f"~{wait_pullback_min}–{wait_pullback_min + 10} min",
            "wait_min":    wait_pullback_min,
            "condition":   f"If premium dips to ₹{pullback_entry_lo}–₹{pullback_entry_hi}",
            "color":       "blue",
            "grade":       "B",
            "active":      False,
        },
        {
            "num":         3,
            "label":       "REVERSAL",
            "sublabel":    "Counter-trade if market flips",
            "action":      f"BUY {opp_side}",
            "strike":      opp_strike,
            "side":        opp_side,
            "entry_lo":    round(opp_premium * 0.92, 1),
            "entry_hi":    round(opp_premium * 1.08, 1),
            "stop_loss":   round(opp_premium * 0.65, 1),
            "target1":     round(opp_premium * 1.50, 1),
            "target2":     round(opp_premium * 2.00, 1),
            "wait":        f"~{wait_next_min}–{wait_next_min + 15} min",
            "wait_min":    wait_next_min,
            "condition":   reversal_trigger,
            "color":       "orange",
            "grade":       "C",
            "active":      False,
        },
    ]

    signal.update({
        "index":             index,
        "spot":              spot,
        "atm":               atm,
        "step":              step,
        "atm_ce_ltp":        atm_ce_ltp,
        "atm_pe_ltp":        atm_pe_ltp,
        "vix":               vix,
        "pcr":               pcr,
        "dte":               dte,
        "expiry":            expiry,
        "trade_side":        trade_side,
        "strike":            strike,
        "premium":           premium,
        "entry_lo":          entry_lo,
        "entry_hi":          entry_hi,
        "stop_loss":         stop_loss,
        "target1":           target1,
        "target2":           target2,
        "confidence_score":  conf_pct,
        "scenarios":         scenarios,
        "atm_iv":            atm_iv,
    })
    return signal
