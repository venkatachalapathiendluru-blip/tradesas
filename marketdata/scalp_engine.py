"""
marketdata/scalp_engine.py — Safe Scalping Signal Engine

Completely separate from the main swing signal engine.
Stricter entry conditions, tighter SL, faster exit, higher hit-rate target.

SAFETY: This module does NOT import or modify master_signal_engine.py
        It does NOT save to TradeSignal (no DB writes)
        It is purely a compute function returning a dict
"""
from __future__ import annotations
import math
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────────────

LOT_MAP  = {"NIFTY": 65, "SENSEX": 10, "BANKNIFTY": 15}
STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}

# Scalp-specific risk params (tighter than swing)
SCALP_SL_PCT   = 10   # 10% SL — tight, cut fast
SCALP_T1_PCT   = 20   # 20% T1 (2:1 R:R minimum)
SCALP_T2_PCT   = 35   # 35% T2 (3.5:1 R:R stretch)
SCALP_HOLD_MIN = 20   # max hold time in minutes

# Entry windows (IST minutes from midnight)
# Window A: 9:30–11:00 AM — opening trend window, best momentum
# Window B: 1:30–2:15 PM — afternoon reversal/continuation window
WINDOW_A = (570, 660)   # 9:30–11:00
WINDOW_B = (810, 855)   # 13:30–14:15

# Minimum premium to scalp — avoid ultra-cheap options (they gap too much)
MIN_PREMIUM = 60

# Scalp score threshold — only signal if score >= this
SCORE_THRESHOLD = 6


# ── Core logic ───────────────────────────────────────────────────────────────

def _in_window(ist_hour: int, ist_min: int) -> tuple[bool, str]:
    """Return (in_window, window_name)."""
    mins = ist_hour * 60 + ist_min
    if WINDOW_A[0] <= mins <= WINDOW_A[1]:
        return True, "Morning (9:30–11:00)"
    if WINDOW_B[0] <= mins <= WINDOW_B[1]:
        return True, "Afternoon (1:30–2:15)"
    return False, ""


def _trend_from_mtf(index: str) -> tuple[str, int]:
    """
    Read 5m + 15m EMA bias from yfinance.
    Returns (bias, aligned_count) where bias is 'BULLISH'/'BEARISH'/'MIXED'
    and aligned_count is 0/1/2.
    """
    try:
        import yfinance as yf
        _YF = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        ticker = _YF.get(index, "^NSEI")

        def _ema_bias(closes, fast=9, slow=21) -> str:
            if len(closes) < slow + 2:
                return "NEUTRAL"
            ema_f = closes.ewm(span=fast, adjust=False).mean().iloc[-1]
            ema_s = closes.ewm(span=slow, adjust=False).mean().iloc[-1]
            if ema_f > ema_s * 1.0005:
                return "BULLISH"
            if ema_f < ema_s * 0.9995:
                return "BEARISH"
            return "NEUTRAL"

        d5  = yf.download(ticker, period="2d", interval="5m",  progress=False, auto_adjust=True)
        d15 = yf.download(ticker, period="5d", interval="15m", progress=False, auto_adjust=True)

        if d5 is None or d5.empty or d15 is None or d15.empty:
            return "MIXED", 0

        b5  = _ema_bias(d5["Close"].dropna())
        b15 = _ema_bias(d15["Close"].dropna())

        aligned = sum(1 for b in [b5, b15] if b == "BULLISH")
        if b5 == "BULLISH" and b15 == "BULLISH":
            return "BULLISH", 2
        aligned_bear = sum(1 for b in [b5, b15] if b == "BEARISH")
        if b5 == "BEARISH" and b15 == "BEARISH":
            return "BEARISH", 2
        return "MIXED", max(aligned, aligned_bear)
    except Exception as e:
        logger.debug("scalp MTF error: %s", e)
        return "MIXED", 0


def compute_scalp_signal(
    index: str,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,       # today's % change so far
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    dte: int,
    ist_hour: int,
    ist_min: int,
    net_flow: Optional[float] = None,   # FII net flow (optional)
) -> dict:
    """
    Compute a safe scalp signal for option buyers.
    Returns a dict with keys:
        action      — 'BUY_CE' | 'BUY_PE' | 'WAIT'
        side        — 'CE' | 'PE' | None
        score       — 0–10 composite quality score
        confidence  — 0–100 (score * 10)
        reasons     — list of dicts {label, met, detail}
        trade       — dict with entry/sl/t1/t2 or None
        no_trade    — reason string if action='WAIT'
        window      — entry window name
        in_window   — bool
    """
    step   = STEP_MAP.get(index, 50)
    lot    = LOT_MAP.get(index, 65)
    atm    = round(spot / step) * step

    in_win, win_name = _in_window(ist_hour, ist_min)
    mins  = ist_hour * 60 + ist_min
    is_market = (0 <= mins and mins <= 915)   # broad check; gate below

    # ── Gate checks (hard blocks) ─────────────────────────────────────────
    blocks = []
    if dte <= 1:
        blocks.append("Expiry day — avoid scalping (theta kills premium fast)")
    if vix > 22:
        blocks.append(f"VIX {vix:.1f} too high — premiums unstable for scalping")
    if not in_win:
        cur_time = f"{ist_hour:02d}:{ist_min:02d}"
        blocks.append(f"Outside scalp windows ({cur_time} IST) — wait for 9:30 AM or 1:30 PM")

    if blocks:
        return {
            "action": "WAIT", "side": None, "score": 0, "confidence": 0,
            "reasons": [], "trade": None, "no_trade": blocks[0],
            "in_window": in_win, "window": win_name,
            "blocks": blocks,
        }

    # ── Determine direction from momentum ────────────────────────────────
    # Live_pct is the best real-time momentum signal
    abs_move = abs(live_pct)
    if abs_move < 0.10:
        return {
            "action": "WAIT", "side": None, "score": 0, "confidence": 0,
            "reasons": [], "trade": None,
            "no_trade": f"Market flat ({live_pct:+.2f}%) — wait for directional move > 0.10%",
            "in_window": in_win, "window": win_name, "blocks": [],
        }

    raw_direction = "CE" if live_pct > 0 else "PE"
    prem = atm_ce_ltp if raw_direction == "CE" else atm_pe_ltp

    if not prem or prem < MIN_PREMIUM:
        return {
            "action": "WAIT", "side": None, "score": 0, "confidence": 0,
            "reasons": [], "trade": None,
            "no_trade": f"Premium ₹{prem or 0:.0f} too low — min ₹{MIN_PREMIUM} needed for safe scalp SL",
            "in_window": in_win, "window": win_name, "blocks": [],
        }

    # ── Score conditions (0–10) ───────────────────────────────────────────
    score = 0
    reasons = []

    def _r(label, met, detail, pts):
        nonlocal score
        if met:
            score += pts
        reasons.append({"label": label, "met": met, "detail": detail, "pts": pts})

    # 1. Momentum strength (max 3 pts)
    if abs_move >= 0.40:
        _r("Momentum", True, f"{live_pct:+.2f}% — strong directional move", 3)
    elif abs_move >= 0.20:
        _r("Momentum", True, f"{live_pct:+.2f}% — moderate move, scalp viable", 2)
    else:
        _r("Momentum", True, f"{live_pct:+.2f}% — weak move, take smaller size", 1)

    # 2. VIX calm (max 2 pts)
    if vix < 14:
        _r("VIX", True, f"VIX {vix:.1f} — very calm, premium stable", 2)
    elif vix < 18:
        _r("VIX", True, f"VIX {vix:.1f} — calm, OK for scalping", 1)
    else:
        _r("VIX", False, f"VIX {vix:.1f} — elevated, widen mental SL slightly", 0)

    # 3. PCR confirming direction (max 2 pts)
    pcr_ok_ce = raw_direction == "CE" and pcr >= 0.90
    pcr_ok_pe = raw_direction == "PE" and pcr <= 1.15
    if pcr_ok_ce:
        _r("PCR", True, f"PCR {pcr:.2f} — put writers dominant, CE scalp supported", 2)
    elif pcr_ok_pe:
        _r("PCR", True, f"PCR {pcr:.2f} — call writers dominant, PE scalp supported", 2)
    else:
        _r("PCR", False, f"PCR {pcr:.2f} — not confirming {raw_direction} direction", 0)

    # 4. MTF aligned (max 2 pts) — cached to avoid slow fetch
    try:
        from django.core.cache import cache
        mtf_key = f"scalp_mtf_{index}"
        mtf = cache.get(mtf_key)
        if mtf is None:
            mtf = _trend_from_mtf(index)
            cache.set(mtf_key, mtf, 300)   # cache 5 min
        mtf_bias, mtf_count = mtf
        if mtf_bias == raw_direction and mtf_count == 2:
            _r("Multi-TF", True, "5m + 15m EMA both aligned with signal direction", 2)
        elif mtf_bias == raw_direction and mtf_count == 1:
            _r("Multi-TF", True, "One TF aligned — partial confirmation", 1)
        else:
            _r("Multi-TF", False, f"MTF bias {mtf_bias} not aligned with {raw_direction}", 0)
    except Exception:
        _r("Multi-TF", False, "MTF data unavailable", 0)

    # 5. FII flow alignment (max 1 pt, bonus)
    if net_flow is not None:
        fii_ce_ok = raw_direction == "CE" and net_flow > 0
        fii_pe_ok = raw_direction == "PE" and net_flow < 0
        if fii_ce_ok or fii_pe_ok:
            _r("FII Flow", True, f"FII net ₹{net_flow/100:.0f}Cr aligns with {raw_direction}", 1)
        else:
            _r("FII Flow", False, f"FII flow ({net_flow/100:+.0f}Cr) opposing direction", 0)

    # ── Gate: minimum score ───────────────────────────────────────────────
    if score < SCORE_THRESHOLD:
        return {
            "action": "WAIT", "side": None, "score": score, "confidence": score * 10,
            "reasons": reasons, "trade": None,
            "no_trade": f"Score {score}/10 below threshold {SCORE_THRESHOLD} — wait for better setup",
            "in_window": in_win, "window": win_name, "blocks": [],
        }

    # ── Build trade levels ────────────────────────────────────────────────
    strike = atm   # always ATM for scalp — max liquidity
    entry  = round(prem, 1)
    sl     = round(entry * (1 - SCALP_SL_PCT / 100), 1)
    t1     = round(entry * (1 + SCALP_T1_PCT / 100), 1)
    t2     = round(entry * (1 + SCALP_T2_PCT / 100), 1)
    rr     = round(SCALP_T1_PCT / SCALP_SL_PCT, 1)

    # Lot-based P&L
    max_loss  = round((entry - sl) * lot)
    t1_profit = round((t1 - entry) * lot)
    t2_profit = round((t2 - entry) * lot)
    capital   = round(entry * lot)

    # Hard exit time (15 min before close of afternoon window)
    exit_time = "2:30 PM" if ist_hour >= 13 else "11:00 AM"

    confidence = min(100, score * 10)

    trade = {
        "side":      raw_direction,
        "strike":    strike,
        "prem":      entry,
        "entry":     entry,
        "sl":        sl,
        "t1":        t1,
        "t2":        t2,
        "sl_pct":    SCALP_SL_PCT,
        "t1_pct":    SCALP_T1_PCT,
        "t2_pct":    SCALP_T2_PCT,
        "rr":        rr,
        "lot":       lot,
        "capital":   capital,
        "max_loss":  max_loss,
        "t1_profit": t1_profit,
        "t2_profit": t2_profit,
        "exit_time": exit_time,
        "hold_min":  SCALP_HOLD_MIN,
        "window":    win_name,
        "rules": [
            f"Enter between ₹{round(entry*0.98,1)}–₹{round(entry*1.02,1)} (within 2% of current premium)",
            f"Set SL at ₹{sl} immediately after entry — no exceptions",
            f"Book 100% at T1 (₹{t1}) — scalp = take profit, don't hold",
            f"If T1 not hit in {SCALP_HOLD_MIN} min → exit at market",
            f"Hard exit by {exit_time} — no open scalp positions",
            "Max 1 scalp per window — if stopped out, no revenge trade",
        ],
    }

    return {
        "action":     f"BUY_{raw_direction}",
        "side":       raw_direction,
        "score":      score,
        "confidence": confidence,
        "reasons":    reasons,
        "trade":      trade,
        "no_trade":   None,
        "in_window":  in_win,
        "window":     win_name,
        "blocks":     [],
    }
