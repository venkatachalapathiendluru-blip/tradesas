"""
marketdata/oc_chain_engine.py

Option Chain Signal (OCCHAIN) — a same-day option-buyer setup built purely
from option chain structure: OI walls, max pain, PCR, ATM OI change flow,
ATM OI imbalance and the IV regime.

Where SCALP trades the 5m tick, OCCHAIN trades the structural layout of
buyer/seller positioning that option chains make visible:

  * spot clearing the max-call-OI wall  → call writers are trapped below,
    short-covering fuel to the upside (BUY CE)
  * spot holding just above the max-put-OI wall → put writers defend that
    support, bounce fuel (BUY CE)
  * spot breaking beneath the put wall / pinned beneath the call wall →
    downside fuel (BUY PE)

Same-day TradeSignal rows persist with strategy_source="OCCHAIN" and are
resolved by the standard 3:35 PM outcome engine (WIN_T1/WIN_T2/LOSS/EXPIRED),
so the platform automatically tracks a 30-day success ratio. Only after that
trial validates the edge is the signal trusted for live sizing — see
FIXES_2026-09-22.md Part F.

Design mirrors compute_scalp_signal: pure compute, no network I/O. The only
side effect is a tiny option-chain prev-OI micro-cache key used to compute
ATM OI change flow between polls.
"""

from __future__ import annotations

import logging

from django.core.cache import cache

from marketdata.scalp_engine import (
    STEP_MAP,
    WINDOW_A,
    WINDOW_B,
    WINDOW_C,
    MIN_PREMIUM,
    MIN_PREMIUM_EXPIRY,
    _in_window,
)

logger = logging.getLogger(__name__)

# ── thresholds ───────────────────────────────────────────────────────────
# Calibrated 2026-09-22: at _MIN_BIAS=3/_FIRE_SCORE=6.5 the engine NEVER
# produced a signal (0 OCCHAIN rows ever, vs SCALP firing daily at score>=5).
# A net bias of 2 structural conditions + a 5.5/10 score floor keeps OCCHAIN
# directional yet actually actionable on days like NIFTY 22-Sep (bias +2,
# quality 5.5: call-wall + max-pain + PCR aligned).
_MIN_BIAS = 2        # net structural bias needed to act
_FIRE_SCORE = 5.5    # /10 quality floor before a signal is actionable
_PREV_OI_TTL = 3600  # prev-ATM-OI snapshot freshness (seconds)

# score contribution of each condition (weights tuned for option-buyer edge:
# structural OI walls count most, momentum confirms last)
_WALL_PTS = 2.0
_MAXPAIN_PTS = 1.5
_PCR_PTS = 1.0
_OIFLOW_PTS = 1.5
_OIIMB_PTS = 1.0
_DAYFLOW_PTS = 1.0
_IV_PTS = 1.0
_EXPIRY_PTS = 1.0


def compute_oc_signal(
    index: str,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,  # today's % change so far (day-flow confirmation)
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    dte: int,
    ist_hour: int,
    ist_min: int,
    ce_wall: float = 0,    # strike with max call OI (resistance wall)
    pe_wall: float = 0,    # strike with max put OI (support wall)
    max_pain: float = 0,   # max pain strike (expiry magnet)
    atm_oi_ce: int = 0,    # CE open interest at the ATM strike
    atm_oi_pe: int = 0,    # PE open interest at the ATM strike
    atm_iv: float = 0,     # ATM implied volatility (buy-cost regime)
) -> dict:
    """
    Compute an option-chain structural signal for option buyers.

    Returns a dict with keys:
        action      — 'BUY_CE' | 'BUY_PE' | 'WAIT'
        side        — 'CE' | 'PE' | None
        score       — 0–10 composite quality score
        confidence  — 0–100 (score * 10)
        reasons     — list of dicts {label, met, detail, pts}
        trade       — dict with entry/sl/t1/t2 or None
        no_trade    — reason string if action='WAIT'
        window      — entry window name
        in_window   — bool
        bias        — net structural bias (sign = direction)
        ce_oichg    — ATM CE OI change since last poll
        pe_oichg    — ATM PE OI change since last poll
    """
    step = STEP_MAP.get(index, 50)
    atm = round(spot / step) * step

    _expiry_day = dte == 0
    in_win, win_name = _in_window(ist_hour, ist_min, expiry_day=_expiry_day)
    mins = ist_hour * 60 + ist_min
    _min_prem = MIN_PREMIUM_EXPIRY if _expiry_day else MIN_PREMIUM

    # ── Gate checks (hard blocks) ─────────────────────────────────────────
    blocks = []
    if _expiry_day:
        if mins > WINDOW_C[1]:
            blocks.append(
                f"Expiry afternoon — theta decay accelerates after 11:00 AM. "
                "Today's structural move already played. No new entries."
            )
    if vix > 22:
        blocks.append(f"VIX {vix:.1f} too high — premiums unstable for option buying")
    if not in_win:
        blocks.append(
            f"Outside OC windows ({ist_hour:02d}:{ist_min:02d} IST) — "
            "wait for 9:15 AM or 12:00 PM"
        )
    if not (ce_wall or pe_wall or max_pain) and not (atm_oi_ce or atm_oi_pe):
        blocks.append("Option chain OI data missing — cannot build a structural read")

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
            "bias": 0,
            "ce_oichg": 0,
            "pe_oichg": 0,
        }

    # ── ATM OI change flow (since last poll, diff against our own snapshot) ──
    ce_oichg = 0
    pe_oichg = 0
    if atm_oi_ce or atm_oi_pe:
        prev = cache.get(f"occhain:prev_oi:{index}") or {}
        pe_oichg = atm_oi_pe - int(prev.get("pe_oi") or atm_oi_pe)
        ce_oichg = atm_oi_ce - int(prev.get("ce_oi") or atm_oi_ce)
        if mins <= 930:  # persist only during market hours (9:00–15:30 IST)
            cache.set(
                f"occhain:prev_oi:{index}",
                {"ce_oi": int(atm_oi_ce), "pe_oi": int(atm_oi_pe)},
                _PREV_OI_TTL,
            )

    # ── Structural conditions → directional bias ──────────────────────────
    # Each condition carries a bias (+ = bullish/CE, − = bearish/PE) and a
    # non-directional quality weight used for the 0–10 score once a side is set.
    conditions = []

    def _cond(label, detail, bias, pts, met):
        conditions.append({"label": label, "detail": detail, "bias": bias, "pts": pts, "met": met})

    # 1. Call OI wall (max CE OI = resistance)
    if ce_wall:
        dist_ce = ce_wall - spot  # >0 → spot below resistance
        if dist_ce < 0:
            _cond("Call Wall", f"Spot ₹{spot:.0f} above CE wall {int(ce_wall)} — call writers trapped, covering fuel", +3, _WALL_PTS, True)
        elif dist_ce <= step * 1.5:
            _cond("Call Wall", f"Spot testing CE wall {int(ce_wall)} — pin/rejection zone, downside bias", -2, _WALL_PTS, True)
        elif dist_ce >= step * 2.5:
            _cond("Call Wall", f"Room to run — {int(dist_ce / step)} steps below CE wall {int(ce_wall)}", +1, _WALL_PTS, True)
        else:
            _cond("Call Wall", f"Mid-range below CE wall {int(ce_wall)}", 0, _WALL_PTS, False)

    # 2. Put OI wall (max PE OI = support)
    if pe_wall:
        dist_pe = spot - pe_wall  # >0 → spot above support
        if dist_pe < 0:
            _cond("Put Wall", f"Spot ₹{spot:.0f} below PE wall {int(pe_wall)} — support gone, downside fuel", -3, _WALL_PTS, True)
        elif dist_pe <= step * 1.5:
            _cond("Put Wall", f"Spot on PE wall {int(pe_wall)} support — bounce bias while OI holds", +2, _WALL_PTS, True)
        elif dist_pe >= step * 2.5:
            _cond("Put Wall", f"Room to fall — {int(dist_pe / step)} steps above PE wall {int(pe_wall)}", -1, _WALL_PTS, True)
        else:
            _cond("Put Wall", f"Mid-range above PE wall {int(pe_wall)}", 0, _WALL_PTS, False)

    # 3. Max pain gravity (spot → magnet)
    if max_pain and spot:
        if spot < max_pain:
            _cond("Max Pain", f"Spot {spot:.0f} below max pain {int(max_pain)} — gravity pulls up", +2, _MAXPAIN_PTS, True)
        else:
            _cond("Max Pain", f"Spot {spot:.0f} above max pain {int(max_pain)} — gravity pulls down", -2, _MAXPAIN_PTS, True)

    # 4. PCR — where the writers are committed
    if pcr:
        if pcr >= 0.90:
            _cond("PCR", f"PCR {pcr:.2f} — put writers active, supports CE", +1, _PCR_PTS, True)
        elif pcr <= 1.40:
            _cond("PCR", f"PCR {pcr:.2f} — call writers active, favours PE", -1, _PCR_PTS, True)
        else:
            _cond("PCR", f"PCR {pcr:.2f} balanced", 0, _PCR_PTS, False)

    # 5. ATM OI change flow — fresh positions betting direction
    if ce_oichg or pe_oichg:
        if pe_oichg > abs(ce_oichg) * 1.2 and pe_oichg > 0:
            _cond("OI Flow", f"ATM put OI +{pe_oichg} — new put writers support the floor", +1, _OIFLOW_PTS, True)
        elif ce_oichg > abs(pe_oichg) * 1.2 and ce_oichg > 0:
            _cond("OI Flow", f"ATM call OI +{ce_oichg} — new call writers cap upside", -1, _OIFLOW_PTS, True)

    # 6. ATM OI level imbalance
    if atm_oi_pe and atm_oi_ce:
        if atm_oi_pe > atm_oi_ce * 1.4:
            _cond("ATM OI", f"ATM puts {atm_oi_pe:,} vs calls {atm_oi_ce:,} — support-dominant", +1, _OIIMB_PTS, True)
        elif atm_oi_ce > atm_oi_pe * 1.4:
            _cond("ATM OI", f"ATM calls {atm_oi_ce:,} vs puts {atm_oi_pe:,} — resistance-dominant", -1, _OIIMB_PTS, True)

    # 7. Day flow — spot % change confirms the read
    if abs(live_pct) >= 0.15:
        if live_pct > 0:
            _cond("Day Flow", f"Spot {live_pct:+.2f}% today — upside flow confirms", +1, _DAYFLOW_PTS, True)
        else:
            _cond("Day Flow", f"Spot {live_pct:+.2f}% today — downside flow confirms", -1, _DAYFLOW_PTS, True)

    # 8. IV regime — cheap premium is the option buyer's friend
    if atm_iv and 0 < atm_iv <= 12:
        _cond("IV Regime", f"ATM IV {atm_iv:.1f} — cheap premium, low theta burn", 0, _IV_PTS, True)
    elif atm_iv and atm_iv >= 18:
        _cond("IV Regime", f"ATM IV {atm_iv:.1f} — rich premium, wide SL", 0, _IV_PTS, False)

    # 9. Expiry structure — gamma amplifies a directional OI layout
    if _expiry_day:
        _cond("Expiry", "Expiry day — gamma amplifies the structural move", 0, _EXPIRY_PTS, True)

    bias = sum(c["bias"] for c in conditions)

    # ── Direction decision ────────────────────────────────────────────────
    if bias >= _MIN_BIAS:
        side = "CE"
    elif bias <= -_MIN_BIAS:
        side = "PE"
    else:
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [{"label": c["label"], "met": c["met"], "detail": c["detail"], "pts": c["pts"]} for c in conditions],
            "trade": None,
            "no_trade": (
                f"OI structure not directional — net bias {bias:+} (need ≥ {_MIN_BIAS}). "
                f"Walls CE {int(ce_wall) if ce_wall else '-'}/PE {int(pe_wall) if pe_wall else '-'}, "
                f"spot ₹{spot:.0f}."
            ),
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
            "bias": bias,
            "ce_oichg": ce_oichg,
            "pe_oichg": pe_oichg,
        }

    # ── Premium + quality score ───────────────────────────────────────────
    prem = atm_ce_ltp if side == "CE" else atm_pe_ltp
    if not prem or prem < _min_prem:
        return {
            "action": "WAIT",
            "side": None,
            "score": 0,
            "confidence": 0,
            "reasons": [{"label": c["label"], "met": c["met"], "detail": c["detail"], "pts": c["pts"]} for c in conditions],
            "trade": None,
            "no_trade": f"Premium ₹{prem or 0:.0f} too low — min ₹{_min_prem} needed for safe option-buyer SL",
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
            "bias": bias,
            "ce_oichg": ce_oichg,
            "pe_oichg": pe_oichg,
        }

    reasons = []
    score = 0.0
    for c in conditions:
        c_met = (c["bias"] > 0 and side == "CE") or (c["bias"] < 0 and side == "PE") or (c["bias"] == 0 and c["met"])
        if c_met:
            score += c["pts"]
        reasons.append({"label": c["label"], "met": c_met, "detail": c["detail"], "pts": c["pts"]})

    if score < _FIRE_SCORE:
        return {
            "action": "WAIT",
            "side": None,
            "score": round(score, 1),
            "confidence": 0,
            "reasons": reasons,
            "trade": None,
            "no_trade": (
                f"Structural read too weak ({score:.1f}/10, need {_FIRE_SCORE:.1f}) — "
                "OI walls alone aren't enough; wait for OI flow and IV to confirm."
            ),
            "in_window": in_win,
            "window": win_name,
            "blocks": [],
            "bias": bias,
            "ce_oichg": ce_oichg,
            "pe_oichg": pe_oichg,
        }

    # ── Trade levels (option-buyer: tight 10% SL, 1.5 R:R target) ────────
    trade = {
        "side": side,
        "strike": atm,
        "prem": round(prem, 1),
        "entry_lo": round(prem * 0.99, 1),
        "entry_hi": round(prem * 1.01, 1),
        "sl": round(prem * 0.90, 1),
        "t1": round(prem * 1.20, 1),
        "t2": round(prem * 1.45, 1),
        "sl_pct": 10,
        "t1_pct": 20,
        "t2_pct": 45,
        "rr": 1.5,
        "capital": round(prem * STEP_MAP.get(index, 50), 0),
    }

    score_disp = min(10.0, round(score, 1))
    return {
        "action": f"BUY_{side}",
        "side": side,
        "score": score_disp,
        "confidence": int(round(score_disp * 10)),
        "reasons": reasons,
        "trade": trade,
        "no_trade": None,
        "in_window": in_win,
        "window": win_name,
        "blocks": [],
        "bias": bias,
        "ce_oichg": ce_oichg,
        "pe_oichg": pe_oichg,
    }