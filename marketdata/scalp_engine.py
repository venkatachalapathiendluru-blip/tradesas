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

STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}


def _lot_size(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)

# Scalp-specific risk params — tight, fast exits, 10-20 point targets
SCALP_SL_PCT = 7  # 7% SL — cut fast, protect capital
SCALP_T1_PCT = 10  # 10% T1 (~₹10 on ₹100 prem) — take and go
SCALP_T2_PCT = 20  # 20% T2 stretch target
SCALP_HOLD_MIN = 15  # max hold 15 min — if not hit, exit

# Entry windows (IST minutes from midnight)
# Window A: 9:15–11:30 AM — opening momentum (9:15 start to catch gap moves)
# Window B: 12:00–2:15 PM — midday + afternoon (covers full active session)
# Window C: 9:15–11:00 AM expiry-day only — gamma works FOR you in early hours
WINDOW_A = (555, 690)  # 9:15–11:30
WINDOW_B = (720, 855)  # 12:00–14:15
WINDOW_C = (555, 660)  # 9:15–11:00 expiry day only

# Minimum premium to scalp — avoid ultra-cheap options (they gap too much)
MIN_PREMIUM = 40
MIN_PREMIUM_EXPIRY = 20  # lower bar on expiry day (premiums are naturally smaller)

# Scalp score threshold — only signal if score >= this
SCORE_THRESHOLD = 5


# ── Core logic ───────────────────────────────────────────────────────────────


def _in_window(
    ist_hour: int, ist_min: int, expiry_day: bool = False
) -> tuple[bool, str]:
    """Return (in_window, window_name)."""
    mins = ist_hour * 60 + ist_min
    if expiry_day:
        # Expiry day: only 9:15–11:00 AM window (gamma works for you early, kills you late)
        if WINDOW_C[0] <= mins <= WINDOW_C[1]:
            return True, "Expiry Morning (9:15–11:00) ⚡"
        return False, ""
    if WINDOW_A[0] <= mins <= WINDOW_A[1]:
        return True, "Morning (9:15–11:30)"
    if WINDOW_B[0] <= mins <= WINDOW_B[1]:
        return True, "Midday/Afternoon (12:00–2:15)"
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

        d5 = yf.download(
            ticker, period="2d", interval="5m", progress=False, auto_adjust=True
        )
        d15 = yf.download(
            ticker, period="5d", interval="15m", progress=False, auto_adjust=True
        )

        if d5 is None or d5.empty or d15 is None or d15.empty:
            return "MIXED", 0

        b5 = _ema_bias(d5["Close"].dropna())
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


def _short_term_pct(index: str) -> float:
    """
    Return 5-min momentum: % change of last 5-min candle close vs 15-min-ago close.
    Used for scalp direction (more sensitive than full-day live_pct).
    Cached for 2 min so repeated calls within same candle don't hit yfinance.
    """
    try:
        from django.core.cache import cache

        key = f"scalp_5m_{index}"
        cached = cache.get(key)
        if cached is not None:
            return cached
        import yfinance as yf

        _YF = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        ticker = _YF.get(index, "^NSEI")
        df = yf.download(
            ticker, period="1d", interval="5m", progress=False, auto_adjust=True
        )
        if df is None or len(df) < 4:
            return 0.0
        recent_close = float(df["Close"].iloc[-1])
        earlier_close = float(df["Close"].iloc[-4])  # ~15 min ago
        pct = (recent_close - earlier_close) / earlier_close * 100
        cache.set(key, pct, 120)
        return pct
    except Exception:
        return 0.0


def compute_scalp_signal(
    index: str,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,  # today's % change so far (used as fallback)
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    dte: int,
    ist_hour: int,
    ist_min: int,
    net_flow: Optional[float] = None,  # FII net flow (optional)
    ce_wall: float = 0,  # strike with max call OI (resistance)
    pe_wall: float = 0,  # strike with max put OI (support)
    max_pain: float = 0,  # max pain strike (expiry pin magnet)
    frvp: Optional[dict] = None,  # Fixed Range Volume Profile {poc, vah, val}
    atm_delta: float = 0,  # ATM option delta (0-1 scale, absolute)
    atm_gamma: float = 0,  # ATM option gamma
    vix_available: bool = True,  # False: no current India VIX → VIX not scored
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
    step = STEP_MAP.get(index, 50)
    lot = _lot_size(index)
    atm = round(spot / step) * step

    _expiry_day = dte == 0
    in_win, win_name = _in_window(ist_hour, ist_min, expiry_day=_expiry_day)
    mins = ist_hour * 60 + ist_min
    is_market = 0 <= mins and mins <= 915  # broad check; gate below

    # Effective minimum premium — lower on expiry day (premiums are naturally smaller)
    _min_prem = MIN_PREMIUM_EXPIRY if _expiry_day else MIN_PREMIUM

    # ── Gate checks (hard blocks) ─────────────────────────────────────────
    blocks = []
    if _expiry_day:
        # Expiry day: allow scalps only in morning window (9:15–11:00 AM)
        # After 11:00 AM theta decay is brutal — hard block
        if mins > WINDOW_C[1]:
            blocks.append(
                f"Expiry afternoon — theta decay accelerates after 11:00 AM. "
                "Today's morning move already passed. No new entries."
            )
        # else: in morning window, in_win will be True — allowed to continue
    if vix_available and vix > 22:
        blocks.append(f"VIX {vix:.1f} too high — premiums unstable for scalping")
    if not in_win:
        cur_time = f"{ist_hour:02d}:{ist_min:02d}"
        if _expiry_day:
            blocks.append(
                f"Expiry day scalp window closed ({cur_time}) — 9:15–11:00 AM only"
            )
        else:
            blocks.append(
                f"Outside scalp windows ({cur_time} IST) — wait for 9:15 AM or 12:00 PM"
            )
    # Max pain pin risk: DTE≤1 and spot within 1 step of max pain → theta pin, both CE+PE decay.
    # Yield to a CONFIRMED 5m breakout: on expiry morning the pin zone is exactly where the
    # biggest breakouts start, so a strong directional impulse (|pct_5m| >= 0.15) means the
    # breakout IS happening — let the score model decide, don't hard-block it.
    if dte <= 1 and max_pain and spot and abs(spot - max_pain) <= step:
        _pct_5m = _short_term_pct(index)
        if abs(_pct_5m) < 0.15:
            blocks.append(
                f"Max Pain pin risk: spot ₹{spot:.0f} near max pain {int(max_pain)} — "
                "market makers defend this level, premium decays toward zero. "
                f"5m momentum {_pct_5m:+.2f}% (<0.15%) — wait for a confirmed breakout."
            )

    if blocks:
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [],
            "trade": None,
            "no_trade": blocks[0],
            "in_window": in_win,
            "window": win_name,
            "blocks": blocks,
        }

    # ── Determine direction: 5m momentum is PRIMARY for scalp ────────────
    # Scalp trades follow SHORT-TERM price action, not full-day bias.
    # If price reverses at a volume profile / resistance level, 5m will show
    # a negative candle even while live_pct is still positive — use that.
    pct_5m = _short_term_pct(index)

    if abs(pct_5m) >= 0.15:
        # Strong 5m signal — override day direction (catches reversals)
        scalp_pct = pct_5m
        dir_source = f"5m: {pct_5m:+.2f}%"
    elif abs(pct_5m) >= 0.05:
        # Moderate 5m — blend with day pct but 5m dominates (70/30)
        scalp_pct = pct_5m * 0.70 + live_pct * 0.30
        dir_source = f"5m: {pct_5m:+.2f}% (blend)"
    else:
        # Flat 5m — NO trade. A 15-min scalp needs SHORT-TERM momentum; using
        # the full-day % here made the engine buy CE all afternoon just because
        # the day opened green (42 CE vs 0 PE over Jul 6-9, most expired flat).
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [],
            "trade": None,
            "no_trade": (
                f"5m momentum flat ({pct_5m:+.2f}%) — scalp needs live short-term "
                f"momentum, not day-level bias. Wait for a directional 5m move."
            ),
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
        }

    abs_move = abs(scalp_pct)
    if abs_move < 0.08:
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [],
            "trade": None,
            "no_trade": f"Momentum flat ({dir_source}) — wait for directional move",
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
        }

    raw_direction = "CE" if scalp_pct > 0 else "PE"
    prem = atm_ce_ltp if raw_direction == "CE" else atm_pe_ltp

    if not prem or prem < _min_prem:
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [],
            "trade": None,
            "no_trade": f"Premium ₹{prem or 0:.0f} too low — min ₹{_min_prem} needed for safe scalp SL",
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
        }

    # ── Score conditions (0–10) ───────────────────────────────────────────
    score = 0
    reasons = []

    def _r(label, met, detail, pts):
        nonlocal score
        if met:
            score += pts
        reasons.append({"label": label, "met": met, "detail": detail, "pts": pts})

    # Expiry day: add a momentum bonus when move is strong (gamma amplifies gains)
    if _expiry_day and abs_move >= 0.15:
        _r(
            "Expiry Gamma",
            True,
            f"Expiry day + {abs_move:.2f}% momentum — gamma extremely high, 10-30pt NIFTY move = large % premium gain",
            2,
        )
    elif _expiry_day:
        _r(
            "Expiry Gamma",
            False,
            f"Expiry day — momentum {abs_move:.2f}% weak. Need ≥0.15% for safe scalp on expiry.",
            0,
        )

    # DTE=1 warning — show caution but don't block (DTE=0 handled above)
    if dte == 1:
        reasons.append(
            {
                "label": "Expiry Week",
                "met": False,
                "detail": "1 day to expiry — theta high, use half size",
                "pts": 0,
            }
        )

    # 1. Momentum strength (max 3 pts)
    if abs_move >= 0.40:
        _r("Momentum", True, f"{dir_source} — strong move", 3)
    elif abs_move >= 0.20:
        _r("Momentum", True, f"{dir_source} — moderate, scalp viable", 2)
    else:
        _r("Momentum", True, f"{dir_source} — weak, use small size", 1)

    # 2. VIX calm (max 2 pts) — no current reading scores 0 (the caller's
    #    default 15.0 used to earn "calm, OK for scalping" +1 on missing data)
    if not vix_available:
        _r("VIX", False, "VIX unavailable — not scored", 0)
    elif vix < 14:
        _r("VIX", True, f"VIX {vix:.1f} — very calm, premium stable", 2)
    elif vix < 18:
        _r("VIX", True, f"VIX {vix:.1f} — calm, OK for scalping", 1)
    else:
        _r("VIX", False, f"VIX {vix:.1f} — elevated, widen mental SL slightly", 0)

    # 3. PCR confirming direction (max 2 pts)
    # PE reversals often happen on HIGH PCR (price reverses against put-writer support)
    # so we widen the PE gate: PCR < 1.40 = still tradeable for PE scalp
    pcr_ok_ce = raw_direction == "CE" and pcr >= 0.90
    pcr_ok_pe = raw_direction == "PE" and pcr <= 1.40
    if pcr_ok_ce:
        _r("PCR", True, f"PCR {pcr:.2f} — put writers support CE", 2)
    elif pcr_ok_pe:
        pts = 2 if pcr <= 1.10 else 1  # lower score if PCR is borderline for PE
        _r("PCR", True, f"PCR {pcr:.2f} — within PE scalp range", pts)
    else:
        _r("PCR", False, f"PCR {pcr:.2f} — heavy put writing, PE risky (> 1.40)", 0)

    # 4. MTF aligned (max 2 pts) — cached to avoid slow fetch
    try:
        from django.core.cache import cache

        mtf_key = f"scalp_mtf_{index}"
        mtf = cache.get(mtf_key)
        if mtf is None:
            mtf = _trend_from_mtf(index)
            cache.set(mtf_key, mtf, 300)  # cache 5 min
        mtf_bias, mtf_count = mtf
        # Convert BULLISH/BEARISH → CE/PE for comparison with raw_direction
        _mtf_dir = (
            "CE"
            if mtf_bias == "BULLISH"
            else ("PE" if mtf_bias == "BEARISH" else "MIXED")
        )
        if _mtf_dir == raw_direction and mtf_count == 2:
            _r(
                "Multi-TF",
                True,
                f"5m + 15m EMA both {mtf_bias} — strong {raw_direction} bias",
                2,
            )
        elif _mtf_dir == raw_direction and mtf_count >= 1:
            _r("Multi-TF", True, f"5m EMA {mtf_bias} — partial confirmation", 1)
        elif mtf_bias == "MIXED" and mtf_count >= 1:
            _r(
                "Multi-TF",
                True,
                f"5m momentum aligns with {raw_direction} — early signal",
                1,
            )
        else:
            _r(
                "Multi-TF",
                False,
                f"EMA trend {mtf_bias} not aligned with {raw_direction}",
                0,
            )
    except Exception:
        _r("Multi-TF", False, "MTF data unavailable", 0)

    # 5. OI wall proximity — avoid trading INTO a wall, prefer trading AWAY from it
    # CE wall = call writers' resistance. BUY_CE that's already near CE wall = bad risk.
    # PE wall = put writers' support. BUY_PE near PE wall = price likely to bounce there.
    if ce_wall and pe_wall and spot:
        _dist_to_ce = ce_wall - spot  # positive = CE wall is above spot
        _dist_to_pe = spot - pe_wall  # positive = PE wall is below spot
        _one_step = STEP_MAP.get(index, 50)
        if raw_direction == "CE":
            if 0 < _dist_to_ce <= _one_step * 1.5:
                # Spot already near CE wall — breakout unlikely, writers will defend
                _r(
                    "OI Wall",
                    False,
                    f"CE wall at {int(ce_wall)} only ₹{_dist_to_ce:.0f} away — resistance risk",
                    -1,
                )
                score = max(0, score - 1)  # extra penalty beyond the 0-pts
            elif _dist_to_ce > _one_step * 3:
                _r(
                    "OI Wall",
                    True,
                    f"CE wall at {int(ce_wall)}, ₹{_dist_to_ce:.0f} room to run",
                    1,
                )
            else:
                _r(
                    "OI Wall",
                    True,
                    f"CE wall at {int(ce_wall)} — some room for CE scalp",
                    0,
                )
        else:  # PE
            if 0 < _dist_to_pe <= _one_step * 1.5:
                # Spot near PE wall — put writers will likely defend (support holds → PE drops)
                _r(
                    "OI Wall",
                    False,
                    f"PE wall at {int(pe_wall)} only ₹{_dist_to_pe:.0f} below — support risk",
                    -1,
                )
                score = max(0, score - 1)
            elif _dist_to_pe > _one_step * 3:
                _r(
                    "OI Wall",
                    True,
                    f"PE wall at {int(pe_wall)}, ₹{_dist_to_pe:.0f} room to fall",
                    1,
                )
            else:
                _r(
                    "OI Wall",
                    True,
                    f"PE wall at {int(pe_wall)} — some room for PE scalp",
                    0,
                )

    # 6. Max Pain proximity — pin risk (scored even when DTE > 1)
    # On DTE=1, this is a hard block (handled above). Here we penalise when:
    # - Spot is within 1 step of max pain regardless of DTE (gravity pull toward pin)
    # - Direction is INTO max pain (CE when spot < max_pain, PE when spot > max_pain)
    if max_pain and spot:
        _mp_dist = abs(spot - max_pain)
        _mp_gap_steps = _mp_dist / step
        if _mp_gap_steps < 1:
            # Spot at or very near max pain — pin gravity, both sides decay
            _mp_favor_ce = (
                spot < max_pain
            )  # max pain above spot → CE has gravity if breaking up
            _mp_favor_pe = spot > max_pain
            if raw_direction == "CE" and _mp_favor_pe:
                _r(
                    "Max Pain",
                    False,
                    f"Max pain {int(max_pain)} below spot — gravity pulls price down, CE risky",
                    -1,
                )
                score = max(0, score - 1)
            elif raw_direction == "PE" and _mp_favor_ce:
                _r(
                    "Max Pain",
                    False,
                    f"Max pain {int(max_pain)} above spot — gravity pulls price up, PE risky",
                    -1,
                )
                score = max(0, score - 1)
            else:
                _r(
                    "Max Pain",
                    False,
                    f"Spot at max pain {int(max_pain)} — pin zone, premium decays. Use half size",
                    0,
                )
        elif _mp_gap_steps < 3:
            # Near max pain but outside the pin — slight caution
            mp_align = (raw_direction == "CE" and spot > max_pain) or (
                raw_direction == "PE" and spot < max_pain
            )
            if mp_align:
                _r(
                    "Max Pain",
                    True,
                    f"Max pain {int(max_pain)}, direction aligned with gravity",
                    1,
                )
            else:
                _r(
                    "Max Pain",
                    False,
                    f"Max pain {int(max_pain)} may act as magnet, reduces momentum",
                    0,
                )
        else:
            # Far from max pain — no significant effect
            _r("Max Pain", True, f"Max pain {int(max_pain)} far away — no pin risk", 0)

    # 7. FII flow alignment (max 1 pt, bonus)
    if net_flow is not None:
        fii_ce_ok = raw_direction == "CE" and net_flow > 0
        fii_pe_ok = raw_direction == "PE" and net_flow < 0
        if fii_ce_ok or fii_pe_ok:
            _r(
                "FII Flow",
                True,
                f"FII net ₹{net_flow/100:.0f}Cr aligns with {raw_direction}",
                1,
            )
        else:
            _r(
                "FII Flow",
                False,
                f"FII flow ({net_flow/100:+.0f}Cr) opposing direction",
                0,
            )

    # 8. Volume Profile structure — most reliable structural level for scalp entries
    # Rules: trade WITH the VP structure, not against it.
    #   Spot above VAH (breakout zone)   → CE +2, PE -1
    #   Spot near VAH from below          → CE -1, PE +2 (resistance, rejection likely)
    #   Spot near VAL from above          → CE +2, PE -1 (support, bounce likely)
    #   Spot below VAL (breakdown zone)   → PE +2, CE -1
    #   At/near POC                       → neutral 0 (equilibrium)
    #   Inside VA, away from boundaries   → 0 (no VP edge)
    try:
        _vp = frvp or {}
        if not _vp:
            from django.core.cache import cache as _vpc

            _vp = _vpc.get(f"frvp:{index.upper()}:5d") or {}
        if _vp and spot:
            _vpoc = _vp.get("poc", 0)
            _vvah = _vp.get("vah", 0)
            _vval = _vp.get("val", 0)
            _vstep = step * 1.5  # "near" = within 1.5 strike steps
            if _vvah and _vval and _vpoc:
                if spot > _vvah + _vstep:
                    # Above VAH — breakout, buyers in control
                    if raw_direction == "CE":
                        _r(
                            "Vol Profile",
                            True,
                            f"Above VAH {int(_vvah)} — breakout zone, CE momentum",
                            2,
                        )
                    else:
                        _r(
                            "Vol Profile",
                            False,
                            f"Above VAH {int(_vvah)} — PE against breakout momentum",
                            -1,
                        )
                        score = max(0, score - 1)
                elif abs(spot - _vvah) <= _vstep:
                    # Near VAH — resistance, rejection risk
                    if raw_direction == "PE":
                        _r(
                            "Vol Profile",
                            True,
                            f"Near VAH {int(_vvah)} — resistance zone, PE rejection play",
                            2,
                        )
                    else:
                        _r(
                            "Vol Profile",
                            False,
                            f"Near VAH {int(_vvah)} — CE into resistance, rejection risk",
                            -1,
                        )
                        score = max(0, score - 1)
                elif abs(spot - _vval) <= _vstep:
                    # Near VAL — support, bounce risk
                    if raw_direction == "CE":
                        _r(
                            "Vol Profile",
                            True,
                            f"Near VAL {int(_vval)} — support zone, CE bounce play",
                            2,
                        )
                    else:
                        _r(
                            "Vol Profile",
                            False,
                            f"Near VAL {int(_vval)} — PE into support, bounce risk",
                            -1,
                        )
                        score = max(0, score - 1)
                elif spot < _vval - _vstep:
                    # Below VAL — breakdown, sellers in control
                    if raw_direction == "PE":
                        _r(
                            "Vol Profile",
                            True,
                            f"Below VAL {int(_vval)} — breakdown zone, PE momentum",
                            2,
                        )
                    else:
                        _r(
                            "Vol Profile",
                            False,
                            f"Below VAL {int(_vval)} — CE against breakdown momentum",
                            -1,
                        )
                        score = max(0, score - 1)
                elif abs(spot - _vpoc) <= _vstep:
                    _r(
                        "Vol Profile",
                        False,
                        f"At POC {int(_vpoc)} — equilibrium, no VP edge",
                        0,
                    )
                else:
                    _r(
                        "Vol Profile",
                        True,
                        f"Inside VA (VAL {int(_vval)}–VAH {int(_vvah)}) — watching VP boundaries",
                        0,
                    )
    except Exception:
        pass  # VP is purely additive — never block scalp signal on VP failure

    # 9. Greeks: Delta & Gamma filter — the money edge
    # Delta 0.35-0.55 = best risk/reward (not too OTM, not too expensive)
    # Gamma > 0.003 on DTE≥2 = good leverage (premium accelerates quickly)
    # Gamma > 0.010 on DTE=1 = pin-risk zone (double-edged, be cautious)
    try:
        _d = float(atm_delta) if atm_delta else 0
        _g = float(atm_gamma) if atm_gamma else 0
        if _d > 0:
            if 0.35 <= _d <= 0.55:
                _r(
                    "Delta",
                    True,
                    f"ATM delta {_d:.2f} — ideal zone (0.35-0.55), balanced premium vs leverage",
                    1,
                )
            elif _d < 0.25:
                _r(
                    "Delta",
                    False,
                    f"Delta {_d:.2f} too low — strike is too OTM, high theta decay vs small move",
                    -1,
                )
                score = max(0, score - 1)
            elif _d > 0.65:
                _r(
                    "Delta",
                    False,
                    f"Delta {_d:.2f} high — strike is ITM, slower % gain, capital heavy",
                    0,
                )
        if _g > 0:
            if dte <= 1:
                if _g > 0.010:
                    _r(
                        "Gamma",
                        False,
                        f"Gamma {_g:.4f} very high (DTE=1) — pin-risk zone, premium can collapse if direction wrong",
                        -1,
                    )
                    score = max(0, score - 1)
                else:
                    _r("Gamma", True, f"Gamma {_g:.4f} — manageable on expiry day", 0)
            else:
                if _g >= 0.003:
                    _r(
                        "Gamma",
                        True,
                        f"Gamma {_g:.4f} — strong acceleration, each ₹1 move gives good P&L boost",
                        1,
                    )
                else:
                    _r(
                        "Gamma",
                        False,
                        f"Gamma {_g:.4f} low — premium will move slowly, need bigger spot move for T1",
                        0,
                    )
    except Exception:
        pass  # Greeks are bonus — don't fail scalp signal if absent

    # ── Gate: minimum score ───────────────────────────────────────────────
    if score < SCORE_THRESHOLD:
        return {
            "action": "WAIT",
            "side": None,
            "score": score,
            "confidence": score * 10,
            "reasons": reasons,
            "trade": None,
            "no_trade": f"Score {score}/10 below threshold {SCORE_THRESHOLD} — wait for better setup",
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
        }

    # ── Build trade levels — score-based dynamic targets ─────────────────
    # Low-score scalp = smaller expected move. Wide T1 on borderline signal
    # means SL always hits before T1. Tier down targets with score:
    #   Score 8–10 (strong): SL 7%, T1 10%, T2 20%  → full scalp
    #   Score 6–7  (medium): SL 6%, T1  7%, T2 12%  → quick ₹7 exit
    #   Score 5    (border): SL 5%, T1  5%, T2  8%  → ₹5 and done
    if score >= 8:
        _sl_pct, _t1_pct, _t2_pct = 7, 10, 20
        _tier_label = "Full scalp"
    elif score >= 6:
        _sl_pct, _t1_pct, _t2_pct = 6, 7, 12
        _tier_label = "Quick exit"
    else:
        _sl_pct, _t1_pct, _t2_pct = 5, 5, 8
        _tier_label = "Fast exit"

    strike = atm  # always ATM for scalp — max liquidity
    entry = round(prem, 1)
    sl = round(entry * (1 - _sl_pct / 100), 1)
    t1 = round(entry * (1 + _t1_pct / 100), 1)
    t2 = round(entry * (1 + _t2_pct / 100), 1)
    rr = round(_t1_pct / _sl_pct, 1)

    # Lot-based P&L
    max_loss = round((entry - sl) * lot)
    t1_profit = round((t1 - entry) * lot)
    t2_profit = round((t2 - entry) * lot)
    capital = round(entry * lot)

    # Hard exit time — always exit by end of window
    mins_now = ist_hour * 60 + ist_min
    if mins_now >= WINDOW_B[0]:
        exit_time = "2:15 PM"
    else:
        exit_time = "11:30 AM"

    confidence = min(100, score * 10)

    trade = {
        "side": raw_direction,
        "strike": strike,
        "prem": entry,
        "entry": entry,
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "sl_pct": _sl_pct,
        "t1_pct": _t1_pct,
        "t2_pct": _t2_pct,
        "rr": rr,
        "lot": lot,
        "capital": capital,
        "max_loss": max_loss,
        "t1_profit": t1_profit,
        "t2_profit": t2_profit,
        "exit_time": exit_time,
        "hold_min": SCALP_HOLD_MIN,
        "window": win_name,
        "tier": _tier_label,
        "rules": [
            f"Enter near ₹{round(entry*0.99,1)}–₹{round(entry*1.01,1)} — don't chase",
            f"SL at ₹{sl} the moment you enter — no exceptions",
            f"Book ALL at T1 ₹{t1} (+{_t1_pct}%) — take ₹{round(t1-entry,0):.0f} and exit fast",
            f"If T1 not hit in {SCALP_HOLD_MIN} min → exit at market, no holding",
            f"Hard exit by {exit_time} — close all positions",
            "1 scalp per window only — stopped out = done for this window",
        ],
    }

    return {
        "action": f"BUY_{raw_direction}",
        "side": raw_direction,
        "score": score,
        "confidence": confidence,
        "reasons": reasons,
        "trade": trade,
        "no_trade": None,
        "in_window": in_win,
        "window": win_name,
        "blocks": [],
    }
